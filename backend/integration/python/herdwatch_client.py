"""Minimal client for publishing trusted AI monitoring events to HerdWatch."""
from __future__ import annotations

import base64
import mimetypes
import os
from pathlib import Path
import requests

ENDPOINT = os.environ["HERDWATCH_INGEST_URL"]
SECRET = os.environ["HERDWATCH_INGEST_SECRET"]


def publish(payload: dict) -> dict:
    response = requests.post(
        ENDPOINT,
        json=payload,
        headers={"Authorization": f"Bearer {SECRET}"},
        timeout=15,
    )
    response.raise_for_status()
    return response.json()


def heartbeat(farm_id: str, camera_id: str, detected: int, separated: int,
              online: bool = True, reconnecting: bool = False,
              detections: list[dict] | None = None) -> dict:
    payload = {
        "action": "heartbeat", "farmId": farm_id, "cameraId": camera_id,
        "cameraStatus": "offline" if not online else ("reconnecting" if reconnecting else "online"),
        "detectedCowCount": detected, "separatedCowCount": separated,
    }
    if detections is not None:
        payload["detections"] = detections
    return publish(payload)


def report_separation(farm_id: str, camera_id: str, incident_id: str,
                      tracking_id: str, screenshot: str | None = None,
                      duration_minutes: int = 0, separated_count: int = 1) -> dict:
    payload = {
        "action": "incident", "farmId": farm_id, "cameraId": camera_id,
        "incidentId": incident_id, "trackingId": tracking_id,
        "durationMinutes": duration_minutes,
        "separatedCowCount": separated_count,
        "description": "Кравата се оддалечи од главното стадо.",
    }
    if screenshot:
        mime, _ = mimetypes.guess_type(screenshot)
        if mime not in {"image/jpeg", "image/png"}:
            raise ValueError("Screenshot must be JPEG or PNG.")
        payload["screenshotBase64"] = base64.b64encode(Path(screenshot).read_bytes()).decode("ascii")
        payload["screenshotMimeType"] = mime
    return publish(payload)


def resolve_incident(farm_id: str, camera_id: str, incident_id: str) -> dict:
    return publish({"action": "resolve", "farmId": farm_id,
                    "cameraId": camera_id, "incidentId": incident_id})


if __name__ == "__main__":
    print("Set HERDWATCH_INGEST_URL and HERDWATCH_INGEST_SECRET, then call heartbeat() from your AI service loop.")
