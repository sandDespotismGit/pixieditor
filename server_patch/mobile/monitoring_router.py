from datetime import datetime, timedelta
from pathlib import Path
import json
import os
import threading
import time
import urllib.error
import urllib.request

import pymysql
from fastapi import APIRouter, Body, HTTPException, Security
from fastapi.responses import FileResponse
from fastapi_jwt import JwtAuthorizationCredentials

from src.database.database import db
from src.routers.user_router import access_security

router = APIRouter(prefix="/api/monitoring", tags=["Monitoring"])

MONITOR_DB = {
    "host": "127.0.0.1",
    "port": 3308,
    "user": os.environ["IPANEL_MONITOR_DB_USER"],
    "password": os.environ["IPANEL_MONITOR_DB_PASSWORD"],
    "database": "ipanel_monitor",
    "charset": "utf8mb4",
    "cursorclass": pymysql.cursors.DictCursor,
}
SCREENSHOT_ROOT = Path("/root/monitoring/screenshot_data").resolve()
REMOTE_CONSOLE_URL = os.getenv("IPANEL_REMOTE_CONSOLE_URL", "http://127.0.0.1:18080")
REMOTE_CONSOLE_TOKEN = os.environ["IPANEL_REMOTE_CONSOLE_TOKEN"]
RETENTION_DAYS = 45
DENSE_SCREENSHOT_MINUTES = 60
ARCHIVE_SCREENSHOT_INTERVAL_MINUTES = 60
CLEANUP_INTERVAL_SECONDS = 5 * 60
SCREENSHOT_SOFT_LIMIT_BYTES = 20 * 1024 * 1024 * 1024
SCREENSHOT_HARD_LIMIT_BYTES = 28 * 1024 * 1024 * 1024
ALERT_SETTINGS_PATH = Path("/root/ipanel_telegram_bot/alert_settings.json")
_last_cleanup_at = 0
_cleanup_running = False

DEFAULT_ALERT_SETTINGS = {
    "enabled": True,
    "support_chat_enabled": True,
    "check_interval_sec": 60,
    "offline_minutes": 5,
    "min_repeat_minutes": 30,
    "warning_repeat_minutes": 360,
    "problem_repeat_minutes": 30,
    "types": {
        "offline": True,
        "temperature": True,
        "cpu": True,
        "disk": True,
        "memory": True,
        "screenshot": True,
        "error": True,
        "logs": True,
    },
    "panels": {},
    "thresholds": {
        "temperature_warning": 70,
        "temperature_problem": 80,
        "cpu_warning": 90,
        "cpu_problem": 97,
        "disk_warning": 85,
        "disk_problem": 92,
        "memory_warning_gb": 1.0,
        "memory_problem_gb": 0.3,
        "screenshot_warning_minutes": 10,
        "screenshot_problem_minutes": 20,
    },
}

