from datetime import datetime, timedelta
import json
import hashlib
import cv2
import numpy as np
import math
from pathlib import Path
import secrets
import threading
import uuid

from fastapi import APIRouter, Body, File, Form, Header, HTTPException, Response, Security, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi_jwt import JwtAuthorizationCredentials
from pydantic import BaseModel, Field

from src.database.database import db
from src.routers.monitoring_router import SCREENSHOT_ROOT, monitor_conn
from src.routers.user_router import access_security


router = APIRouter(prefix="/api/mobile", tags=["Mobile devices"])
_schema_lock = threading.Lock()
_schema_ready = False
PAIRING_TTL_MINUTES = 15
PLAYER_BASE_URL = "https://admin.i-panel.pro/player/"
MOBILE_FABRIC_START = 20_000_007
MOBILE_MEDIA_ROOT = Path("./static")


def default_mobile_theme(profile: dict):
    screen = profile.get("screen") or {}
    width = max(320, int(screen.get("viewport_width") or screen.get("width") or 1080))
    height = max(320, int(screen.get("viewport_height") or screen.get("height") or 1920))
    clock_height = min(max(180, int(height * 0.22)), 360)
    margin = max(20, int(min(width, height) * 0.04))
    return {
        "background": {
            "color": 592153,
            "alpha": 1,
            "type": "gradient-texture",
            "constructorData": {
                "type": "gradient",
                "data": {
                    "name": "I-PANEL Mobile",
                    "type": "linear",
                    "colorStops": [
                        {"offset": 0, "color": "#090A12"},
                        {"offset": 0.55, "color": "#17243A"},
                        {"offset": 1, "color": "#0C4A4A"},
                    ],
                    "angle": 135,
                    "isCustom": True,
                },
            },
            "hasConstructorData": True,
        },
        "grid": {"size": 8, "visible": False},
        "display": {"width": width, "height": height},
        "nightMode": {
            "enabled": False,
            "start": "23:00",
            "end": "07:00",
            "timezone": "Europe/Moscow",
        },
        "themeSchedule": [],
        "theme_schedule": [],
        "widgets": [
            {
                "type": "XLseconds",
                "widgetClass": "Container",
                "x": margin,
                "y": max(margin, int((height - clock_height) / 2)),
                "size": {"width": width - margin * 2, "height": clock_height},
                "texture": None,
                "w": "DigitalClockWidget",
                "bgColor": 592153,
                "bgAlpha": 0.42,
                "cornerRadius": 24,
                "fontFamily": "Montserrat",
                "textColor": 16777215,
            }
        ],
    }


MOBILE_WALLPAPERS = {
    "portrait-abstract": ["#111827", "#5236FF", "#C8FF4D"],
    "portrait-gold": ["#120B1F", "#C58A33", "#F7E7A4"],
    "landscape-calm": ["#07121D", "#145C65", "#8CE7FF"],
    "landscape-abstract": ["#090A12", "#7C3AED", "#39D4E7"],
}


def mobile_scene_theme(scene: dict, profile: dict):
    screen = profile.get("screen") or {}
    width = max(320, int(screen.get("viewport_width") or screen.get("width") or 1080))
    height = max(320, int(screen.get("viewport_height") or screen.get("height") or 1920))
    margin = max(20, int(min(width, height) * 0.05))
    colors = MOBILE_WALLPAPERS.get(scene.get("wallpaperId"), MOBILE_WALLPAPERS["portrait-abstract"])
    enabled = set(scene.get("widgets") or [])
    widgets = []
    cursor_y = margin

    if "clock" in enabled:
        clock_height = min(max(150, int(height * 0.22)), 300)
        widgets.append({
            "type": "XL",
            "widgetClass": "Container",
            "x": margin,
            "y": cursor_y,
            "size": {"width": width - margin * 2, "height": clock_height},
            "texture": None,
            "w": "DigitalClockWidget",
            "bgColor": int(colors[0].removeprefix("#"), 16),
            "bgAlpha": 0.5,
            "cornerRadius": 24,
            "fontFamily": "Rubik",
            "textColor": 0xFFFFFF,
        })
        cursor_y += clock_height + margin

    note = str(scene.get("note") or "").strip()[:500]
    if "note" in enabled and note:
        note_height = min(max(120, int(height * 0.16)), 240)
        widgets.append({
            "type": "TextWidget",
            "widgetClass": "Container",
            "x": margin,
            "y": cursor_y,
            "size": {"width": width - margin * 2, "height": note_height},
            "texture": None,
            "w": "TextWidget",
            "bgColor": int(colors[0].removeprefix("#"), 16),
            "bgAlpha": 0.58,
            "cornerRadius": 20,
            "textData": {
                "text": note,
                "fontFamily": "Montserrat",
                "fontSize": max(18, min(42, int(width * 0.065))),
                "textColor": 0xFFFFFF,
                "textAlign": "center",
                "lineHeight": max(24, min(52, int(width * 0.08))),
                "fontWeight": "600",
                "fontStyle": "normal",
            },
        })

    return {
        "background": {
            "color": int(colors[0].removeprefix("#"), 16),
            "alpha": 1,
            "type": "gradient-texture",
            "constructorData": {
                "type": "gradient",
                "data": {
                    "name": "I-PANEL Mobile",
                    "type": "linear",
                    "colorStops": [
                        {"offset": 0, "color": colors[0]},
                        {"offset": 0.58, "color": colors[1]},
                        {"offset": 1, "color": colors[2]},
                    ],
                    "angle": 135,
                    "isCustom": True,
                },
            },
            "hasConstructorData": True,
        },
        "grid": {"size": 8, "visible": False},
        "display": {"width": width, "height": height},
        "nightMode": {"enabled": False, "start": "23:00", "end": "07:00", "timezone": "Europe/Moscow"},
        "themeSchedule": [],
        "theme_schedule": [],
        "widgets": widgets,
    }


