from fastapi import APIRouter, File, HTTPException, Request, UploadFile, Security
from pathlib import Path
import uuid
import os
import shutil
import subprocess
from typing import List, Optional

import cv2
from fastapi_jwt import JwtAuthorizationCredentials

from src.models.models import FileModel
from src.repository import new_file_repository, panel_repository
from src.database.database import db
from src.routers.user_router import access_security

router = APIRouter(
    prefix="/api/new_file",
    tags=["New File CRUD"],
)

UPLOAD_DIR = Path("static").resolve()
UPLOAD_DIR.mkdir(exist_ok=True)
CHUNK_SIZE = 1024 * 1024
MAX_BULK_FILES = 12
MEDIA_EXTENSIONS = {
    "image": {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"},
    "video": {".mp4", ".avi", ".mov", ".mkv", ".webm", ".flv", ".wmv"},
    "audio": {".mp3", ".wav", ".ogg", ".m4a", ".flac", ".aac"},
}
MAX_BYTES = {"image": 10 * 1024 * 1024, "audio": 20 * 1024 * 1024, "video": 200 * 1024 * 1024}


def require_panel_access(panel_id: int, subject: dict):
    if bool(subject.get("see_all_panels")):
        return
    row = db.fetch_one(
        "SELECT panel_id FROM users_panels WHERE user_id = %s AND panel_id = %s LIMIT 1",
        (subject.get("user_id"), panel_id),
    )
    if not row:
        raise HTTPException(status_code=403, detail="Panel is outside user scope")


def safe_media_path(value: str, panel_id: int) -> Path:
    target = Path(value).resolve()
    directory = (UPLOAD_DIR / str(panel_id)).resolve()
    if not target.is_relative_to(directory):
        raise HTTPException(status_code=400, detail="Invalid media path")
    return target


def resolve_panel_id(value: int | str):
    raw_value = str(value).strip()
    if not raw_value:
        raise HTTPException(status_code=400, detail="Panel id is required")

    panel = None
    if raw_value.isdigit():
        panel = panel_repository.get_panel_by_id(int(raw_value))
        if panel:
            return int(panel["panel_id"])

    panel = panel_repository.get_panel_by_fabric(raw_value)
    if not panel:
        raise HTTPException(status_code=404, detail="Panel not found")
    return int(panel["panel_id"])


def is_video_file(filename: str) -> bool:
    video_extensions = {".mp4", ".avi", ".mov", ".mkv", ".webm", ".flv", ".wmv"}
    return Path(filename).suffix.lower() in video_extensions


def is_mp4_file(filename: str) -> bool:
    return Path(filename).suffix.lower() == ".mp4"


def generate_unique_filename(original_filename: str, panel_id: int) -> str:
    ext = Path(original_filename or "").suffix.lower()
    if ext not in set().union(*MEDIA_EXTENSIONS.values()):
        raise HTTPException(status_code=415, detail="Unsupported media type")
    return f"{uuid.uuid4().hex}{ext}"


def check_file_exists(panel_dir: Path, filename: str) -> Optional[Path]:
    file_path = panel_dir / filename
    if file_path.exists():
        name, ext = os.path.splitext(filename)
        counter = 1
        while (panel_dir / f"{name}_{counter}{ext}").exists():
            counter += 1
        return panel_dir / f"{name}_{counter}{ext}"
    return file_path


async def save_upload_file(upload_file: UploadFile, destination: Path, limit: int):
    size = 0
    with open(destination, "wb") as buffer:
        while True:
            chunk = await upload_file.read(CHUNK_SIZE)
            if not chunk:
                break
            size += len(chunk)
            if size > limit:
                buffer.close()
                destination.unlink(missing_ok=True)
                raise HTTPException(status_code=413, detail="Media file is too large")
            buffer.write(chunk)


def optimize_mp4_faststart(input_path: Path, output_path: Path):
    if shutil.which("ffmpeg") is None:
        return input_path

    command = [
        "ffmpeg",
        "-y",
        "-i",
        str(input_path),
        "-map",
        "0",
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        str(output_path),
    ]

    try:
        subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        if output_path.exists() and output_path.stat().st_size > 0:
            return output_path
    except Exception as error:
        print(f"Faststart optimization skipped: {error}")

    return input_path


def compress_video_for_panel(input_path: Path, output_path: Path):
    if shutil.which("ffmpeg") is None:
        return input_path

    command = [
        "ffmpeg",
        "-y",
        "-i",
        str(input_path),
        "-map",
        "0:v:0",
        "-an",
        "-vf",
        "scale='if(gte(iw,ih),min(960,iw),min(540,iw))':-2:flags=lanczos,fps=24",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-profile:v",
        "baseline",
        "-level",
        "3.1",
        "-pix_fmt",
        "yuv420p",
        "-b:v",
        "1200k",
        "-maxrate",
        "1500k",
        "-bufsize",
        "2400k",
        "-movflags",
        "+faststart",
        str(output_path),
    ]

    try:
        subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
        if output_path.exists() and output_path.stat().st_size > 0:
            return output_path
    except Exception as error:
        print(f"Video compression skipped: {error}")

    return input_path


def get_video_duration(path: Path) -> int:
    cap = cv2.VideoCapture(str(path))
    try:
        if cap.isOpened():
            fps = cap.get(cv2.CAP_PROP_FPS)
            frame_count = cap.get(cv2.CAP_PROP_FRAME_COUNT)
            if fps > 0 and frame_count > 0:
                return int(frame_count / fps)
    finally:
        cap.release()
    return 0


async def save_media_file(
    panel_id: int,
    file: UploadFile,
    type: str,
    player_number: int,
    count_play: int,
    time_view: int,
    position: int,
):
    suffix = Path(file.filename or "").suffix.lower()
    actual_type = next((kind for kind, suffixes in MEDIA_EXTENSIONS.items() if suffix in suffixes), None)
    if not actual_type or actual_type != type:
        raise HTTPException(status_code=415, detail="Unsupported media type")
    content_type = str(file.content_type or "").lower()
    if not content_type.startswith({"image": "image/", "audio": "audio/", "video": "video/"}[type]) and content_type != "application/octet-stream":
        raise HTTPException(status_code=415, detail="Media content type does not match")
    panel_dir = (UPLOAD_DIR / str(panel_id)).resolve()
    panel_dir.mkdir(parents=True, exist_ok=True)

    unique_filename = generate_unique_filename(file.filename, panel_id)
    if is_video_file(file.filename):
        unique_filename = Path(unique_filename).with_suffix(".mp4").name
    file_path = check_file_exists(panel_dir, unique_filename)
    temp_path = panel_dir / f"temp_{file_path.name}"

    await save_upload_file(file, temp_path, MAX_BYTES[type])
    if type == "image":
        image = cv2.imread(str(temp_path))
        if image is None or image.shape[0] * image.shape[1] > 30_000_000:
            temp_path.unlink(missing_ok=True)
            raise HTTPException(status_code=415, detail="Invalid or oversized image")

    optimized = False
    if is_video_file(file.filename):
        optimized_path = panel_dir / f"compressed_{file_path.name}"
        final_source = compress_video_for_panel(temp_path, optimized_path)
        if final_source != temp_path:
            final_source.rename(file_path)
            temp_path.unlink(missing_ok=True)
            optimized = True
        else:
            temp_path.rename(file_path)
            optimized_path.unlink(missing_ok=True)
    else:
        temp_path.rename(file_path)

    if is_video_file(file.filename):
        detected_duration = get_video_duration(file_path)
        if detected_duration:
            time_view = detected_duration

    result = new_file_repository.create_file(
        url=str(file_path),
        type=type,
        player_number=player_number,
        count_play=count_play,
        time_view=time_view,
        position=position,
        panel_id=panel_id,
    )

    return {
        "id": result,
        "original_filename": file.filename,
        "saved_filename": file_path.name,
        "path": str(file_path),
        "url": str(file_path),
        "optimized": optimized,
        "compressed": optimized,
        "duration": time_view if is_video_file(file.filename) else None,
    }


@router.post("/{panel_id}/upload-files")
async def upload_file(
    panel_id: int,
    type: str,
    player_number: int,
    count_play: int,
    time_view: int,
    position: int,
    file: UploadFile = File(...),
    credentials: JwtAuthorizationCredentials = Security(access_security),
):
    require_panel_access(panel_id, credentials.subject)
    return await save_media_file(
        panel_id=panel_id,
        file=file,
        type=type,
        player_number=player_number,
        count_play=count_play,
        time_view=time_view,
        position=position,
    )


@router.post("/{panel_id}/upload-files-bulk")
async def upload_files_bulk(
    panel_id: int,
    type: str,
    player_number: int,
    count_play: int,
    image_time_view: int = 10,
    files: List[UploadFile] = File(...),
    credentials: JwtAuthorizationCredentials = Security(access_security),
):
    require_panel_access(panel_id, credentials.subject)
    if not files:
        raise HTTPException(status_code=400, detail="Files are required")
    if len(files) > MAX_BULK_FILES:
        raise HTTPException(status_code=413, detail="Too many media files")
    if sum(Path(file.filename or "").suffix.lower() in MEDIA_EXTENSIONS["video"] for file in files) > 2:
        raise HTTPException(status_code=413, detail="Upload at most two videos at once")

    new_file_repository.shift_media_positions(panel_id, len(files))

    results = []
    for index, file in enumerate(files):
        extension = Path(file.filename).suffix.lower().lstrip(".")
        file_type = type
        if extension in {"mp4", "avi", "mov", "wmv", "flv", "mkv", "webm"}:
            file_type = "video"
        elif extension in {"mp3", "wav", "ogg", "m4a", "flac", "aac"}:
            file_type = "audio"
        elif extension in {"jpg", "jpeg", "png", "gif", "bmp", "webp"}:
            file_type = "image"

        media_player_number = 0 if file_type == "audio" else player_number
        time_view = image_time_view if file_type == "image" else 0

        results.append(
            await save_media_file(
                panel_id=panel_id,
                file=file,
                type=file_type,
                player_number=media_player_number,
                count_play=count_play,
                time_view=time_view,
                position=index + 1,
            )
        )

    return {"uploaded": len(results), "files": results}




@router.post("/{panel_id}/upload-background")
async def upload_background_video(
    panel_id: str,
    request: Request,
    file: UploadFile = File(...),
    credentials: JwtAuthorizationCredentials = Security(access_security),
):
    resolved_panel_id = resolve_panel_id(panel_id)
    require_panel_access(resolved_panel_id, credentials.subject)
    if not is_video_file(file.filename):
        raise HTTPException(status_code=400, detail="Only video files are allowed")

    panel_dir = UPLOAD_DIR / str(resolved_panel_id) / "backgrounds"
    panel_dir.mkdir(parents=True, exist_ok=True)

    unique_filename = generate_unique_filename(file.filename, resolved_panel_id)
    unique_filename = Path(unique_filename).with_suffix(".mp4").name
    file_path = check_file_exists(panel_dir, unique_filename)
    temp_path = panel_dir / f"temp_{file_path.name}"

    await save_upload_file(file, temp_path, MAX_BYTES["video"])

    optimized = False
    optimized_path = panel_dir / f"compressed_{file_path.name}"
    final_source = compress_video_for_panel(temp_path, optimized_path)
    if final_source != temp_path:
        final_source.rename(file_path)
        temp_path.unlink(missing_ok=True)
        optimized = True
    else:
        temp_path.rename(file_path)
        optimized_path.unlink(missing_ok=True)

    relative_url = str(file_path).replace(os.sep, "/")
    base_url = str(request.base_url).rstrip("/")

    return {
        "original_filename": file.filename,
        "saved_filename": file_path.name,
        "path": relative_url,
        "url": f"{base_url}/{relative_url}",
        "optimized": optimized,
        "type": "video",
        "panel_id": resolved_panel_id,
    }

@router.get("/{panel_id}")
async def get_panel_files(panel_id: str):
    resolved_panel_id = resolve_panel_id(panel_id)
    data = new_file_repository.get_panel_files(resolved_panel_id)
    return [
        FileModel(
            id=file["id"],
            url=file["url"],
            type=file["type"],
            count_play=file["count_play"],
            panel_id=file["panel_id"],
            player_number=file["player_number"],
            position=file["position"],
            time_view=file["time_view"],
        )
        for file in data
    ]


@router.put("/{file_id}")
async def update_file(file: FileModel, file_id: int, credentials: JwtAuthorizationCredentials = Security(access_security)):
    existing = new_file_repository.get_panel_files_by_id(file_id)
    if not existing:
        raise HTTPException(status_code=404, detail="File not found")
    require_panel_access(existing["panel_id"], credentials.subject)
    if int(file.panel_id) != int(existing["panel_id"]) or file.url != existing["url"]:
        raise HTTPException(status_code=400, detail="Media identity cannot be changed")
    new_file_repository.update_file(
        file_id,
        existing["url"],
        file.type,
        file.player_number,
        file.count_play,
        file.time_view,
        file.position,
        existing["panel_id"],
    )

    return True


@router.delete("/{file_id}")
async def delete_file(file_id: int, credentials: JwtAuthorizationCredentials = Security(access_security)):
    data = new_file_repository.get_panel_files_by_id(file_id)
    if data is None:
        raise HTTPException(status_code=404, detail="File not found")
    require_panel_access(data["panel_id"], credentials.subject)
    target = safe_media_path(data["url"], data["panel_id"])

    new_file_repository.delete_file(file_id)
    target.unlink(missing_ok=True)
    return True