COMMANDS = {
    "check_status": {"label": "Проверить статус", "timeout": 60, "shell": "date; hostname; uptime; df -h /; free -h; sensors 2>/dev/null || true; ps -eo pid,pcpu,pmem,comm,args | grep -Ei '[i]panel-player|[f]or_devices|[r]emote-console-agent' || true"},
    "screenshot": {"label": "Сделать скриншот", "timeout": 90, "shell": "active_user=$(who | awk '{print $1; exit}'); [ -z \"$active_user\" ] && active_user=ipanel; uid=$(id -u \"$active_user\" 2>/dev/null || echo 1000); out=/tmp/ipanel_manual_screenshot_$(date +%s).png; py=; for c in /home/$active_user/for_devices/venv/bin/python /home/$active_user/for_devices/.venv/bin/python /home/$active_user/.local/share/for_devices/venv/bin/python python3; do if [ -x \"$c\" ] || command -v \"$c\" >/dev/null 2>&1; then py=$c; break; fi; done; if [ -n \"$py\" ]; then runuser -u \"$active_user\" -- env DISPLAY=:0 XDG_RUNTIME_DIR=/run/user/$uid \"$py\" -c 'import sys, mss, mss.tools; out=sys.argv[1]; sct=mss.mss(); mon=sct.monitors[0]; img=sct.grab(mon); mss.tools.to_png(img.rgb, img.size, output=out)' \"$out\" 2>/tmp/ipanel_manual_screenshot.err || true; fi; [ -s \"$out\" ] || runuser -u \"$active_user\" -- env DISPLAY=:0 XDG_RUNTIME_DIR=/run/user/$uid spectacle -b -n -o \"$out\" 2>/dev/null || true; [ -s \"$out\" ] || runuser -u \"$active_user\" -- env DISPLAY=:0 XDG_RUNTIME_DIR=/run/user/$uid gnome-screenshot -f \"$out\" 2>/dev/null || true; if [ -s \"$out\" ]; then echo manual_screenshot=$out; ls -lh \"$out\"; else echo screenshot_failed; cat /tmp/ipanel_manual_screenshot.err 2>/dev/null || true; fi"},
    "restart_player": {"label": "Перезапустить Player", "timeout": 120, "shell": "active_user=$(who | awk '{print $1; exit}'); [ -z \"$active_user\" ] && active_user=ipanel; uid=$(id -u \"$active_user\" 2>/dev/null || echo 1000); pkill -f '/opt/iPanel Player/ipanel-player' || true; sleep 2; runuser -u \"$active_user\" -- env DISPLAY=:0 XDG_RUNTIME_DIR=/run/user/$uid nohup '/opt/iPanel Player/ipanel-player' --no-sandbox --disable-accelerated-video-decode --disable-features=VaapiVideoDecoder,VaapiVideoEncoder,UseChromeOSDirectVideoDecoder >/tmp/ipanel-player-restart.log 2>&1 & sleep 5; pgrep -af ipanel-player || true; tail -80 /tmp/ipanel-player-restart.log 2>/dev/null || true"},
    "retry_content": {"label": "Обновить контент", "timeout": 120, "shell": "active_user=$(who | awk '{print $1; exit}'); [ -z \"$active_user\" ] && active_user=ipanel; uid=$(id -u \"$active_user\" 2>/dev/null || echo 1000); pkill -f '/opt/iPanel Player/ipanel-player' || true; rm -rf /home/$active_user/.cache/ipanel-player/Cache /home/$active_user/.config/ipanel-player/Cache 2>/dev/null || true; runuser -u \"$active_user\" -- env DISPLAY=:0 XDG_RUNTIME_DIR=/run/user/$uid nohup '/opt/iPanel Player/ipanel-player' --no-sandbox >/tmp/ipanel-player-content-retry.log 2>&1 & sleep 5; pgrep -af ipanel-player || true"},
    "restart_agent": {"label": "Перезапустить Agent", "timeout": 90, "shell": "active_user=$(who | awk '{print $1; exit}'); [ -z \"$active_user\" ] && active_user=ipanel; uid=$(id -u \"$active_user\" 2>/dev/null || echo 1000); pkill -f '/home/.*/for_devices/for_devices.py' || true; if [ -x /home/$active_user/.local/bin/start-for-devices-agent.sh ]; then runuser -u \"$active_user\" -- bash -lc 'nohup ~/.local/bin/start-for-devices-agent.sh >/tmp/for-devices-restart.log 2>&1 &' ; fi; sleep 5; pgrep -af 'for_devices.py|remote-console-agent' || true; tail -80 /tmp/for-devices-restart.log 2>/dev/null || true"},
    "get_logs": {"label": "Получить последние логи", "timeout": 60, "shell": "active_user=$(who | awk '{print $1; exit}'); [ -z \"$active_user\" ] && active_user=ipanel; for f in /tmp/ipanel-player*.log /home/$active_user/.local/share/for_devices/*.log /var/log/syslog; do [ -f \"$f\" ] && echo '---' $f && tail -80 \"$f\"; done"},
    "reboot_panel": {"label": "Перезагрузить панель", "timeout": 30, "shell": "nohup bash -lc 'sleep 2; systemctl reboot' >/tmp/ipanel-reboot.log 2>&1 & echo reboot_queued"},
}


def enrich_command_item(item):
    if not isinstance(item, dict):
        return item
    shell = str(item.get("command") or "").strip()
    for command_type, command in COMMANDS.items():
        if shell == str(command.get("shell") or "").strip():
            item["type"] = command_type
            item["label"] = command.get("label")
            break
    return item


