"""Run herd_alert_3d against a configured video and expose live monitoring APIs."""
from __future__ import annotations

import logging
import mimetypes
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import cv2
import gdown
import numpy as np
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND))
load_dotenv(BACKEND / ".env")

from herd_alert import Detection, HerdHistory, analyze_herd, annotate
from video_herd_pipeline import load_model, reset_tracker, track_frame

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("herdwatch.monitor")

def configured_path(name: str, default: Path) -> Path:
    value = Path(os.getenv(name, str(default))).expanduser()
    if not value.is_absolute():
        value = BACKEND / value
    return value.resolve()


VIDEO_PATH = configured_path("VIDEO_PATH", BACKEND / "data" / "drive-test-video.mp4")
MODEL_PATH = configured_path("MODEL_PATH", BACKEND / "models" / "best.pt")
FRAME_INTERVAL_SECONDS = float(os.getenv("FRAME_INTERVAL_SECONDS", "0.5"))
PLAYBACK_SPEED = float(os.getenv("PLAYBACK_SPEED", "1"))
MIN_CONFIDENCE = float(os.getenv("MIN_CONFIDENCE", "0.30"))
MODEL_IMAGE_SIZE = int(os.getenv("MODEL_IMAGE_SIZE", "1280"))
MIN_HERD = int(os.getenv("MIN_HERD", "2"))
HERD_MERGE_FACTOR = float(os.getenv("HERD_MERGE_FACTOR", "1.35"))
HERD_DOMINANCE_RATIO = float(os.getenv("HERD_DOMINANCE_RATIO", "1.25"))
HERD_MAX_LINK_BOX_DIAGS = float(os.getenv("HERD_MAX_LINK_BOX_DIAGS", "2.7"))
HERD_SHAPE = os.getenv("HERD_SHAPE", "ellipse").strip().lower()
HERD_ANCHOR = os.getenv("HERD_ANCHOR", "center").strip().lower()
HERD_SWITCH_SECONDS = float(os.getenv("HERD_SWITCH_SECONDS", "1.0"))
HERD_ALERT_DELAY_SECONDS = float(os.getenv("HERD_ALERT_DELAY_SECONDS", "0.5"))
ALERT_CONSECUTIVE_FRAMES = int(os.getenv("ALERT_CONSECUTIVE_FRAMES", "3"))
CLEAR_CONSECUTIVE_FRAMES = int(os.getenv("CLEAR_CONSECUTIVE_FRAMES", "3"))
DRIVE_FILE_ID = os.getenv("GOOGLE_DRIVE_FILE_ID", "").strip()
DRIVE_FOLDER_PATH = configured_path("DRIVE_FOLDER_PATH", BACKEND / "data" / "drive-folder")
VIDEO_ACCESS_TOKEN = os.getenv("VIDEO_ACCESS_TOKEN", "").strip()
COW_CLASS_VALUE = os.getenv("COW_CLASS_ID", "").strip()
COW_CLASS_ID = int(COW_CLASS_VALUE) if COW_CLASS_VALUE else None
CORS_ORIGINS = [origin.strip() for origin in os.getenv("CORS_ORIGINS", "*").split(",") if origin.strip()]
HEALTH_VIDEO_PATH = configured_path(
    "HEALTH_VIDEO_PATH",
    BACKEND / "cattle_health" / "assets" / "lame_cow.mp4",
)
HEALTH_SCRIPT = BACKEND / "cattle_health" / "cattle_health_pipeline.py"
HEALTH_PYTHON = os.getenv("HEALTH_PYTHON", sys.executable).strip() or sys.executable
# App Service mounts the deployed package read-only. /home/data is already a
# writable, persistent location on Linux App Service and needs no extra resource.
HEALTH_DATA_DIR = (
    Path("/home/data/health")
    if os.getenv("WEBSITE_SITE_NAME")
    else BACKEND / "data" / "health"
)
HEALTH_RESULTS_DIR = HEALTH_DATA_DIR / "runs"
HEALTH_MODELS_DIR = HEALTH_DATA_DIR / "models"