def native_slideshow_theme(profile: dict, panel_id: int, caption: str, interval_seconds: float, player_number: int):
    screen = profile.get("screen") or {}
    width = max(320, int(screen.get("viewport_width") or screen.get("width") or 1080))
    height = max(320, int(screen.get("viewport_height") or screen.get("height") or 1920))
    caption = caption.strip()[:500]
    caption_height = min(max(120, int(height * 0.16)), 260) if caption else 0
    gap = max(12, int(min(width, height) * 0.02)) if caption else 0
    media_height = height - caption_height - gap
    widgets = [{
        "type": "VideoWidget",
        "widgetClass": "Container",
        "x": 0,
        "y": 0,
        "size": {"width": width, "height": media_height},
        "width": width,
        "height": media_height,
        "texture": None,
        "w": "VideoWidget",
        "playerNumber": player_number,
        "player_number": player_number,
        "panelId": panel_id,
        "imageDisplayTime": int(max(2, min(30, interval_seconds))),
        "muted": True,
        "loop": True,
        "bgColor": 0,
        "bgAlpha": 1,
        "cornerRadius": 0,
    }]
    if caption:
        widgets.append({
            "type": "TextWidget",
            "widgetClass": "Container",
            "x": 0,
            "y": media_height + gap,
            "size": {"width": width, "height": caption_height},
            "texture": None,
            "w": "TextWidget",
            "bgColor": 592153,
            "bgAlpha": 1,
            "cornerRadius": 0,
            "textData": {
                "text": caption,
                "fontFamily": "Montserrat",
                "fontSize": max(22, min(58, int(width * 0.06))),
                "textColor": 0xFFFFFF,
                "textAlign": "center",
                "lineHeight": max(28, min(68, int(width * 0.075))),
                "fontWeight": "700",
                "fontStyle": "normal",
            },
        })
    return {
        "source": "mobile-slideshow",
        "background": {"color": 0, "alpha": 1, "type": "color"},
        "grid": {"size": 8, "visible": False},
        "display": {"width": width, "height": height},
        "nightMode": {"enabled": False, "start": "23:00", "end": "07:00", "timezone": "Europe/Moscow"},
        "themeSchedule": [],
        "theme_schedule": [],
        "widgets": widgets,
    }


class PairingRequest(BaseModel):
    platform: str = "android"
    app_version: str = ""
    secure_poll: bool = False
    device: dict = Field(default_factory=dict)
    screen: dict = Field(default_factory=dict)
    capabilities: list[str] = Field(default_factory=list)


def ensure_schema():
    global _schema_ready
    if _schema_ready:
        return
    with _schema_lock:
        if _schema_ready:
            return
        db.execute_query(
            """
            CREATE TABLE IF NOT EXISTS mobile_pairings (
                token VARCHAR(96) PRIMARY KEY,
                poll_secret VARCHAR(128) NULL,
                short_code VARCHAR(12) NOT NULL,
                status VARCHAR(24) NOT NULL DEFAULT 'pending',
                profile JSON NOT NULL,
                panel_id INT NULL,
                fabric_number VARCHAR(255) NULL,
                device_token VARCHAR(128) NULL,
                user_id INT NULL,
                mobile_account_id VARCHAR(96) NULL,
                mobile_account_name VARCHAR(255) NULL,
                created_at DATETIME NOT NULL,
                expires_at DATETIME NOT NULL,
                claimed_at DATETIME NULL,
                last_seen DATETIME NULL,
                screenshot_request_id VARCHAR(36) NULL,
                screenshot_completed_id VARCHAR(36) NULL,
                screenshot_requested_at DATETIME NULL,
                screenshot_completed_at DATETIME NULL,
                INDEX idx_mobile_pairings_code (short_code),
                INDEX idx_mobile_pairings_device (device_token),
                INDEX idx_mobile_pairings_panel (panel_id)
            ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci
            """
        )
        columns = {item["Field"] for item in db.fetch_all("SHOW COLUMNS FROM mobile_pairings")}
        if "poll_secret" not in columns:
            db.execute_query("ALTER TABLE mobile_pairings ADD COLUMN poll_secret VARCHAR(128) NULL")
        if "mobile_account_id" not in columns:
            db.execute_query("ALTER TABLE mobile_pairings ADD COLUMN mobile_account_id VARCHAR(96) NULL")
        if "mobile_account_name" not in columns:
            db.execute_query("ALTER TABLE mobile_pairings ADD COLUMN mobile_account_name VARCHAR(255) NULL")
        if "screenshot_request_id" not in columns:
            db.execute_query("ALTER TABLE mobile_pairings ADD COLUMN screenshot_request_id VARCHAR(36) NULL")
        if "screenshot_completed_id" not in columns:
            db.execute_query("ALTER TABLE mobile_pairings ADD COLUMN screenshot_completed_id VARCHAR(36) NULL")
        if "screenshot_requested_at" not in columns:
            db.execute_query("ALTER TABLE mobile_pairings ADD COLUMN screenshot_requested_at DATETIME NULL")
        if "screenshot_completed_at" not in columns:
            db.execute_query("ALTER TABLE mobile_pairings ADD COLUMN screenshot_completed_at DATETIME NULL")
        db.execute_query("""
            CREATE TABLE IF NOT EXISTS mobile_accounts (
                account_id VARCHAR(96) PRIMARY KEY,
                token_hash CHAR(64) NOT NULL,
                created_at DATETIME NOT NULL,
                INDEX idx_mobile_accounts_token (token_hash)
            ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci
        """)
        _schema_ready = True


@router.post("/accounts", status_code=201)
def create_mobile_account(response: Response):
    ensure_schema()
    account_id = f"mobile-{uuid.uuid4()}"
    account_token = secrets.token_urlsafe(48)
    db.execute_query(
        "INSERT INTO mobile_accounts (account_id, token_hash, created_at) VALUES (%s, %s, UTC_TIMESTAMP())",
        (account_id, hashlib.sha256(account_token.encode()).hexdigest()),
    )
    response.headers["Cache-Control"] = "no-store"
    return {"id": account_id, "token": account_token}