def enrich_command_history(payload):
    if isinstance(payload, list):
        return [enrich_command_item(item) for item in payload]
    if isinstance(payload, dict):
        for key in ("items", "commands", "history"):
            if isinstance(payload.get(key), list):
                payload[key] = [enrich_command_item(item) for item in payload[key]]
        return payload
    return payload


def monitor_conn():
    return pymysql.connect(**MONITOR_DB)


def parse_dt(value, fallback=None):
    if not value:
        return fallback
    if isinstance(value, datetime):
        return value
    raw = str(value).strip().replace("Z", "")
    for fmt in (
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
    ):
        try:
            if "%f" in fmt:
                candidate = raw[:26]
            elif fmt.endswith("%H:%M"):
                candidate = raw[:16]
            elif "T" in fmt or " " in fmt:
                candidate = raw[:19]
            else:
                candidate = raw[:10]
            return datetime.strptime(candidate, fmt)
        except Exception:
            continue
    try:
        return datetime.fromisoformat(raw)
    except Exception:
        return fallback


def normalize_range(from_at=None, to_at=None):
    now = datetime.utcnow()
    earliest = now - timedelta(days=RETENTION_DAYS)
    start = parse_dt(from_at, now - timedelta(hours=24))
    end = parse_dt(to_at, now)
    if start < earliest:
        start = earliest
    if end < start:
        end = start + timedelta(minutes=1)
    if end > now + timedelta(minutes=5):
        end = now + timedelta(minutes=5)
    return start, end


def screenshot_path(image_path):
    if not image_path:
        return None
    rel = str(image_path).replace("/app/screenshots/", "").lstrip("/")
    target = (SCREENSHOT_ROOT / rel).resolve()
    if not str(target).startswith(str(SCREENSHOT_ROOT)):
        return None
    return target


def compress_screenshot_file(target, aggressive=False):
    if not target or not target.exists() or target.stat().st_size < 180 * 1024:
        return
    suffix = target.suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png"}:
        return
    try:
        from PIL import Image
    except Exception:
        return
    try:
        before = target.stat().st_size
        with Image.open(target) as image:
            image = image.convert("RGB")
            if suffix in {".jpg", ".jpeg"}:
                image.save(target, "JPEG", quality=42 if aggressive else 58, optimize=True, progressive=True)
            else:
                if aggressive:
                    jpg_target = target.with_suffix(".jpg")
                    image.save(jpg_target, "JPEG", quality=42, optimize=True, progressive=True)
                    if jpg_target.exists() and jpg_target.stat().st_size < before:
                        target.unlink(missing_ok=True)
                else:
                    image.save(target, "PNG", optimize=True, compress_level=9)
        after = target.stat().st_size
        if after >= before:
            return
    except Exception:
        return


def screenshot_storage_size():
    total = 0
    try:
        for path in SCREENSHOT_ROOT.rglob("*"):
            if path.is_file():
                total += path.stat().st_size
    except Exception:
        return 0
    return total


