import asyncio
import json
import os
import secrets
import shutil
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("REMOTE_CONSOLE_DB", BASE_DIR / "remote_console.sqlite3"))
UPLOAD_DIR = Path(os.getenv("REMOTE_CONSOLE_UPLOAD_DIR", BASE_DIR / "uploads"))
ADMIN_TOKEN = os.environ["ADMIN_TOKEN"]
AGENT_TOKEN = os.environ["AGENT_TOKEN"]
COMMAND_TIMEOUT_SECONDS = int(os.getenv("COMMAND_TIMEOUT_SECONDS", "120"))
DEVICE_STALE_SECONDS = int(os.getenv("DEVICE_STALE_SECONDS", "30"))
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_MB", "512")) * 1024 * 1024


_ALLOWED_UPLOAD_MODES = {"auto", "deb", "shell", "custom"}


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    existing = {row["name"] for row in rows}
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def init_db() -> None:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    conn = db()
    try:
        conn.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS devices (
                factory_id TEXT PRIMARY KEY,
                hostname TEXT,
                platform TEXT,
                agent_version TEXT,
                last_seen REAL NOT NULL,
                online INTEGER NOT NULL DEFAULT 0,
                last_ip TEXT
            );

            CREATE TABLE IF NOT EXISTS telemetry (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                factory_id TEXT NOT NULL,
                ts REAL NOT NULL,
                cpu_percent REAL,
                mem_percent REAL,
                disk_total INTEGER,
                disk_used INTEGER,
                disk_free INTEGER,
                disk_percent REAL,
                temperature_c REAL,
                raw_json TEXT,
                FOREIGN KEY(factory_id) REFERENCES devices(factory_id)
            );

            CREATE TABLE IF NOT EXISTS commands (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                factory_id TEXT NOT NULL,
                command TEXT NOT NULL,
                status TEXT NOT NULL,
                exit_code INTEGER,
                output TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                started_at REAL,
                finished_at REAL,
                timeout_seconds INTEGER NOT NULL,
                FOREIGN KEY(factory_id) REFERENCES devices(factory_id)
            );
            """
        )
        ensure_column(conn, "devices", "current_cwd", "current_cwd TEXT")
        ensure_column(conn, "commands", "task_type", "task_type TEXT NOT NULL DEFAULT 'shell'")
        ensure_column(conn, "commands", "workdir", "workdir TEXT")
        ensure_column(conn, "commands", "filename", "filename TEXT")
        ensure_column(conn, "commands", "file_path", "file_path TEXT")
        ensure_column(conn, "commands", "file_size", "file_size INTEGER")
        ensure_column(conn, "commands", "run_mode", "run_mode TEXT")
        ensure_column(conn, "commands", "custom_command", "custom_command TEXT")
        conn.commit()
    finally:
        conn.close()


class ConnectedDevice:
    def __init__(self, websocket: WebSocket, factory_id: str) -> None:
        self.websocket = websocket
        self.factory_id = factory_id
        self.send_lock = asyncio.Lock()

    async def send_json(self, payload: dict[str, Any]) -> None:
        async with self.send_lock:
            await self.websocket.send_text(json.dumps(payload, ensure_ascii=False))


connected: dict[str, ConnectedDevice] = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Remote Console Server", version="1.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in os.getenv("IPANEL_CORS_ORIGINS", "https://admin.i-panel.pro").split(",") if origin.strip()],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


class CommandCreate(BaseModel):
    command: str = Field(min_length=1, max_length=4000)
    timeout_seconds: int = Field(default=COMMAND_TIMEOUT_SECONDS, ge=1, le=3600)


class CommandOut(BaseModel):
    id: int
    factory_id: str
    command: str
    status: str
    exit_code: int | None
    output: str
    created_at: float
    started_at: float | None
    finished_at: float | None
    timeout_seconds: int
    task_type: str | None = None
    workdir: str | None = None
    filename: str | None = None
    file_size: int | None = None
    run_mode: str | None = None


def require_admin(x_admin_token: str | None = Header(default=None)) -> None:
    if not x_admin_token or not secrets.compare_digest(x_admin_token, ADMIN_TOKEN):
        raise HTTPException(status_code=401, detail="Invalid admin token")


def row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {k: row[k] for k in row.keys()}


def safe_filename(filename: str | None) -> str:
    raw = Path(filename or "upload.bin").name.strip().replace("\x00", "")
    cleaned = "".join(ch for ch in raw if ch.isalnum() or ch in {".", "_", "-"})
    return cleaned or "upload.bin"


async def save_upload(upload: UploadFile, target: Path) -> int:
    target.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    with target.open("wb") as fp:
        while True:
            chunk = await upload.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_UPLOAD_BYTES:
                fp.close()
                target.unlink(missing_ok=True)
                raise HTTPException(status_code=413, detail=f"File is too large. Max size is {MAX_UPLOAD_BYTES} bytes")
            fp.write(chunk)
    return total


def command_row(command_id: int) -> dict[str, Any]:
    conn = db()
    try:
        row = conn.execute("SELECT * FROM commands WHERE id = ?", (command_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Command not found")
        return row_to_dict(row)
    finally:
        conn.close()


async def dispatch_command(row: dict[str, Any]) -> None:
    device = connected.get(row["factory_id"])
    if device is None:
        return

    task_type = row.get("task_type") or "shell"
    if task_type == "file":
        await device.send_json(
            {
                "type": "run_file",
                "command_id": row["id"],
                "file_id": row["id"],
                "filename": row.get("filename"),
                "run_mode": row.get("run_mode") or "auto",
                "custom_command": row.get("custom_command") or "",
                "timeout_seconds": row.get("timeout_seconds") or COMMAND_TIMEOUT_SECONDS,
            }
        )
    elif task_type == "system_commands":
        await device.send_json(
            {
                "type": "list_system_commands",
                "command_id": row["id"],
                "timeout_seconds": row.get("timeout_seconds") or COMMAND_TIMEOUT_SECONDS,
            }
        )
    else:
        await device.send_json(
            {
                "type": "run_command",
                "command_id": row["id"],
                "command": row["command"],
                "timeout_seconds": row.get("timeout_seconds") or COMMAND_TIMEOUT_SECONDS,
            }
        )


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(BASE_DIR / "static" / "index.html")


@app.get("/api/devices", dependencies=[Depends(require_admin)])
def list_devices() -> list[dict[str, Any]]:
    now = time.time()
    conn = db()
    try:
        rows = conn.execute(
            """
            SELECT d.*,
                   t.ts AS telemetry_ts,
                   t.cpu_percent,
                   t.mem_percent,
                   t.disk_total,
                   t.disk_used,
                   t.disk_free,
                   t.disk_percent,
                   t.temperature_c
            FROM devices d
            LEFT JOIN telemetry t ON t.id = (
                SELECT id FROM telemetry WHERE factory_id = d.factory_id ORDER BY ts DESC LIMIT 1
            )
            ORDER BY d.last_seen DESC
            """
        ).fetchall()
        result = []
        for row in rows:
            item = row_to_dict(row)
            item["online"] = bool(item["online"] and now - float(item["last_seen"]) <= DEVICE_STALE_SECONDS)
            result.append(item)
        return result
    finally:
        conn.close()


@app.get("/api/devices/{factory_id}/telemetry", dependencies=[Depends(require_admin)])
def get_telemetry(factory_id: str, limit: int = 100) -> list[dict[str, Any]]:
    limit = max(1, min(limit, 1000))
    conn = db()
    try:
        rows = conn.execute(
            """
            SELECT * FROM telemetry
            WHERE factory_id = ?
            ORDER BY ts DESC
            LIMIT ?
            """,
            (factory_id, limit),
        ).fetchall()
        return [row_to_dict(r) for r in rows]
    finally:
        conn.close()


@app.post("/api/devices/{factory_id}/commands", response_model=CommandOut, dependencies=[Depends(require_admin)])
async def create_command(factory_id: str, payload: CommandCreate) -> dict[str, Any]:
    conn = db()
    now = time.time()
    try:
        cur = conn.execute(
            """
            INSERT INTO commands(factory_id, command, task_type, status, created_at, timeout_seconds)
            VALUES (?, ?, 'shell', 'queued', ?, ?)
            """,
            (factory_id, payload.command, now, payload.timeout_seconds),
        )
        command_id = int(cur.lastrowid)
        conn.commit()
        row = conn.execute("SELECT * FROM commands WHERE id = ?", (command_id,)).fetchone()
    finally:
        conn.close()

    row_dict = row_to_dict(row)
    await dispatch_command(row_dict)
    return row_dict


@app.post("/api/devices/{factory_id}/system-commands", response_model=CommandOut, dependencies=[Depends(require_admin)])
async def request_system_commands(factory_id: str, timeout_seconds: int = COMMAND_TIMEOUT_SECONDS) -> dict[str, Any]:
    timeout_seconds = max(1, min(int(timeout_seconds), 3600))
    conn = db()
    now = time.time()
    try:
        cur = conn.execute(
            """
            INSERT INTO commands(factory_id, command, task_type, status, created_at, timeout_seconds)
            VALUES (?, ?, 'system_commands', 'queued', ?, ?)
            """,
            (factory_id, "[system] list available commands on device", now, timeout_seconds),
        )
        command_id = int(cur.lastrowid)
        conn.commit()
        row = conn.execute("SELECT * FROM commands WHERE id = ?", (command_id,)).fetchone()
    finally:
        conn.close()

    row_dict = row_to_dict(row)
    await dispatch_command(row_dict)
    return row_dict


@app.post("/api/devices/{factory_id}/uploads/run", response_model=CommandOut, dependencies=[Depends(require_admin)])
async def upload_and_run_file(
    factory_id: str,
    file: UploadFile = File(...),
    run_mode: str = Form("auto"),
    timeout_seconds: int = Form(COMMAND_TIMEOUT_SECONDS),
    custom_command: str = Form(""),
) -> dict[str, Any]:
    run_mode = (run_mode or "auto").strip().lower()
    if run_mode not in _ALLOWED_UPLOAD_MODES:
        raise HTTPException(status_code=400, detail=f"Invalid run_mode. Allowed: {', '.join(sorted(_ALLOWED_UPLOAD_MODES))}")
    timeout_seconds = max(1, min(int(timeout_seconds), 3600))
    if run_mode == "custom" and "{file}" not in custom_command:
        raise HTTPException(status_code=400, detail="For custom mode, custom_command must contain {file}")

    filename = safe_filename(file.filename)
    now = time.time()
    label = f"[upload:{run_mode}] {filename}"
    conn = db()
    try:
        cur = conn.execute(
            """
            INSERT INTO commands(
                factory_id, command, task_type, status, created_at, timeout_seconds,
                filename, run_mode, custom_command
            ) VALUES (?, ?, 'file', 'queued', ?, ?, ?, ?, ?)
            """,
            (factory_id, label, now, timeout_seconds, filename, run_mode, custom_command or ""),
        )
        command_id = int(cur.lastrowid)
        conn.commit()
    finally:
        conn.close()

    target = UPLOAD_DIR / factory_id / f"{command_id}_{filename}"
    file_size = await save_upload(file, target)

    conn = db()
    try:
        conn.execute(
            """
            UPDATE commands
            SET file_path = ?, file_size = ?
            WHERE id = ? AND factory_id = ?
            """,
            (str(target), file_size, command_id, factory_id),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM commands WHERE id = ?", (command_id,)).fetchone()
    finally:
        conn.close()

    row_dict = row_to_dict(row)
    await dispatch_command(row_dict)
    return row_dict


@app.get("/api/agent/download/{command_id}")
def download_upload_for_agent(command_id: int, factory_id: str, token: str) -> FileResponse:
    if not secrets.compare_digest(token, AGENT_TOKEN):
        raise HTTPException(status_code=401, detail="Invalid agent token")
    conn = db()
    try:
        row = conn.execute(
            """
            SELECT * FROM commands
            WHERE id = ? AND factory_id = ? AND task_type = 'file'
            """,
            (command_id, factory_id),
        ).fetchone()
    finally:
        conn.close()

    if row is None or not row["file_path"]:
        raise HTTPException(status_code=404, detail="File task not found")
    path = Path(row["file_path"])
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail="File not found on server")
    return FileResponse(path, filename=row["filename"] or path.name)


@app.get("/api/devices/{factory_id}/commands", dependencies=[Depends(require_admin)])
def list_commands(factory_id: str, limit: int = 50) -> list[dict[str, Any]]:
    limit = max(1, min(limit, 500))
    conn = db()
    try:
        rows = conn.execute(
            """
            SELECT * FROM commands
            WHERE factory_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (factory_id, limit),
        ).fetchall()
        return [row_to_dict(r) for r in rows]
    finally:
        conn.close()