def require_mobile_account(account_id: str, authorization: str | None):
    ensure_schema()
    token = (authorization or "").removeprefix("Bearer ").strip()
    if not token or len(token) > 256:
        raise HTTPException(status_code=401, detail="Mobile account token required")
    row = db.fetch_one("SELECT token_hash FROM mobile_accounts WHERE account_id = %s", (account_id,))
    digest = hashlib.sha256(token.encode()).hexdigest()
    if not row or not secrets.compare_digest(row["token_hash"], digest):
        raise HTTPException(status_code=403, detail="Mobile account access denied")


def request_mobile_screenshot(fabric_number: str):
    ensure_schema()
    row = db.fetch_one(
        "SELECT token FROM mobile_pairings WHERE fabric_number = %s AND status = 'claimed' LIMIT 1",
        (fabric_number,),
    )
    if not row:
        return None
    request_id = str(uuid.uuid4())
    db.execute_query(
        "UPDATE mobile_pairings SET screenshot_request_id = %s, screenshot_requested_at = UTC_TIMESTAMP() WHERE token = %s",
        (request_id, row["token"]),
    )
    return request_id


def mobile_screenshot_history(fabric_number: str):
    ensure_schema()
    row = db.fetch_one(
        "SELECT status, screenshot_request_id, screenshot_completed_id, screenshot_requested_at, screenshot_completed_at "
        "FROM mobile_pairings WHERE fabric_number = %s ORDER BY claimed_at DESC LIMIT 1",
        (fabric_number,),
    )
    if not row:
        return None
    request_id = row.get("screenshot_request_id")
    if not request_id:
        return []
    complete = row.get("screenshot_completed_id") == request_id
    return [{
        "id": request_id,
        "type": "screenshot",
        "label": "Сделать скриншот",
        "status": "completed" if complete else ("cancelled" if row["status"] != "claimed" else "queued"),
        "created_at": row["screenshot_requested_at"].isoformat() if row.get("screenshot_requested_at") else None,
        "finished_at": row["screenshot_completed_at"].isoformat() if complete and row.get("screenshot_completed_at") else None,
    }]


def pairing_row(token: str):
    ensure_schema()
    row = db.fetch_one("SELECT * FROM mobile_pairings WHERE token = %s", (token,))
    if not row:
        raise HTTPException(status_code=404, detail="Pairing not found")
    if row["status"] == "pending" and row["expires_at"] < datetime.utcnow():
        db.execute_query("UPDATE mobile_pairings SET status = 'expired' WHERE token = %s", (token,))
        row["status"] = "expired"
    return row


def serialize_pairing(row, include_credentials=False):
    payload = {
        "token": row["token"],
        "code": row["short_code"],
        "status": row["status"],
        "expires_at": row["expires_at"].isoformat() + "Z",
        "panel_id": row.get("panel_id"),
        "fabric_number": row.get("fabric_number"),
    }
    if include_credentials and row["status"] == "claimed":
        payload["device_id"] = row["fabric_number"]
        payload["device_token"] = row["device_token"]
        payload["player_url"] = (
            f"{PLAYER_BASE_URL}?fabric_number={row['fabric_number']}"
        )
    return payload


def allocate_mobile_fabric_number():
    ensure_schema()
    row = db.fetch_one(
        """
        SELECT MAX(last_fabric) AS last_fabric FROM (
            SELECT MAX(CAST(fabric_number AS UNSIGNED)) AS last_fabric
            FROM mobile_pairings WHERE fabric_number REGEXP '^200[0-9]{5}$'
            UNION ALL
            SELECT MAX(CAST(fabric_number AS UNSIGNED)) AS last_fabric
            FROM panels WHERE fabric_number REGEXP '^200[0-9]{5}$'
        ) mobile_numbers
        """
    )
    last_fabric = int(row["last_fabric"] or (MOBILE_FABRIC_START - 1)) if row else MOBILE_FABRIC_START - 1
    return str(max(MOBILE_FABRIC_START, last_fabric + 1))


def mobile_device_payload(pairing, panel, runtime, screenshot=None):
    last_seen = runtime.get("last_seen") if runtime else pairing.get("last_seen")
    online = bool(last_seen and last_seen >= datetime.utcnow() - timedelta(minutes=15))
    hardware_info = runtime.get("hardware_info") if runtime else {}
    if isinstance(hardware_info, str):
        try:
            hardware_info = json.loads(hardware_info)
        except (TypeError, ValueError):
            hardware_info = {}
    return {
        "id": runtime.get("id") if runtime else pairing.get("panel_id"),
        "name": (runtime.get("name") if runtime else None) or panel.get("comment") or f"Android {pairing['fabric_number']}",
        "fabric_number": pairing["fabric_number"],
        "last_seen": last_seen.isoformat() + "Z" if last_seen else None,
        "online": online,
        "cpu_load": runtime.get("cpu_load") if runtime else None,
        "temperature": runtime.get("temperature") if runtime else None,
        "disk_usage": runtime.get("disk_usage") if runtime else None,
        "last_error": runtime.get("last_error") if runtime else None,
        "hardware_info": hardware_info or {},
        "last_screenshot_at": screenshot["timestamp"].isoformat() + "Z" if screenshot else None,
        "last_screenshot_url": (
            f"/api/mobile/accounts/{pairing['mobile_account_id']}/screenshots/{screenshot['id']}"
            if screenshot else None
        ),
        "panel": panel,
    }


def visible_panels(subject):
    if bool(subject.get("see_all_panels")):
        return db.fetch_all(
            "SELECT panel_id, fabric_number, adress, comment, dimensions FROM panels ORDER BY adress, panel_id"
        )
    return db.fetch_all(
        """
        SELECT DISTINCT p.panel_id, p.fabric_number, p.adress, p.comment, p.dimensions
        FROM panels p
        JOIN users_panels up ON up.panel_id = p.panel_id
        WHERE up.user_id = %s
        ORDER BY p.adress, p.panel_id
        """,
        (subject.get("user_id"),),
    )