def cleanup_monitoring_storage(force=False):
    global _last_cleanup_at, _cleanup_running
    now_ts = time.time()
    if not force and now_ts - _last_cleanup_at < CLEANUP_INTERVAL_SECONDS:
        return
    _last_cleanup_at = now_ts
    cutoff = datetime.utcnow() - timedelta(days=RETENTION_DAYS)
    dense_cutoff = datetime.utcnow() - timedelta(minutes=DENSE_SCREENSHOT_MINUTES)

    old_screenshots = []
    archive_screenshots = []
    compress_candidates = []
    old_keep_candidates = []
    lock_acquired = False
    conn = None
    try:
        conn = monitor_conn()
        with conn:
            with conn.cursor() as cur:
                cur.execute("SELECT GET_LOCK('ipanel_screenshot_cleanup', 0) AS acquired")
                lock_acquired = bool(cur.fetchone().get("acquired"))
                if not lock_acquired:
                    return

                cur.execute("SELECT id, image_path FROM screenshots WHERE timestamp < %s", (cutoff,))
                old_screenshots = cur.fetchall()
                if old_screenshots:
                    cur.execute("DELETE FROM screenshots WHERE timestamp < %s", (cutoff,))

                cur.execute(
                    """
                    SELECT id, image_path
                    FROM (
                        SELECT id, image_path,
                               ROW_NUMBER() OVER (
                                   PARTITION BY device_id, DATE_FORMAT(timestamp, '%%Y-%%m-%%d %%H')
                                   ORDER BY timestamp DESC, id DESC
                               ) AS row_number_in_hour
                        FROM screenshots
                        WHERE timestamp >= %s AND timestamp < %s
                    ) ranked
                    WHERE row_number_in_hour > 1
                    """,
                    (cutoff, dense_cutoff),
                )
                archive_screenshots = cur.fetchall()
                for offset in range(0, len(archive_screenshots), 500):
                    ids = [row["id"] for row in archive_screenshots[offset : offset + 500]]
                    placeholders = ",".join(["%s"] * len(ids))
                    cur.execute(f"DELETE FROM screenshots WHERE id IN ({placeholders})", ids)

                cur.execute(
                    """
                    SELECT id, image_path
                    FROM screenshots
                    WHERE timestamp >= %s AND timestamp < %s
                    ORDER BY id DESC
                    LIMIT 250
                    """,
                    (cutoff, dense_cutoff),
                )
                compress_candidates = cur.fetchall()
                cur.execute(
                    """
                    SELECT id, image_path
                    FROM screenshots
                    WHERE timestamp >= %s AND timestamp < %s
                    ORDER BY timestamp ASC
                    LIMIT 1500
                    """,
                    (cutoff, dense_cutoff),
                )
                old_keep_candidates = cur.fetchall()

                for table in ("telemetry", "errors", "device_logs"):
                    cur.execute(f"DELETE FROM {table} WHERE timestamp < %s", (cutoff,))
                conn.commit()

        removed_paths = {
            str(row.get("image_path"))
            for row in [*old_screenshots, *archive_screenshots]
            if row.get("image_path")
        }
        for image_path in removed_paths:
            target = screenshot_path(image_path)
            if target and target.exists():
                try:
                    target.unlink()
                except Exception:
                    pass
        for row in list(compress_candidates or []):
            compress_screenshot_file(screenshot_path(row.get("image_path")))
        if screenshot_storage_size() > SCREENSHOT_SOFT_LIMIT_BYTES:
            for row in list(old_keep_candidates or []):
                compress_screenshot_file(screenshot_path(row.get("image_path")), aggressive=True)
        db.execute_query("DELETE FROM monitoring_audit WHERE created_at < %s", (cutoff,))
    except Exception as error:
        print(f"monitoring cleanup skipped: {error}")
    finally:
        if lock_acquired and conn:
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT RELEASE_LOCK('ipanel_screenshot_cleanup')")
            except Exception:
                pass
        _cleanup_running = False


def schedule_cleanup():
    global _last_cleanup_at, _cleanup_running
    now_ts = time.time()
    if _cleanup_running or now_ts - _last_cleanup_at < CLEANUP_INTERVAL_SECONDS:
        return
    _last_cleanup_at = now_ts
    _cleanup_running = True
    threading.Thread(target=cleanup_monitoring_storage, kwargs={"force": True}, daemon=True).start()


def boolish(value):
    return bool(int(value or 0))


def deep_merge_settings(base, incoming):
    result = json.loads(json.dumps(base))
    if not isinstance(incoming, dict):
        return result
    for key, value in incoming.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key].update(value)
        elif key in result:
            result[key] = value
    return result