@app.websocket("/ws/agent")
async def agent_ws(websocket: WebSocket, factory_id: str, token: str):
    if not secrets.compare_digest(token, AGENT_TOKEN):
        await websocket.close(code=1008)
        return

    await websocket.accept()
    client_ip = websocket.client.host if websocket.client else None
    connected[factory_id] = ConnectedDevice(websocket, factory_id)

    conn = db()
    try:
        conn.execute(
            """
            INSERT INTO devices(factory_id, last_seen, online, last_ip)
            VALUES (?, ?, 1, ?)
            ON CONFLICT(factory_id) DO UPDATE SET
                last_seen = excluded.last_seen,
                online = 1,
                last_ip = excluded.last_ip
            """,
            (factory_id, time.time(), client_ip),
        )
        conn.commit()
    finally:
        conn.close()

    await send_queued_commands(factory_id)

    try:
        while True:
            raw = await websocket.receive_text()
            msg = json.loads(raw)
            msg_type = msg.get("type")
            if msg_type == "hello":
                save_device_hello(factory_id, msg, client_ip)
            elif msg_type == "telemetry":
                save_telemetry(factory_id, msg)
            elif msg_type == "command_started":
                mark_command_started(factory_id, int(msg["command_id"]), msg.get("cwd"))
            elif msg_type == "command_output":
                append_command_output(factory_id, int(msg["command_id"]), msg.get("chunk", ""))
            elif msg_type == "command_finished":
                mark_command_finished(
                    factory_id,
                    int(msg["command_id"]),
                    int(msg.get("exit_code", -1)),
                    msg.get("tail", ""),
                    msg.get("cwd"),
                )
            elif msg_type == "cwd_changed":
                update_device_cwd(factory_id, msg.get("cwd"))
            elif msg_type == "pong":
                touch_device(factory_id)
    except WebSocketDisconnect:
        pass
    except Exception:
        # Do not expose internals over the websocket. The process logs can be inspected on the server.
        pass
    finally:
        if connected.get(factory_id) and connected[factory_id].websocket is websocket:
            del connected[factory_id]
        conn = db()
        try:
            conn.execute("UPDATE devices SET online = 0, last_seen = ? WHERE factory_id = ?", (time.time(), factory_id))
            conn.commit()
        finally:
            conn.close()