@router.post("/pairings")
def create_pairing(payload: PairingRequest):
    ensure_schema()
    token = secrets.token_urlsafe(32)
    poll_secret = secrets.token_urlsafe(48)
    short_code = f"{secrets.randbelow(1_000_000):06d}"
    created_at = datetime.utcnow()
    expires_at = created_at + timedelta(minutes=PAIRING_TTL_MINUTES)
    db.execute_query(
        """
        INSERT INTO mobile_pairings
            (token, poll_secret, short_code, status, profile, created_at, expires_at)
        VALUES (%s, %s, %s, 'pending', %s, %s, %s)
        """,
        (
            token,
            poll_secret,
            short_code,
            json.dumps(payload.model_dump(), ensure_ascii=False),
            created_at,
            expires_at,
        ),
    )
    result = serialize_pairing(pairing_row(token))
    if poll_secret:
        result["poll_secret"] = poll_secret
    result["qr_url"] = f"https://admin.i-panel.pro/devices/pair?token={token}"
    result["web_url"] = f"https://admin.i-panel.pro/api/mobile/pairings/{token}/page"
    return result


@router.get("/pairings/{token}")
def get_pairing(token: str, response: Response, authorization: str | None = Header(default=None)):
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    row = pairing_row(token)
    poll_secret = (authorization or "").removeprefix("Bearer ").strip()
    authorized_screen = bool(row.get("poll_secret")) and secrets.compare_digest(row["poll_secret"], poll_secret)
    return serialize_pairing(row, include_credentials=authorized_screen)


@router.get("/pairings/{token}/panels")
def pairing_panels(
    token: str,
    credentials: JwtAuthorizationCredentials = Security(access_security),
):
    row = pairing_row(token)
    if row["status"] != "pending":
        raise HTTPException(status_code=409, detail="Pairing is no longer active")
    return {"panels": visible_panels(credentials.subject)}