def normalize_alert_settings(payload=None):
    settings = deep_merge_settings(DEFAULT_ALERT_SETTINGS, payload or {})
    for key in ("enabled", "support_chat_enabled"):
        settings[key] = bool(settings.get(key))
    for key, minimum, maximum in (
        ("check_interval_sec", 15, 3600),
        ("offline_minutes", 1, 1440),
        ("min_repeat_minutes", 1, 1440),
        ("warning_repeat_minutes", 1, 1440),
        ("problem_repeat_minutes", 1, 1440),
    ):
        try:
            settings[key] = max(minimum, min(maximum, int(settings.get(key))))
        except Exception:
            settings[key] = DEFAULT_ALERT_SETTINGS[key]
    settings["types"] = {
        key: bool(settings.get("types", {}).get(key, DEFAULT_ALERT_SETTINGS["types"][key]))
        for key in DEFAULT_ALERT_SETTINGS["types"]
    }
    panels = settings.get("panels") if isinstance(settings.get("panels"), dict) else {}
    settings["panels"] = {str(key): bool(value) for key, value in panels.items() if str(key).strip()}
    normalized_thresholds = {}
    for key, default in DEFAULT_ALERT_SETTINGS["thresholds"].items():
        try:
            normalized_thresholds[key] = float(settings.get("thresholds", {}).get(key, default))
        except Exception:
            normalized_thresholds[key] = default
    settings["thresholds"] = normalized_thresholds
    return settings


def read_alert_settings():
    try:
        if ALERT_SETTINGS_PATH.exists():
            return normalize_alert_settings(json.loads(ALERT_SETTINGS_PATH.read_text(encoding="utf-8")))
    except Exception:
        pass
    return normalize_alert_settings()


def write_alert_settings(settings):
    ALERT_SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    normalized = normalize_alert_settings(settings)
    ALERT_SETTINGS_PATH.write_text(json.dumps(normalized, ensure_ascii=False, indent=2), encoding="utf-8")
    return normalized


def get_current_user(credentials):
    subject = credentials.subject or {}
    user_id = subject.get("user_id")
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid token")
    row = db.fetch_one(
        """
        SELECT u.user_id, u.username, u.role_id,
               r.see_all_panels, r.only_my_panel,
               COALESCE(r.monitoring_view, 0) AS monitoring_view,
               COALESCE(r.monitoring_control, 0) AS monitoring_control,
               COALESCE(r.repair_console_access, 0) AS repair_console_access,
               COALESCE(r.incidents_manage, 0) AS incidents_manage,
               COALESCE(r.tickets_manage, 0) AS tickets_manage,
               COALESCE(r.monitoring_settings, 0) AS monitoring_settings,
               COALESCE(r.remote_control_panel, 0) AS remote_control_panel
        FROM users u JOIN roles r ON u.role_id = r.role_id
        WHERE u.user_id = %s
        """,
        (user_id,),
    )
    if not row:
        raise HTTPException(status_code=401, detail="User not found")
    return row


def assert_access(user, permission="monitoring_view"):
    if not boolish(user.get("remote_control_panel")) or not boolish(user.get(permission)):
        raise HTTPException(status_code=403, detail="Monitoring access denied")


def assert_main_monitoring_admin(user):
    if not (int(user.get("role_id") or 0) == 1 and boolish(user.get("monitoring_settings")) and boolish(user.get("remote_control_panel"))):
        raise HTTPException(status_code=403, detail="Monitoring settings access denied")


def visible_panel_ids(user):
    if boolish(user.get("see_all_panels")):
        rows = db.fetch_all("SELECT panel_id FROM panels")
    else:
        rows = db.fetch_all("SELECT panel_id FROM users_panels WHERE user_id = %s", (user["user_id"],))
    return {int(row["panel_id"]) for row in rows}


def panel_by_fabric(fabric_number):
    return db.fetch_one("SELECT panel_id, fabric_number, adress, comment, dimensions FROM panels WHERE fabric_number = %s", (str(fabric_number),))


def assert_panel_scope(user, fabric_number):
    panel = panel_by_fabric(fabric_number)
    if not panel or int(panel["panel_id"]) not in visible_panel_ids(user):
        raise HTTPException(status_code=403, detail="Panel is outside user scope")
    return panel


def audit(user, action, panel_fabric=None, result="success", details=None):
    db.execute_query(
        """
        INSERT INTO monitoring_audit (user_id, username, action, panel_fabric, result, details, created_at)
        VALUES (%s, %s, %s, %s, %s, %s, NOW())
        """,
        (user["user_id"], user["username"], action, panel_fabric, result, json.dumps(details or {}, ensure_ascii=False)),
    )