def touch_device(factory_id: str) -> None:
    conn = db()
    try:
        conn.execute("UPDATE devices SET last_seen = ? WHERE factory_id = ?", (time.time(), factory_id))
        conn.commit()
    finally:
        conn.close()


def update_device_cwd(factory_id: str, cwd: str | None) -> None:
    if not cwd:
        return
    conn = db()
    try:
        conn.execute(
            "UPDATE devices SET current_cwd = ?, last_seen = ?, online = 1 WHERE factory_id = ?",
            (cwd, time.time(), factory_id),
        )
        conn.commit()
    finally:
        conn.close()


def save_device_hello(factory_id: str, msg: dict[str, Any], client_ip: str | None) -> None:
    conn = db()
    try:
        conn.execute(
            """
            INSERT INTO devices(factory_id, hostname, platform, agent_version, last_seen, online, last_ip, current_cwd)
            VALUES (?, ?, ?, ?, ?, 1, ?, ?)
            ON CONFLICT(factory_id) DO UPDATE SET
                hostname = excluded.hostname,
                platform = excluded.platform,
                agent_version = excluded.agent_version,
                last_seen = excluded.last_seen,
                online = 1,
                last_ip = excluded.last_ip,
                current_cwd = COALESCE(excluded.current_cwd, devices.current_cwd)
            """,
            (
                factory_id,
                msg.get("hostname"),
                msg.get("platform"),
                msg.get("agent_version"),
                time.time(),
                client_ip,
                msg.get("current_cwd"),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def save_telemetry(factory_id: str, msg: dict[str, Any]) -> None:
    data = msg.get("data") or {}
    disk = data.get("disk") or {}
    conn = db()
    try:
        conn.execute(
            """
            INSERT INTO telemetry(
                factory_id, ts, cpu_percent, mem_percent, disk_total, disk_used,
                disk_free, disk_percent, temperature_c, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                factory_id,
                float(data.get("ts", time.time())),
                data.get("cpu_percent"),
                data.get("mem_percent"),
                disk.get("total"),
                disk.get("used"),
                disk.get("free"),
                disk.get("percent"),
                data.get("temperature_c"),
                json.dumps(data, ensure_ascii=False),
            ),
        )
        conn.execute("UPDATE devices SET last_seen = ?, online = 1 WHERE factory_id = ?", (time.time(), factory_id))
        conn.commit()
    finally:
        conn.close()


def mark_command_started(factory_id: str, command_id: int, cwd: str | None = None) -> None:
    conn = db()
    try:
        conn.execute(
            """
            UPDATE commands
            SET status = 'running', started_at = COALESCE(started_at, ?), workdir = COALESCE(?, workdir)
            WHERE id = ? AND factory_id = ?
            """,
            (time.time(), cwd, command_id, factory_id),
        )
        if cwd:
            conn.execute("UPDATE devices SET current_cwd = ?, last_seen = ?, online = 1 WHERE factory_id = ?", (cwd, time.time(), factory_id))
        conn.commit()
    finally:
        conn.close()


def append_command_output(factory_id: str, command_id: int, chunk: str) -> None:
    if not chunk:
        return
    conn = db()
    try:
        conn.execute(
            """
            UPDATE commands
            SET output = output || ?
            WHERE id = ? AND factory_id = ?
            """,
            (chunk, command_id, factory_id),
        )
        conn.commit()
    finally:
        conn.close()


def mark_command_finished(factory_id: str, command_id: int, exit_code: int, tail: str = "", cwd: str | None = None) -> None:
    conn = db()
    try:
        if tail:
            conn.execute(
                "UPDATE commands SET output = output || ? WHERE id = ? AND factory_id = ?",
                (tail, command_id, factory_id),
            )
        conn.execute(
            """
            UPDATE commands
            SET status = 'finished', exit_code = ?, finished_at = ?, workdir = COALESCE(?, workdir)
            WHERE id = ? AND factory_id = ?
            """,
            (exit_code, time.time(), cwd, command_id, factory_id),
        )
        if cwd:
            conn.execute("UPDATE devices SET current_cwd = ?, last_seen = ?, online = 1 WHERE factory_id = ?", (cwd, time.time(), factory_id))
        conn.commit()
    finally:
        conn.close()


async def send_queued_commands(factory_id: str) -> None:
    device = connected.get(factory_id)
    if device is None:
        return

    conn = db()
    try:
        rows = conn.execute(
            """
            SELECT * FROM commands
            WHERE factory_id = ? AND status IN ('queued', 'running')
            ORDER BY id ASC
            """,
            (factory_id,),
        ).fetchall()
    finally:
        conn.close()

    for row in rows:
        await dispatch_command(row_to_dict(row))