@router.post("/pairings/{token}/claim")
def claim_pairing(
    token: str,
    payload: dict = Body(default={}),
    credentials: JwtAuthorizationCredentials = Security(access_security),
):
    row = pairing_row(token)
    if row["status"] != "pending":
        raise HTTPException(status_code=409, detail="Pairing is no longer active")
    try:
        panel_id = int(payload.get("panel_id"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Panel is required")
    panel = next(
        (item for item in visible_panels(credentials.subject) if int(item["panel_id"]) == panel_id),
        None,
    )
    if not panel or not str(panel.get("fabric_number") or "").strip():
        raise HTTPException(status_code=403, detail="Panel is outside user scope")
    device_token = secrets.token_urlsafe(48)
    db.execute_query(
        """
        UPDATE mobile_pairings
        SET status = 'claimed', panel_id = %s, fabric_number = %s,
            device_token = %s, user_id = %s, claimed_at = UTC_TIMESTAMP()
        WHERE token = %s AND status = 'pending'
        """,
        (
            panel_id,
            str(panel["fabric_number"]),
            device_token,
            credentials.subject.get("user_id"),
            token,
        ),
    )
    return serialize_pairing(pairing_row(token))


def _claim_mobile_pairing(
    token: str,
    payload: dict = Body(default={}),
):
    row = pairing_row(token)
    mobile_account_id = str(payload.get("mobile_account_id") or "").strip()[:96]
    if not mobile_account_id:
        raise HTTPException(status_code=400, detail="Mobile account is required")
    mobile_account_name = str(payload.get("mobile_account_name") or "")[:255]
    if row["status"] == "claimed" and row.get("mobile_account_id") == mobile_account_id:
        return serialize_pairing(row)
    if row["status"] != "pending":
        raise HTTPException(status_code=409, detail="Pairing is no longer active")
    device_token = secrets.token_urlsafe(48)
    db.execute_query(
        """
        UPDATE mobile_pairings
        SET status = 'claiming', device_token = %s
        WHERE token = %s AND status = 'pending' AND expires_at > UTC_TIMESTAMP()
        """,
        (device_token, token),
    )
    reserved = pairing_row(token)
    if reserved["status"] != "claiming" or reserved.get("device_token") != device_token:
        raise HTTPException(status_code=409, detail="Pairing was already claimed or expired")
    fabric_number = allocate_mobile_fabric_number()
    profile = json.loads(row.get("profile") or "{}")
    screen = profile.get("screen") or {}
    dimensions = f"{screen.get('width') or ''}x{screen.get('height') or ''}".strip("x")
    theme = json.dumps(default_mobile_theme(profile), ensure_ascii=False)
    try:
        db.execute_query(
            """
            INSERT INTO panels
                (theme, adress, model_url, fabric_number, comment, dimensions, theme_schedule)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                theme,
                "Мобильный экран",
                "",
                fabric_number,
                mobile_account_name or f"Android {fabric_number}",
                dimensions,
                json.dumps([], ensure_ascii=False),
            ),
        )
        panel = db.fetch_one("SELECT panel_id FROM panels WHERE fabric_number = %s", (fabric_number,))
        db.execute_query(
            """
            UPDATE mobile_pairings
            SET status = 'claimed', panel_id = %s, fabric_number = %s,
                user_id = NULL, mobile_account_id = %s,
                mobile_account_name = %s, claimed_at = UTC_TIMESTAMP()
            WHERE token = %s AND status = 'claiming' AND device_token = %s
            """,
            (panel["panel_id"], fabric_number, mobile_account_id, mobile_account_name, token, device_token),
        )
    except Exception:
        db.execute_query(
            "UPDATE mobile_pairings SET status = 'pending', device_token = NULL WHERE token = %s AND status = 'claiming' AND device_token = %s",
            (token, device_token),
        )
        raise
    result = serialize_pairing(pairing_row(token))
    result["mobile_account_id"] = mobile_account_id
    return result


@router.post("/pairings/{token}/claim-mobile")
def claim_mobile_pairing(token: str, payload: dict = Body(default={}), authorization: str | None = Header(default=None)):
    if str(payload.get("mobile_account_id") or "").startswith("linked-"):
        raise HTTPException(status_code=400, detail="Invalid mobile account")
    require_mobile_account(str(payload.get("mobile_account_id") or ""), authorization)
    return _claim_mobile_pairing(token, payload)


@router.post("/pairings/{token}/claim-user")
def claim_user_pairing(
    token: str,
    credentials: JwtAuthorizationCredentials = Security(access_security),
):
    user_id = int(credentials.subject["user_id"])
    row = pairing_row(token)
    if row["status"] == "pending":
        account_id = f"linked-{secrets.token_urlsafe(32)}"
        _claim_mobile_pairing(token, {
            "mobile_account_id": account_id,
            "mobile_account_name": f"I-PANEL user {user_id}",
        })
        row = pairing_row(token)
    if row["status"] != "claimed" or not str(row.get("mobile_account_id") or "").startswith("linked-"):
        raise HTTPException(status_code=409, detail="Pairing is already owned by another account")
    if row.get("user_id") not in (None, user_id):
        raise HTTPException(status_code=409, detail="Pairing is already owned by another user")
    db.execute_query(
        "UPDATE mobile_pairings SET user_id = %s WHERE token = %s AND status = 'claimed' AND (user_id IS NULL OR user_id = %s)",
        (user_id, token, user_id),
    )
    db.execute_query(
        "INSERT IGNORE INTO users_panels (user_id, panel_id) VALUES (%s, %s)",
        (user_id, row["panel_id"]),
    )
    return serialize_pairing(pairing_row(token))


@router.get("/accounts/{account_id}/devices")
def mobile_account_devices(account_id: str, authorization: str | None = Header(default=None)):
    require_mobile_account(account_id, authorization)
    ensure_schema()
    account_id = str(account_id or "").strip()[:96]
    if not account_id:
        raise HTTPException(status_code=400, detail="Mobile account is required")

    pairings = db.fetch_all(
        """
        SELECT * FROM mobile_pairings
        WHERE mobile_account_id = %s AND status = 'claimed'
        ORDER BY claimed_at DESC
        """,
        (account_id,),
    )
    devices = []
    panels = []
    with monitor_conn() as connection:
        with connection.cursor() as cursor:
            for pairing in pairings:
                panel = db.fetch_one(
                    """
                    SELECT panel_id, fabric_number, adress, comment, dimensions, theme_schedule
                    FROM panels WHERE panel_id = %s OR fabric_number = %s LIMIT 1
                    """,
                    (pairing.get("panel_id"), pairing.get("fabric_number")),
                ) or {
                    "panel_id": pairing.get("panel_id"),
                    "fabric_number": pairing.get("fabric_number"),
                    "adress": "Мобильный экран",
                    "comment": "Мобильный экран",
                    "dimensions": "",
                    "theme_schedule": [],
                }
                cursor.execute(
                    "SELECT * FROM devices WHERE fabric_number = %s LIMIT 1",
                    (pairing.get("fabric_number"),),
                )
                runtime = cursor.fetchone()
                screenshot = None
                if runtime:
                    cursor.execute(
                        "SELECT id, timestamp FROM screenshots WHERE device_id = %s ORDER BY id DESC LIMIT 1",
                        (runtime["id"],),
                    )
                    screenshot = cursor.fetchone()
                devices.append(mobile_device_payload(pairing, panel, runtime, screenshot))
                panels.append(panel)
    return {"devices": devices, "panels": panels, "server_time": datetime.utcnow().isoformat() + "Z"}


@router.get("/accounts/{account_id}/screenshots/{screenshot_id}")
def mobile_account_screenshot(account_id: str, screenshot_id: int, authorization: str | None = Header(default=None)):
    require_mobile_account(account_id, authorization)
    ensure_schema()
    with monitor_conn() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT image_path, device_id FROM screenshots WHERE id = %s",
                (screenshot_id,),
            )
            screenshot = cursor.fetchone()
            if not screenshot:
                raise HTTPException(status_code=404, detail="Screenshot not found")
            cursor.execute("SELECT fabric_number FROM devices WHERE id = %s", (screenshot["device_id"],))
            device = cursor.fetchone()
    if not device or not db.fetch_one(
        "SELECT token FROM mobile_pairings WHERE mobile_account_id = %s AND fabric_number = %s AND status = 'claimed' LIMIT 1",
        (account_id, device["fabric_number"]),
    ):
        raise HTTPException(status_code=404, detail="Screenshot not found")
    relative = str(screenshot["image_path"]).replace("/app/screenshots/", "", 1).lstrip("/")
    target = (SCREENSHOT_ROOT / relative).resolve()
    if not target.is_relative_to(SCREENSHOT_ROOT) or not target.is_file():
        raise HTTPException(status_code=404, detail="Screenshot not found")
    return FileResponse(target, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.post("/accounts/{account_id}/devices/{fabric_number}/theme")
def save_mobile_account_theme(
    account_id: str,
    fabric_number: str,
    payload: dict = Body(default={}),
    authorization: str | None = Header(default=None),
):
    require_mobile_account(account_id, authorization)
    ensure_schema()
    account_id = str(account_id or "").strip()[:96]
    fabric_number = str(fabric_number or "").strip()[:255]
    pairing = db.fetch_one(
        """
        SELECT * FROM mobile_pairings
        WHERE mobile_account_id = %s AND fabric_number = %s AND status = 'claimed'
        ORDER BY claimed_at DESC LIMIT 1
        """,
        (account_id, fabric_number),
    )
    if not pairing:
        raise HTTPException(status_code=404, detail="Device is not attached to this mobile account")
    scene = payload.get("scene") if isinstance(payload.get("scene"), dict) else payload
    profile = json.loads(pairing.get("profile") or "{}")
    theme = mobile_scene_theme(scene, profile)
    db.execute_query(
        "UPDATE panels SET theme = %s, theme_schedule = %s WHERE panel_id = %s AND fabric_number = %s",
        (json.dumps(theme, ensure_ascii=False), json.dumps([], ensure_ascii=False), pairing["panel_id"], fabric_number),
    )
    return {
        "ok": True,
        "panel_id": pairing["panel_id"],
        "fabric_number": fabric_number,
        "theme": theme,
        "updated_at": datetime.utcnow().isoformat() + "Z",
    }


@router.post("/accounts/{account_id}/devices/{fabric_number}/slideshow")
async def save_mobile_slideshow(
    account_id: str,
    fabric_number: str,
    caption: str = Form(default=""),
    interval_seconds: float = Form(default=5),
    files: list[UploadFile] = File(default=[]),
    authorization: str | None = Header(default=None),
):
    require_mobile_account(account_id, authorization)
    return await _save_mobile_slideshow(account_id, fabric_number, caption, interval_seconds, files)


async def _save_mobile_slideshow(account_id, fabric_number, caption, interval_seconds, files):
    ensure_schema()
    account_id = str(account_id or "").strip()[:96]
    fabric_number = str(fabric_number or "").strip()[:255]
    pairing = db.fetch_one(
        """
        SELECT * FROM mobile_pairings
        WHERE mobile_account_id = %s AND fabric_number = %s AND status = 'claimed'
        ORDER BY claimed_at DESC LIMIT 1
        """,
        (account_id, fabric_number),
    )
    if not pairing:
        raise HTTPException(status_code=404, detail="Device is not attached to this mobile account")
    if not files:
        raise HTTPException(status_code=400, detail="Add at least one photo")
    if len(files) > 12:
        raise HTTPException(status_code=400, detail="A slideshow can contain up to 12 photos")

    # Validate every upload before replacing the screen's current media.
    validated = []
    for upload in files:
        content_type = str(upload.content_type or "")
        if content_type not in {"image/jpeg", "image/png", "image/webp"}:
            raise HTTPException(status_code=400, detail="Only image files are supported")
        content = await upload.read(8 * 1024 * 1024 + 1)
        if len(content) > 8 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Each photo must be smaller than 8 MB")
        image = cv2.imdecode(np.frombuffer(content, dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None or image.shape[0] * image.shape[1] > 20_000_000:
            raise HTTPException(status_code=415, detail="Invalid or oversized photo")
        encoded, jpeg = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not encoded:
            raise HTTPException(status_code=415, detail="Photo encoding failed")
        validated.append((jpeg.tobytes(), ".jpg"))

    panel_id = int(pairing["panel_id"])
    profile = json.loads(pairing.get("profile") or "{}")
    target = MOBILE_MEDIA_ROOT / str(panel_id)
    target.mkdir(parents=True, exist_ok=True)
    panel_row = db.fetch_one("SELECT theme FROM panels WHERE panel_id = %s", (panel_id,)) or {}
    try:
        current_theme = json.loads(panel_row.get("theme") or "{}")
    except (TypeError, ValueError):
        current_theme = {}
    current_player = next(
        (
            int(widget.get("playerNumber") or widget.get("player_number"))
            for widget in current_theme.get("widgets", [])
            if widget.get("type") == "VideoWidget"
            and str(widget.get("playerNumber") or widget.get("player_number")) in {"98", "99"}
        ),
        None,
    ) if current_theme.get("source") == "mobile-slideshow" else None
    next_player = 98 if current_player == 99 else 99
    mobile_media_prefix = f"{target.as_posix()}/%"
    inactive_files = db.fetch_all(
        "SELECT url FROM files_new WHERE panel_id = %s AND player_number = %s AND url LIKE %s",
        (panel_id, next_player, mobile_media_prefix),
    )
    db.execute_query(
        "DELETE FROM files_new WHERE panel_id = %s AND player_number = %s AND url LIKE %s",
        (panel_id, next_player, mobile_media_prefix),
    )
    for previous in inactive_files:
        previous_path = Path(str(previous.get("url") or ""))
        if previous_path.parent == target:
            previous_path.unlink(missing_ok=True)

    image_urls = []
    created_paths = []
    interval_seconds = max(2, min(30, interval_seconds))
    try:
        for position, (content, suffix) in enumerate(validated, start=1):
            filename = f"{uuid.uuid4().hex}{suffix}"
            file_path = target / filename
            created_paths.append(file_path)
            file_path.write_bytes(content)
            relative_path = str(file_path).replace("\\", "/")
            db.execute_query(
                """
                INSERT INTO files_new
                    (url, type, player_number, count_play, time_view, position, panel_id)
                VALUES (%s, 'image', %s, 1, %s, %s, %s)
                """,
                (relative_path, next_player, int(interval_seconds), position, panel_id),
            )
            image_urls.append(f"https://admin.i-panel.pro/{relative_path}")

        theme = json.dumps(
            native_slideshow_theme(profile, panel_id, caption, interval_seconds, next_player),
            ensure_ascii=False,
        )
        db.execute_query(
            "UPDATE panels SET theme = %s, theme_schedule = %s WHERE panel_id = %s AND fabric_number = %s",
            (theme, json.dumps([], ensure_ascii=False), panel_id, fabric_number),
        )
    except Exception:
        db.execute_query(
            "DELETE FROM files_new WHERE panel_id = %s AND player_number = %s AND url LIKE %s",
            (panel_id, next_player, mobile_media_prefix),
        )
        for path in created_paths:
            path.unlink(missing_ok=True)
        raise
    old_mobile_files = db.fetch_all(
        "SELECT url FROM files_new WHERE panel_id = %s AND url LIKE %s AND player_number IN (98, 99) AND player_number <> %s",
        (panel_id, mobile_media_prefix, next_player),
    )
    db.execute_query(
        "DELETE FROM files_new WHERE panel_id = %s AND url LIKE %s AND player_number IN (98, 99) AND player_number <> %s",
        (panel_id, mobile_media_prefix, next_player),
    )
    for previous in old_mobile_files:
        previous_path = Path(str(previous.get("url") or ""))
        if previous_path.parent == target:
            previous_path.unlink(missing_ok=True)
    return {
        "ok": True,
        "panel_id": panel_id,
        "fabric_number": fabric_number,
        "image_urls": image_urls,
        "updated_at": datetime.utcnow().isoformat() + "Z",
    }


@router.post("/users/me/devices/{fabric_number}/slideshow")
async def save_user_slideshow(
    fabric_number: str,
    caption: str = Form(default=""),
    interval_seconds: float = Form(default=5),
    files: list[UploadFile] = File(default=[]),
    credentials: JwtAuthorizationCredentials = Security(access_security),
):
    user_id = int(credentials.subject["user_id"])
    pairing = db.fetch_one(
        """
        SELECT mp.mobile_account_id, mp.panel_id
        FROM mobile_pairings mp
        JOIN users_panels up ON up.panel_id = mp.panel_id AND up.user_id = %s
        WHERE mp.user_id = %s AND mp.fabric_number = %s AND mp.status = 'claimed'
        ORDER BY mp.claimed_at DESC LIMIT 1
        """,
        (user_id, user_id, fabric_number),
    )
    if not pairing:
        raise HTTPException(status_code=404, detail="Device is outside user scope")
    return await _save_mobile_slideshow(
        pairing["mobile_account_id"], fabric_number, caption, interval_seconds, files,
    )


def authorized_mobile_device(device_id: str, authorization: str | None):
    ensure_schema()
    token = (authorization or "").removeprefix("Bearer ").strip()
    row = db.fetch_one(
        """
        SELECT * FROM mobile_pairings
        WHERE fabric_number = %s AND device_token = %s AND status = 'claimed'
        ORDER BY claimed_at DESC LIMIT 1
        """,
        (device_id, token),
    )
    if not row:
        raise HTTPException(status_code=401, detail="Invalid device token")
    return row


def optional_metric(value, minimum=0, maximum=100):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and minimum <= number <= maximum else None


@router.post("/devices/{device_id}/heartbeat")
def device_heartbeat(
    device_id: str,
    payload: dict = Body(default={}),
    authorization: str | None = Header(default=None),
):
    row = authorized_mobile_device(device_id, authorization)
    profile = json.loads(row.get("profile") or "{}")
    hardware = payload.get("hardware_info") if isinstance(payload.get("hardware_info"), dict) else {}
    reported_screen = hardware.get("screen") if isinstance(hardware.get("screen"), dict) else {}
    try:
        screen_width = int(reported_screen.get("width"))
        screen_height = int(reported_screen.get("height"))
    except (TypeError, ValueError):
        screen_width = screen_height = 0
    if 320 <= screen_width <= 7680 and 320 <= screen_height <= 7680:
        screen = {**(profile.get("screen") or {}), **reported_screen,
                  "width": screen_width, "height": screen_height}
        if screen != profile.get("screen"):
            profile["screen"] = screen
            db.execute_query(
                "UPDATE mobile_pairings SET profile = %s WHERE token = %s",
                (json.dumps(profile, ensure_ascii=False), row["token"]),
            )
            db.execute_query(
                "UPDATE panels SET dimensions = %s WHERE panel_id = %s AND fabric_number = %s",
                (f"{screen_width}x{screen_height}", row["panel_id"], device_id),
            )
    else:
        screen = profile.get("screen")
    hardware_info = {**hardware, "mobile": True, "screen": screen}
    cpu_load = optional_metric(payload.get("cpu_load"))
    temperature = optional_metric(payload.get("temperature"), -40, 150)
    disk_usage = optional_metric(payload.get("disk_usage"))
    platform = hardware.get("platform") or profile.get("platform") or "mobile"
    name = f"{hardware.get('model') or platform} {device_id}"
    now = datetime.utcnow()
    db.execute_query(
        "UPDATE mobile_pairings SET last_seen = %s WHERE token = %s",
        (now, row["token"]),
    )
    with monitor_conn() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO devices (name, api_key, last_seen, fabric_number, hardware_info, cpu_load, temperature, disk_usage)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    name = VALUES(name), last_seen = VALUES(last_seen),
                    hardware_info = VALUES(hardware_info),
                    cpu_load = VALUES(cpu_load), temperature = VALUES(temperature),
                    disk_usage = VALUES(disk_usage)
                """,
                (
                    name,
                    str(device_id),
                    now,
                    str(device_id),
                    json.dumps(hardware_info, ensure_ascii=False),
                    cpu_load,
                    temperature,
                    disk_usage,
                ),
            )
            cursor.execute("SELECT id FROM devices WHERE fabric_number = %s", (device_id,))
            monitor_device_id = cursor.fetchone()["id"]
            cursor.execute(
                "SELECT timestamp FROM telemetry WHERE device_id = %s ORDER BY timestamp DESC LIMIT 1",
                (monitor_device_id,),
            )
            previous = cursor.fetchone()
            if not previous or now - previous["timestamp"] >= timedelta(minutes=2):
                cursor.execute(
                    """
                    INSERT INTO telemetry (device_id, timestamp, cpu_load, temperature, disk_usage, hardware_info)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (monitor_device_id, now, cpu_load, temperature, disk_usage,
                     json.dumps(hardware_info, ensure_ascii=False)),
                )
        connection.commit()
    return {"ok": True, "server_time": now.isoformat() + "Z"}


@router.get("/devices/{device_id}/commands")
def device_commands(device_id: str, authorization: str | None = Header(default=None)):
    row = authorized_mobile_device(device_id, authorization)
    request_id = row.get("screenshot_request_id")
    return {
        "screenshot_request_id": request_id
        if request_id and request_id != row.get("screenshot_completed_id") else None
    }


@router.delete("/devices/{device_id}/binding")
def revoke_device_binding(device_id: str, authorization: str | None = Header(default=None)):
    row = authorized_mobile_device(device_id, authorization)
    db.execute_query(
        "UPDATE mobile_pairings SET status = 'unpaired', device_token = NULL, last_seen = NULL "
        "WHERE token = %s AND device_token = %s AND status = 'claimed'",
        (row["token"], row["device_token"]),
    )
    with monitor_conn() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE devices SET last_seen = NULL, last_error = %s WHERE fabric_number = %s",
                ("Устройство отвязано", device_id),
            )
        connection.commit()
    return {"ok": True}


@router.post("/devices/{device_id}/screenshot")
async def device_screenshot(
    device_id: str,
    file: UploadFile = File(...),
    request_id: str | None = Form(default=None),
    authorization: str | None = Header(default=None),
):
    pairing = authorized_mobile_device(device_id, authorization)
    image = await file.read(2 * 1024 * 1024 + 1)
    if len(image) > 2 * 1024 * 1024 or not image.startswith(b"\xff\xd8\xff") or not image.endswith(b"\xff\xd9"):
        raise HTTPException(status_code=422, detail="Expected a JPEG screenshot under 2 MB")
    now = datetime.utcnow()
    relative = Path("mobile") / now.strftime("%Y/%m/%d") / f"device_{device_id}_{uuid.uuid4().hex}.jpg"
    target = SCREENSHOT_ROOT / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(image)
    try:
        with monitor_conn() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT id FROM devices WHERE fabric_number = %s", (device_id,))
                device = cursor.fetchone()
                if not device:
                    raise HTTPException(status_code=409, detail="Device has not sent a heartbeat yet")
                cursor.execute(
                    "INSERT INTO screenshots (device_id, timestamp, image_path) VALUES (%s, %s, %s)",
                    (device["id"], now, f"/app/screenshots/{relative}"),
                )
            connection.commit()
        if request_id and request_id == pairing.get("screenshot_request_id"):
            db.execute_query(
                "UPDATE mobile_pairings SET screenshot_completed_id = %s, screenshot_completed_at = UTC_TIMESTAMP() "
                "WHERE token = %s AND screenshot_request_id = %s",
                (request_id, pairing["token"], request_id),
            )
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return {"ok": True, "timestamp": now.isoformat() + "Z"}


@router.get("/pairings/{token}/page", response_class=HTMLResponse)
def pairing_page(token: str):
    pairing_row(token)
    safe_token = json.dumps(token)
    return HTMLResponse(PAIRING_PAGE.replace("__PAIRING_TOKEN__", safe_token))


PAIRING_PAGE = r"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Подключение устройства I-PANEL</title><style>
:root{color-scheme:dark;font-family:Inter,Arial,sans-serif;background:#090a12;color:#f8f8fb}*{box-sizing:border-box;letter-spacing:0}body{margin:0;min-height:100vh;background:#090a12}main{width:min(560px,100%);margin:auto;padding:calc(20px + env(safe-area-inset-top)) 18px 32px}.brand{font-weight:900;font-size:22px}.brand b{color:#c8ff4d}.sub{color:#9296a8;font-size:13px;margin:5px 0 22px}.card{border:1px solid #292c3d;border-radius:8px;background:#121421;padding:18px}.card+.card{margin-top:12px}h1{font-size:22px;margin:0 0 8px}p{color:#9296a8;font-size:13px;line-height:1.5;margin:0 0 18px}label{display:block;color:#b8bbca;font-size:12px;margin:12px 0 6px}input,select{width:100%;height:48px;border:1px solid #34384c;border-radius:6px;background:#1a1d2c;color:#fff;padding:0 13px;font-size:15px}button{width:100%;height:50px;margin-top:16px;border:0;border-radius:6px;background:#8b5cf6;color:#fff;font-size:15px;font-weight:800}button:disabled{opacity:.55}.status{min-height:20px;margin-top:12px;color:#ffbd59;font-size:12px}.ok{color:#c8ff4d}.hidden{display:none}.device{display:flex;align-items:center;gap:12px;margin-bottom:18px}.icon{display:grid;place-items:center;width:44px;height:44px;border-radius:8px;background:#23263a;color:#c8ff4d;font-size:24px}</style></head>
<body><main><div class="brand">I-PANEL <b>MOBILE</b></div><div class="sub">Безопасное подключение экрана</div>
<section class="card" id="login"><h1>Войдите в аккаунт</h1><p>После входа выберите панель, которую нужно вывести на новом устройстве.</p><label>Логин</label><input id="username" autocomplete="username"><label>Пароль</label><input id="password" type="password" autocomplete="current-password"><button id="loginButton">Продолжить</button><div class="status" id="loginStatus"></div></section>
<section class="card hidden" id="claim"><div class="device"><div class="icon">▣</div><div><b>Новое Android-устройство</b><div class="sub" style="margin:3px 0 0">QR-код подтверждён</div></div></div><label>Панель</label><select id="panel"></select><button id="claimButton">Подключить устройство</button><div class="status" id="claimStatus"></div></section>
<section class="card hidden" id="done"><h1>Устройство подключено</h1><p>Тема уже запускается на экране. Устройство появится в мониторинге после первого heartbeat.</p><div class="status ok">Можно закрыть эту страницу</div></section></main>
<script>const token=__PAIRING_TOKEN__;let access='';const $=id=>document.getElementById(id);async function api(path,options={}){const response=await fetch(path,{...options,headers:{'Content-Type':'application/json',...(access?{Authorization:'Bearer '+access}:{}),...(options.headers||{})}});const data=await response.json().catch(()=>({}));if(!response.ok)throw new Error(data.detail||'Ошибка сервера');return data}$('loginButton').onclick=async()=>{const button=$('loginButton');button.disabled=true;$('loginStatus').textContent='Проверяем данные...';try{const auth=await api('/api/users/login',{method:'POST',body:JSON.stringify({username:$('username').value.trim(),password:$('password').value})});access=auth.access_token;const data=await api('/api/mobile/pairings/'+token+'/panels');$('panel').replaceChildren(...data.panels.map(panel=>{const option=document.createElement('option');option.value=String(panel.panel_id);option.textContent=`${panel.adress||panel.comment||'Панель'} · ${panel.fabric_number}`;return option}));if(!data.panels.length)throw new Error('В аккаунте нет доступных панелей');$('login').classList.add('hidden');$('claim').classList.remove('hidden')}catch(error){$('loginStatus').textContent=error.message}finally{button.disabled=false}};$('claimButton').onclick=async()=>{const button=$('claimButton');button.disabled=true;$('claimStatus').textContent='Подключаем...';try{await api('/api/mobile/pairings/'+token+'/claim',{method:'POST',body:JSON.stringify({panel_id:Number($('panel').value)})});$('claim').classList.add('hidden');$('done').classList.remove('hidden')}catch(error){$('claimStatus').textContent=error.message;button.disabled=false}};</script></body></html>"""