def screenshot_url(path):
    if not path:
        return None
    with monitor_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM screenshots WHERE image_path = %s ORDER BY id DESC LIMIT 1", (path,))
            row = cur.fetchone()
    return f"/api/monitoring/screenshots/{row['id']}" if row else None


def decode_json_field(value, fallback=None):
    if value is None or value == "":
        return fallback
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except Exception:
        return fallback


def latest_metric_values(device_id):
    values = {"cpu_load": None, "temperature": None, "disk_usage": None}
    with monitor_conn() as conn:
        with conn.cursor() as cur:
            for field in values:
                cur.execute(
                    f"""
                    SELECT {field}
                    FROM telemetry
                    WHERE device_id = %s AND {field} IS NOT NULL
                    ORDER BY timestamp DESC
                    LIMIT 1
                    """,
                    (device_id,),
                )
                row = cur.fetchone()
                if row:
                    values[field] = row.get(field)
    return values


def row_to_device(row):
    last_seen = row.get("last_seen")
    last_screenshot_at = row.get("last_screenshot_at")
    online = bool(last_seen and last_seen >= datetime.utcnow() - timedelta(minutes=15))
    screenshot_id = row.get("last_screenshot_id")
    latest = row.get("latest_metrics") or {
        "cpu_load": row.get("latest_cpu_load"),
        "temperature": row.get("latest_temperature"),
        "disk_usage": row.get("latest_disk_usage"),
    }
    return {
        "id": row.get("id"),
        "name": row.get("name"),
        "fabric_number": row.get("fabric_number"),
        "last_seen": last_seen.isoformat() if last_seen else None,
        "online": online,
        "cpu_load": row.get("cpu_load") if row.get("cpu_load") is not None else latest.get("cpu_load"),
        "temperature": row.get("temperature") if row.get("temperature") is not None else latest.get("temperature"),
        "disk_usage": row.get("disk_usage") if row.get("disk_usage") is not None else latest.get("disk_usage"),
        "last_error": row.get("last_error"),
        "last_screenshot_at": last_screenshot_at.isoformat() if last_screenshot_at else None,
        "last_screenshot_url": f"/api/monitoring/screenshots/{screenshot_id}" if screenshot_id else None,
        "hardware_info": decode_json_field(row.get("hardware_info"), {}),
        "night_mode": decode_json_field(row.get("night_mode"), {}),
        "theme_schedule": decode_json_field(row.get("theme_schedule"), []),
        "panel": row.get("panel_meta") or {},
    }