app = FastAPI(title="Pasishte Herd Monitor", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS or ["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["Accept-Ranges", "Content-Length", "Content-Range"],
)
frame_lock = threading.Lock()
latest_jpeg: bytes | None = None
latest_status: dict[str, Any] = {
    "detectedCowCount": 0,
    "separatedCowCount": 0,
    "monitoringStatus": "WAITING",
    "lastUpdated": 0,
    "detections": [],
}
local_incidents: dict[str, dict[str, Any]] = {}
worker_thread: threading.Thread | None = None
stop_event = threading.Event()
active_video_path: Path | None = None
monitor_ready = False
monitor_error: str | None = None
health_lock = threading.Lock()
health_job: dict[str, Any] = {"status": "idle", "updatedAt": 0, "report": None, "error": ""}
health_output_dir: Path | None = None


def _drive_file_id(value: str) -> str:
    """Accept either a Drive file ID or a normal share URL."""
    if "/" in value or "?" in value:
        import re

        match = re.search(r"/file/d/([^/?]+)|[?&]id=([^&]+)", value)
        if not match:
            raise ValueError("GOOGLE_DRIVE_FILE_ID must be a Drive file ID or a share URL")
        return match.group(1) or match.group(2)
    return value


def _download_video() -> Path:
    global active_video_path
    if VIDEO_PATH.exists() and VIDEO_PATH.stat().st_size > 0:
        active_video_path = VIDEO_PATH
        return active_video_path
    if not DRIVE_FILE_ID:
        raise RuntimeError("Provide VIDEO_PATH or set GOOGLE_DRIVE_FILE_ID in backend/.env")
    if "/folders/" in DRIVE_FILE_ID:
        DRIVE_FOLDER_PATH.mkdir(parents=True, exist_ok=True)
        if not any(path.suffix.lower() in {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"} for path in DRIVE_FOLDER_PATH.rglob("*")):
            downloaded = gdown.download_folder(
                url=DRIVE_FILE_ID,
                output=str(DRIVE_FOLDER_PATH),
                quiet=False,
                use_cookies=False,
                remaining_ok=True,
            )
            if not downloaded:
                raise RuntimeError("Google Drive folder download failed; check folder sharing permissions")
        videos = sorted(
            path for path in DRIVE_FOLDER_PATH.rglob("*")
            if path.is_file() and path.suffix.lower() in {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"}
        )
        if len(videos) != 1:
            raise RuntimeError(f"Expected exactly one video in the Google Drive folder, found {len(videos)}")
        active_video_path = videos[0]
        return active_video_path
    if not VIDEO_PATH.exists() or VIDEO_PATH.stat().st_size == 0:
        VIDEO_PATH.parent.mkdir(parents=True, exist_ok=True)
        output = gdown.download(id=_drive_file_id(DRIVE_FILE_ID), output=str(VIDEO_PATH), quiet=False, fuzzy=True)
        if not output or not VIDEO_PATH.exists() or VIDEO_PATH.stat().st_size == 0:
            raise RuntimeError("Google Drive video download failed; check the file link and sharing permissions")
    active_video_path = VIDEO_PATH
    return active_video_path


def _publish_status(detections: list[dict[str, Any]], count: int, apart: int, status: str) -> None:
    global latest_status
    next_status = {
        "detectedCowCount": count,
        "separatedCowCount": apart,
        "monitoringStatus": status,
        "lastUpdated": int(time.time() * 1000),
        "detections": detections,
    }
    with frame_lock:
        latest_status = next_status
    log.debug("Published monitoring status %s (detected=%d, separated=%d)", status, count, apart)


def _run_health_analysis(output_dir: Path) -> None:
    global health_output_dir
    env = os.environ.copy()
    backend_venv_packages = BACKEND / ".venv" / "Lib" / "site-packages"
    if backend_venv_packages.is_dir():
        inherited_pythonpath = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = str(backend_venv_packages) + (os.pathsep + inherited_pythonpath if inherited_pythonpath else "")
    command = [
        HEALTH_PYTHON, str(HEALTH_SCRIPT), "--video", str(HEALTH_VIDEO_PATH),
        "--coco", "--view", "side", "--fps", "8", "--save-frames", "--out-dir", str(output_dir),
        "--models-dir", str(HEALTH_MODELS_DIR), "--no-open",
    ]
    try:
        HEALTH_DATA_DIR.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(command, cwd=HEALTH_DATA_DIR, env=env, capture_output=True, text=True, timeout=900, check=False)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "Health analysis failed").strip()[-1800:]
            raise RuntimeError(detail)
        report_path = output_dir / "health_report.json"
        if not report_path.is_file():
            raise RuntimeError("Health analysis finished without a report")
        import json

        report = json.loads(report_path.read_text(encoding="utf-8"))
        report.pop("source", None)
        with health_lock:
            health_output_dir = output_dir
            health_job.update(status="completed", updatedAt=int(time.time() * 1000), report=report, error="")
    except Exception as exc:
        log.exception("Cattle health analysis failed")
        with health_lock:
            health_job.update(status="error", updatedAt=int(time.time() * 1000), report=None, error=str(exc))


def _stream_video_file(request: Request, path: Path) -> StreamingResponse:
    if not path.is_file():
        raise HTTPException(status_code=503, detail="Video is not ready")
    size = path.stat().st_size
    content_type = mimetypes.guess_type(path.name)[0] or "video/mp4"
    range_header = request.headers.get("range")
    start, end, status_code = 0, size - 1, 200
    headers = {"Accept-Ranges": "bytes", "Content-Length": str(size), "Cache-Control": "no-store"}
    if range_header:
        try:
            unit, value = range_header.split("=", 1)
            if unit != "bytes":
                raise ValueError
            start_text, end_text = value.split("-", 1)
            start = int(start_text) if start_text else max(0, size - int(end_text))
            end = min(size - 1, int(end_text)) if end_text else size - 1
            if start > end or start >= size:
                raise ValueError
        except ValueError:
            raise HTTPException(status_code=416, detail="Invalid byte range", headers={"Content-Range": f"bytes */{size}"})
        status_code = 206
        headers["Content-Length"] = str(end - start + 1)
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"

    def chunks():
        with path.open("rb") as file:
            file.seek(start)
            remaining = end - start + 1
            while remaining:
                chunk = file.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    return StreamingResponse(chunks(), status_code=status_code, media_type=content_type, headers=headers)


def _save_incident(outside_cows: list[dict[str, Any]], detected_count: int) -> str:
    incident_id = uuid.uuid4().hex[:16]
    cow = outside_cows[0]
    identity = cow.get("track_id")
    tracking_id = f"cow-{identity if identity is not None else cow['id']}"
    count = len(outside_cows)
    description = "Една крава се оддалечи од главното стадо." if count == 1 else f"{count} крави се оддалечија од главното стадо."
    title = "Крава се одвои од стадото" if count == 1 else f"{count} крави се одвоија од стадото"
    local_incidents[incident_id] = {
        "id": incident_id,
        "title": title,
        "trackingId": tracking_id,
        "status": "CONFIRMED",
        "detectedAt": int(time.time() * 1000),
        "acknowledgedAt": None,
        "resolvedAt": None,
        "durationMinutes": 0,
        "separatedCowCount": count,
        "detectedCowCount": detected_count,
        "description": description,
    }
    log.warning("Confirmed incident %s: %s", incident_id, title)
    return incident_id


def _resolve_incident(incident_id: str, duration_minutes: int) -> None:
    updates = {
        "status": "RESOLVED",
        "resolvedAt": int(time.time() * 1000),
        "durationMinutes": max(0, duration_minutes),
    }
    if incident_id in local_incidents:
        local_incidents[incident_id].update(updates)


def _infer(model: Any, frame: np.ndarray) -> tuple[list[Detection], list[int | None]]:
    return track_frame(model, frame, MODEL_IMAGE_SIZE, MIN_CONFIDENCE, COW_CLASS_ID)


def _publish_frame(frame: np.ndarray, detections: list[Detection], analysis: dict[str, Any]) -> list[dict[str, Any]]:
    global latest_jpeg
    annotated = annotate(frame.copy(), detections, analysis)
    ok, encoded = cv2.imencode(".jpg", annotated, [cv2.IMWRITE_JPEG_QUALITY, 88])
    if ok:
        with frame_lock:
            latest_jpeg = encoded.tobytes()
    height, width = frame.shape[:2]
    boxes = []
    for cow in analysis["cows"]:
        x, y, box_width, box_height = cow["box_xywh_px"]
        boxes.append({
            "trackingId": f"cow-{cow['track_id'] if cow.get('track_id') is not None else cow['id']}",
            "x": max(0.0, min(1.0, (x - box_width / 2) / width)),
            "y": max(0.0, min(1.0, (y - box_height / 2) / height)),
            "width": max(0.0, min(1.0, box_width / width)),
            "height": max(0.0, min(1.0, box_height / height)),
            "separated": cow["outside"] is True,
        })
    return boxes


def _run_monitor() -> None:
    global latest_jpeg, monitor_ready, monitor_error
    try:
        monitor_error = None
        video_path = _download_video()
        model = load_model(MODEL_PATH, COW_CLASS_ID)
        capture = cv2.VideoCapture(str(video_path))
        if not capture.isOpened():
            raise RuntimeError(f"Cannot open video file: {video_path}")
        fps = capture.get(cv2.CAP_PROP_FPS) or 25.0
        frame_step = max(1, round(fps * FRAME_INTERVAL_SECONDS))
        log.info("Monitoring Drive video %s: sampling every %.1f s (%s fps)", video_path.name, FRAME_INTERVAL_SECONDS, fps)
        consecutive_alerts = 0
        consecutive_clear = 0
        active_incident: str | None = None
        incident_started_at: float | None = None
        sampled = 0
        history = HerdHistory(switch_seconds=HERD_SWITCH_SECONDS,
                              alert_delay=HERD_ALERT_DELAY_SECONDS)
        while not stop_event.is_set():
            ok, frame = capture.read()
            if not ok:
                if os.getenv("VIDEO_LOOP", "true").lower() != "true":
                    break
                capture.set(cv2.CAP_PROP_POS_FRAMES, 0)
                sampled = 0
                consecutive_alerts = 0
                consecutive_clear = 0
                reset_tracker(model)
                history = HerdHistory(switch_seconds=HERD_SWITCH_SECONDS,
                                      alert_delay=HERD_ALERT_DELAY_SECONDS)
                ok, frame = capture.read()
                if not ok:
                    raise RuntimeError("Could not restart the test video")
            if sampled % frame_step == 0:
                sample_started = time.monotonic()
                detections, track_ids = _infer(model, frame)
                result = analyze_herd(
                    detections,
                    min_herd=MIN_HERD,
                    merge_factor=HERD_MERGE_FACTOR,
                    dominance_ratio=HERD_DOMINANCE_RATIO,
                    max_link_box_diags=HERD_MAX_LINK_BOX_DIAGS,
                    shape=HERD_SHAPE,
                    anchor=HERD_ANCHOR,
                    track_ids=track_ids,
                    timestamp=time.monotonic(),
                    history=history,
                )
                boxes = _publish_frame(frame, detections, result)
                separated_count = len(result["outside_ids"]) if result["status"] == "alert" else 0
                _publish_status(boxes, len(detections), separated_count, "ONLINE")
                monitor_ready = True
                if result["status"] == "alert":
                    consecutive_alerts += 1
                    consecutive_clear = 0
                    if consecutive_alerts >= ALERT_CONSECUTIVE_FRAMES and active_incident is None:
                        outside = [cow for cow in result["cows"] if cow["outside"] is True]
                        active_incident = _save_incident(outside, len(detections))
                        incident_started_at = time.monotonic()
                        log.warning("Confirmed herd separation after %d consecutive samples; incident=%s", consecutive_alerts, active_incident)
                elif result["status"] == "ok":
                    consecutive_alerts = 0
                    if active_incident:
                        consecutive_clear += 1
                        if consecutive_clear >= CLEAR_CONSECUTIVE_FRAMES:
                            duration = int((time.monotonic() - incident_started_at) / 60) if incident_started_at else 0
                            _resolve_incident(active_incident, duration)
                            log.info("Resolved incident %s after %d consecutive clear samples", active_incident, consecutive_clear)
                            active_incident = None
                            incident_started_at = None
                            consecutive_clear = 0
                else:
                    # Unknown/provisional frames neither create nor resolve incidents.
                    consecutive_alerts = 0
                    consecutive_clear = 0
                if PLAYBACK_SPEED > 0:
                    cadence = FRAME_INTERVAL_SECONDS / PLAYBACK_SPEED
                    stop_event.wait(max(0.0, cadence - (time.monotonic() - sample_started)))
            sampled += 1
        capture.release()
        if active_incident:
            duration = int((time.monotonic() - incident_started_at) / 60) if incident_started_at else 0
            _resolve_incident(active_incident, duration)
    except Exception:
        monitor_ready = False
        monitor_error = "Monitoring worker failed; see backend log for details"
        log.exception("Herd monitor stopped")
        try:
            _publish_status([], 0, 0, "OFFLINE")
        except Exception:
            log.exception("Could not publish offline monitoring status")


@app.on_event("startup")
def startup() -> None:
    global worker_thread
    if (FRAME_INTERVAL_SECONDS <= 0 or PLAYBACK_SPEED < 0 or ALERT_CONSECUTIVE_FRAMES < 1
            or CLEAR_CONSECUTIVE_FRAMES < 1 or MIN_HERD < 2
            or HERD_SHAPE not in {"ellipse", "circle"} or HERD_ANCHOR not in {"center", "bottom"}
            or HERD_ALERT_DELAY_SECONDS < 0 or HERD_SWITCH_SECONDS < 0):
        raise RuntimeError("Sampling interval and alert frame count must be positive; playback speed cannot be negative")
    worker_thread = threading.Thread(target=_run_monitor, name="herd-alert-worker", daemon=True)
    worker_thread.start()


@app.on_event("shutdown")
def shutdown() -> None:
    stop_event.set()
    if worker_thread and worker_thread.is_alive():
        worker_thread.join(timeout=10)


@app.get("/health")
def health() -> dict[str, Any]:
    running = bool(worker_thread and worker_thread.is_alive())
    return {
        "status": "running" if running else "stopped",
        "monitorReady": monitor_ready,
        "error": monitor_error or "",
    }


@app.get("/api/v1/status")
def preview_status() -> dict[str, Any]:
    with frame_lock:
        status = dict(latest_status)
    return {
        "serviceStatus": "running" if worker_thread and worker_thread.is_alive() else "stopped",
        "monitorReady": monitor_ready,
        "error": monitor_error or "",
        **status,
        "incidents": sorted(local_incidents.values(), key=lambda item: item["detectedAt"], reverse=True),
    }


@app.post("/api/v1/incidents/{incident_id}/acknowledge")
def acknowledge_incident(incident_id: str) -> dict[str, bool]:
    incident = local_incidents.get(incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")
    if incident["status"] != "RESOLVED":
        incident["status"] = "ACKNOWLEDGED"
        incident["acknowledgedAt"] = int(time.time() * 1000)
    return {"ok": True}


@app.get("/api/v1/health-check")
def cattle_health_status() -> dict[str, Any]:
    with health_lock:
        return {
            **health_job,
            "videoAvailable": bool(HEALTH_VIDEO_PATH and HEALTH_VIDEO_PATH.is_file()),
            "analyzerReady": HEALTH_SCRIPT.is_file(),
        }


@app.post("/api/v1/health-check/run", status_code=202)
def start_cattle_health_check() -> dict[str, str]:
    global health_output_dir
    if not HEALTH_VIDEO_PATH or not HEALTH_VIDEO_PATH.is_file():
        raise HTTPException(status_code=503, detail="Set HEALTH_VIDEO_PATH to a local cow video")
    if not HEALTH_SCRIPT.is_file():
        raise HTTPException(status_code=503, detail="Cattle health analyzer is not installed")
    with health_lock:
        if health_job["status"] == "running":
            raise HTTPException(status_code=409, detail="Health analysis is already running")
        output_dir = HEALTH_RESULTS_DIR / f"health_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        health_output_dir = None
        health_job.update(status="running", updatedAt=int(time.time() * 1000), report=None, error="")
        threading.Thread(target=_run_health_analysis, args=(output_dir,), name="cattle-health-analysis", daemon=True).start()
    return {"status": "running"}


@app.get("/api/v1/health-check/source.mp4")
def cattle_health_source_video(request: Request) -> StreamingResponse:
    if not HEALTH_VIDEO_PATH:
        raise HTTPException(status_code=503, detail="Set HEALTH_VIDEO_PATH to a local cow video")
    return _stream_video_file(request, HEALTH_VIDEO_PATH)


@app.get("/api/v1/health-check/annotated.mp4")
def cattle_health_annotated_video(request: Request) -> StreamingResponse:
    with health_lock:
        output_dir = health_output_dir
    if output_dir is None:
        raise HTTPException(status_code=503, detail="Annotated video is not ready")
    return _stream_video_file(request, output_dir / "annotated.mp4")


@app.get("/api/v1/health-check/frames")
def cattle_health_frames() -> dict[str, Any]:
    with health_lock:
        output_dir = health_output_dir
        report = health_job.get("report")
    if output_dir is None or not report:
        raise HTTPException(status_code=503, detail="Health analysis is not ready")
    frame_path = output_dir / "frames.jsonl"
    if not frame_path.is_file():
        raise HTTPException(status_code=404, detail="Analysis frames are not available")
    selected_ids = {track["track_id"] for track in report.get("tracks", [])}
    frames = []
    for frame_index, line in enumerate(frame_path.read_text(encoding="utf-8").splitlines()):
        row = json.loads(line)
        cows = [cow for cow in row.get("cows", []) if cow.get("track_id") in selected_ids]
        frames.append({
            "frameIndex": frame_index,
            "time_seconds": row["time_seconds"],
            "width": row["width"],
            "height": row["height"],
            "cows": cows,
        })
    if len(frames) > 600:
        step = (len(frames) - 1) / 599
        frames = [frames[round(index * step)] for index in range(600)]
    return {"frames": frames}


@app.get("/api/v1/health-check/frames/{frame_index}.jpg")
def cattle_health_frame(frame_index: int) -> Response:
    if frame_index < 0:
        raise HTTPException(status_code=404, detail="Frame not found")
    with health_lock:
        output_dir = health_output_dir
    if output_dir is None:
        raise HTTPException(status_code=503, detail="Health analysis is not ready")
    frame_path = output_dir / "frames" / f"{frame_index:06d}.jpg"
    if not frame_path.is_file():
        raise HTTPException(status_code=404, detail="Frame not found")
    return Response(content=frame_path.read_bytes(), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600, immutable"})


@app.get("/api/v1/current-frame.jpg")
def current_frame(token: str | None = Query(default=None)) -> Response:
    if VIDEO_ACCESS_TOKEN and token != VIDEO_ACCESS_TOKEN:
        raise HTTPException(status_code=403, detail="Invalid image access token")
    with frame_lock:
        data = latest_jpeg
    if data is None:
        raise HTTPException(status_code=503, detail="Waiting for the first analyzed frame")
    return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/api/v1/test-video.mp4")
def video(request: Request, token: str | None = Query(default=None)) -> StreamingResponse:
    if VIDEO_ACCESS_TOKEN and token != VIDEO_ACCESS_TOKEN:
        raise HTTPException(status_code=403, detail="Invalid video access token")
    path = active_video_path or (VIDEO_PATH if VIDEO_PATH.exists() else None)
    if path is None or not path.exists():
        raise HTTPException(status_code=503, detail="Test video is not ready")
    size = path.stat().st_size
    content_type = mimetypes.guess_type(path.name)[0] or "video/mp4"
    range_header = request.headers.get("range")
    start, end, status_code = 0, size - 1, 200
    headers = {"Accept-Ranges": "bytes", "Content-Length": str(size), "Cache-Control": "no-store"}
    if range_header:
        try:
            unit, value = range_header.split("=", 1)
            if unit != "bytes":
                raise ValueError
            start_text, end_text = value.split("-", 1)
            start = int(start_text) if start_text else max(0, size - int(end_text))
            end = min(size - 1, int(end_text)) if end_text else size - 1
            if start > end or start >= size:
                raise ValueError
        except ValueError:
            raise HTTPException(status_code=416, detail="Invalid byte range", headers={"Content-Range": f"bytes */{size}"})
        status_code = 206
        headers["Content-Length"] = str(end - start + 1)
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"

    def chunks():
        with path.open("rb") as file:
            file.seek(start)
            remaining = end - start + 1
            while remaining:
                chunk = file.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    return StreamingResponse(chunks(), status_code=status_code, media_type=content_type, headers=headers)


FRONTEND_DIR = BACKEND / "static"
if FRONTEND_DIR.is_dir():
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    @app.get("/", include_in_schema=False)
    def frontend_index() -> FileResponse:
        return FileResponse(FRONTEND_DIR / "index.html")

    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