@router.get("/devices")
def devices(credentials: JwtAuthorizationCredentials = Security(access_security)):
    user = get_current_user(credentials)
    assert_access(user)
    schedule_cleanup()
    allowed = visible_panel_ids(user)
    with monitor_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT d.*, s.id AS last_screenshot_id, s.timestamp AS last_screenshot_at, s.image_path AS last_screenshot_path
                FROM devices d
                LEFT JOIN (
                    SELECT device_id, MAX(id) AS last_screenshot_id
                    FROM screenshots
                    GROUP BY device_id
                ) latest_s ON latest_s.device_id = d.id
                LEFT JOIN screenshots s ON s.id = latest_s.last_screenshot_id
                ORDER BY d.name, d.fabric_number
                """
            )
            rows = cur.fetchall()
    result = []
    for row in rows:
        panel = panel_by_fabric(row.get("fabric_number")) if row.get("fabric_number") else None
        if not panel or int(panel["panel_id"]) not in allowed:
            continue
        row["panel_meta"] = panel
        result.append(row_to_device(row))
    return {"devices": result, "server_time": datetime.now().isoformat()}


@router.get("/devices/{fabric_number}")
def device_card(
    fabric_number: str,
    from_at: str | None = None,
    to_at: str | None = None,
    credentials: JwtAuthorizationCredentials = Security(access_security),
):
    user = get_current_user(credentials)
    assert_access(user)
    panel = assert_panel_scope(user, fabric_number)
    schedule_cleanup()
    start, end = normalize_range(from_at, to_at)
    with monitor_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM devices WHERE fabric_number = %s", (fabric_number,))
            device = cur.fetchone()
            if not device:
                raise HTTPException(status_code=404, detail="Device not found")
            cur.execute(
                """
                SELECT *
                FROM telemetry
                WHERE device_id = %s AND timestamp BETWEEN %s AND %s
                ORDER BY timestamp ASC
                LIMIT 5000
                """,
                (device["id"], start, end),
            )
            telemetry = cur.fetchall()
            cur.execute(
                """
                SELECT *
                FROM screenshots
                WHERE device_id = %s AND timestamp BETWEEN %s AND %s
                ORDER BY timestamp DESC
                LIMIT 5000
                """,
                (device["id"], start, end),
            )
            screenshots = cur.fetchall()
            cur.execute("SELECT * FROM errors WHERE device_id = %s AND timestamp BETWEEN %s AND %s ORDER BY timestamp DESC LIMIT 500", (device["id"], start, end))
            errors = cur.fetchall()
            cur.execute("SELECT * FROM device_logs WHERE device_id = %s AND timestamp BETWEEN %s AND %s ORDER BY timestamp DESC LIMIT 500", (device["id"], start, end))
            logs = cur.fetchall()
    latest_screenshot = screenshots[0] if screenshots else None
    device["last_screenshot_at"] = latest_screenshot.get("timestamp") if latest_screenshot else None
    device["last_screenshot_path"] = latest_screenshot.get("image_path") if latest_screenshot else None
    device["last_screenshot_id"] = latest_screenshot.get("id") if latest_screenshot else None
    device["panel_meta"] = panel
    latest_metrics = latest_metric_values(device["id"])
    for metric_key in ("cpu_load", "temperature", "disk_usage"):
        if latest_metrics.get(metric_key) is None and device.get(metric_key) is not None:
            latest_metrics[metric_key] = device.get(metric_key)
    device["latest_metrics"] = latest_metrics
    filled_telemetry = []
    last_values = dict(device["latest_metrics"])
    for r in telemetry:
        item = {
            "timestamp": r["timestamp"].isoformat() if r.get("timestamp") else None,
            "cpu_load": r.get("cpu_load") if r.get("cpu_load") is not None else last_values.get("cpu_load"),
            "temperature": r.get("temperature") if r.get("temperature") is not None else last_values.get("temperature"),
            "disk_usage": r.get("disk_usage") if r.get("disk_usage") is not None else last_values.get("disk_usage"),
            "screenshot_url": None,
            "hardware_info": decode_json_field(r.get("hardware_info"), {}),
            "night_mode": decode_json_field(r.get("night_mode"), {}),
            "theme_schedule": decode_json_field(r.get("theme_schedule"), []),
        }
        if r.get("cpu_load") is not None:
            last_values["cpu_load"] = r.get("cpu_load")
        if r.get("temperature") is not None:
            last_values["temperature"] = r.get("temperature")
        if r.get("disk_usage") is not None:
            last_values["disk_usage"] = r.get("disk_usage")
        filled_telemetry.append(item)
    audit(user, "monitoring.device.view", fabric_number)
    return {
        "device": row_to_device(device),
        "telemetry": filled_telemetry,
        "screenshots": [{"id": r["id"], "timestamp": r["timestamp"].isoformat() if r.get("timestamp") else None, "url": f"/api/monitoring/screenshots/{r['id']}"} for r in screenshots],
        "errors": [{"timestamp": r["timestamp"].isoformat(), "message": r["error_message"]} for r in errors],
        "logs": [{"timestamp": r["timestamp"].isoformat(), "type": r["log_type"], "text": r["log_text"]} for r in logs],
        "commands": [{"type": k, "label": v["label"]} for k, v in COMMANDS.items()],
    }


@router.get("/screenshots/{screenshot_id}")
def screenshot_file(screenshot_id: int, credentials: JwtAuthorizationCredentials = Security(access_security)):
    user = get_current_user(credentials)
    assert_access(user)
    with monitor_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT s.*, d.fabric_number FROM screenshots s JOIN devices d ON d.id = s.device_id WHERE s.id = %s", (screenshot_id,))
            row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Screenshot not found")
    assert_panel_scope(user, row["fabric_number"])
    target = screenshot_path(row["image_path"])
    if not str(target).startswith(str(SCREENSHOT_ROOT)) or not target.exists():
        raise HTTPException(status_code=404, detail="Screenshot file not found")
    return FileResponse(target)


@router.get("/audit")
def audit_log(
    fabric_number: str | None = None,
    from_at: str | None = None,
    to_at: str | None = None,
    credentials: JwtAuthorizationCredentials = Security(access_security),
):
    user = get_current_user(credentials)
    assert_access(user)
    start, end = normalize_range(from_at, to_at)
    params = [start, end]
    where_parts = ["created_at BETWEEN %s AND %s"]
    if fabric_number:
        assert_panel_scope(user, fabric_number)
        params.append(fabric_number)
        where_parts.append("panel_fabric = %s")
    where = "WHERE " + " AND ".join(where_parts)
    rows = db.fetch_all(f"SELECT * FROM monitoring_audit {where} ORDER BY created_at DESC LIMIT 500", tuple(params))
    return {"items": [{"id": r["id"], "created_at": r["created_at"].isoformat() if r.get("created_at") else None, "username": r["username"], "action": r["action"], "panel_fabric": r["panel_fabric"], "result": r["result"], "details": r["details"]} for r in rows]}


@router.get("/alert-settings")
def get_alert_settings(credentials: JwtAuthorizationCredentials = Security(access_security)):
    user = get_current_user(credentials)
    assert_main_monitoring_admin(user)
    audit(user, "monitoring.alert_settings.view")
    return read_alert_settings()


@router.post("/alert-settings")
def update_alert_settings(payload: dict = Body(default={}), credentials: JwtAuthorizationCredentials = Security(access_security)):
    user = get_current_user(credentials)
    assert_main_monitoring_admin(user)
    settings = write_alert_settings(payload)
    audit(user, "monitoring.alert_settings.update", details={"enabled": settings.get("enabled"), "types": settings.get("types")})
    return settings


@router.post("/devices/{fabric_number}/commands")
def run_command(fabric_number: str, payload: dict = Body(default={}), credentials: JwtAuthorizationCredentials = Security(access_security)):
    user = get_current_user(credentials)
    assert_access(user, "monitoring_control")
    assert_panel_scope(user, fabric_number)
    command_type = payload.get("type")
    if command_type not in COMMANDS:
        audit(user, "monitoring.command.denied", fabric_number, "failed", {"type": command_type})
        raise HTTPException(status_code=400, detail="Unsupported command")
    if command_type == "reboot_panel" and payload.get("confirm") != fabric_number:
        raise HTTPException(status_code=400, detail="Reboot requires fabric number confirmation")
    command = COMMANDS[command_type]
    body = json.dumps({"command": command["shell"], "timeout_seconds": command["timeout"]}).encode("utf-8")
    request = urllib.request.Request(f"{REMOTE_CONSOLE_URL}/api/devices/{fabric_number}/commands", data=body, method="POST", headers={"Content-Type": "application/json", "X-Admin-Token": REMOTE_CONSOLE_TOKEN})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="ignore")
        audit(user, "monitoring.command.failed", fabric_number, "failed", {"type": command_type, "error": detail})
        raise HTTPException(status_code=502, detail=detail or "Remote console rejected command")
    except Exception as error:
        audit(user, "monitoring.command.failed", fabric_number, "failed", {"type": command_type, "error": str(error)})
        raise HTTPException(status_code=502, detail="Remote console unavailable")
    result["type"] = command_type
    result["label"] = command["label"]
    audit(user, "monitoring.command.queued", fabric_number, "success", {"type": command_type, "command_id": result.get("id")})
    return result


@router.get("/devices/{fabric_number}/commands")
def command_history(fabric_number: str, credentials: JwtAuthorizationCredentials = Security(access_security)):
    user = get_current_user(credentials)
    assert_access(user)
    assert_panel_scope(user, fabric_number)
    request = urllib.request.Request(f"{REMOTE_CONSOLE_URL}/api/devices/{fabric_number}/commands?limit=20", method="GET", headers={"X-Admin-Token": REMOTE_CONSOLE_TOKEN})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return enrich_command_history(json.loads(response.read().decode("utf-8")))
    except Exception:
        return []
