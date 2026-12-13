"""Extract video frames, detect cattle with YOLO, run herd_alert_3d.py, and open results.
Windows example:
  python video_herd_pipeline.py "G:\\My Drive\\drone.mp4"
Requires the existing Ultralytics environment and herd_alert_3d.py beside this file.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime
from uuid import uuid4

import cv2

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from backend.herd_alert import Detection  # noqa: E402


def load_model(model_path: Path, cow_class: int | None):
    """Load and validate the same detector for batch runs and live monitoring."""
    from ultralytics import YOLO

    model = YOLO(str(model_path))
    if model.task != 'detect':
        raise RuntimeError(f'Expected an object detection model, got {model.task!r}.')
    names = model.names
    print(f'Model classes: {names}', flush=True)
    if cow_class is not None and cow_class not in names:
        raise RuntimeError(f'Class {cow_class} does not exist in the model.')
    if cow_class is None and len(names) != 1:
        raise RuntimeError('This model has multiple classes. Specify the cow class with --cow-class (19 for COCO).')
    return model


def detect_frame(model, frame, imgsz: int, conf: float, cow_class: int | None) -> list[Detection]:
    """Run one CPU inference and return boxes in herd_alert's pixel format."""
    result = model.predict(source=frame, device='cpu', imgsz=imgsz, conf=conf, verbose=False)[0]
    if result.boxes is None:
        return []
    detections = []
    for box, class_id, confidence in zip(
        result.boxes.xywh.cpu().tolist(),
        result.boxes.cls.cpu().tolist(),
        result.boxes.conf.cpu().tolist(),
    ):
        class_id = int(class_id)
        if cow_class is not None and class_id != cow_class:
            continue
        x, y, width, height = map(float, box)
        detections.append(Detection(class_id, x, y, width, height, float(confidence)))
    return detections


def track_frame(model, frame, imgsz: int, conf: float,
                cow_class: int | None) -> tuple[list[Detection], list[int | None]]:
    """Infer cattle and assign stable IDs with Ultralytics ByteTrack."""
    options = dict(source=frame, device='cpu', imgsz=imgsz, conf=conf,
                   verbose=False, persist=True, tracker='bytetrack.yaml')
    if cow_class is not None:
        options['classes'] = [cow_class]
    result = model.track(**options)[0]
    boxes = result.boxes
    if boxes is None or len(boxes) == 0:
        return [], []
    ids = boxes.id.int().cpu().tolist() if boxes.id is not None else [None] * len(boxes)
    detections = []
    track_ids: list[int | None] = []
    for box, class_id, confidence, track_id in zip(
        boxes.xywh.cpu().tolist(), boxes.cls.cpu().tolist(),
        boxes.conf.cpu().tolist(), ids,
    ):
        detections.append(Detection(int(class_id), *map(float, box), float(confidence)))
        track_ids.append(int(track_id) if track_id is not None else None)
    return detections, track_ids


def reset_tracker(model) -> None:
    """Clear ByteTrack identities when a looping source video restarts."""
    predictor = getattr(model, 'predictor', None)
    for tracker in getattr(predictor, 'trackers', ()):
        reset = getattr(tracker, 'reset', None)
        if reset:
            reset()


def extract_frames(video: Path, folder: Path, requested_fps: float) -> dict:
    """Sample near equally spaced times using the video's reported nominal FPS."""
    cap = cv2.VideoCapture(str(video))
    try:
        if not cap.isOpened():
            raise RuntimeError(f'Cannot open video: {video}. Check the path, offline access and video codec.')
        source_fps = float(cap.get(cv2.CAP_PROP_FPS))
        if not math.isfinite(source_fps) or source_fps <= 0:
            raise RuntimeError('The video does not report a valid frame rate. Convert it to a constant-FPS MP4 first.')
        sample_fps = min(requested_fps, source_fps)
        if sample_fps < requested_fps:
            print(f'WARNING: source is {source_fps:g} FPS; extracting all available frames without duplication.', flush=True)
        folder.mkdir(parents=True, exist_ok=False)
        index = 0
        samples = []
        next_index = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if index == next_index:
                count = len(samples)
                name = f'frame_{count:08d}.jpg'
                encoded_ok, encoded = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
                if not encoded_ok:
                    raise RuntimeError(f'Cannot encode source frame {index}')
                encoded.tofile(str(folder / name))
                samples.append({'image': name, 'source_frame_index': index,
                                'time_seconds': round(index / source_fps, 6)})
                next_index = max(index + 1, math.floor(len(samples) * source_fps / sample_fps + 0.5))
                if len(samples) % 100 == 0:
                    print(f'Extracted {len(samples)} images...', flush=True)
            index += 1
        if not samples:
            raise RuntimeError('No readable frames were extracted from the video.')
        return {'video': str(video), 'source_fps': source_fps, 'requested_fps': requested_fps,
                'sampling_fps': sample_fps, 'decoded_source_frames': index,
                'extracted_frames': len(samples), 'timestamp_basis': 'nominal source FPS; approximate for variable-frame-rate videos',
                'frames': samples}
    finally:
        cap.release()


def predict(model_path: Path, frames: Path, run: Path, imgsz: int, conf: float,
            cow_class: int | None) -> Path:
    model = load_model(model_path, cow_class)
    options = dict(source=str(frames), device='cpu', imgsz=imgsz, conf=conf,
                   save=True, save_txt=True, save_conf=True,
                   project=str(run.parent), name=run.name, exist_ok=False, stream=True)
    if cow_class is not None:
        options['classes'] = [cow_class]
    processed = 0
    for _ in model.predict(**options):
        processed += 1
    actual_run = Path(model.predictor.save_dir).resolve()
    if actual_run != run.resolve():
        raise RuntimeError(f'Unexpected YOLO output folder: {actual_run}; expected {run}')
    expected = {p.name for p in frames.glob('*.jpg')}
    actual = {p.name for p in actual_run.glob('*.jpg')}
    if processed != len(expected) or expected != actual:
        raise RuntimeError(f'YOLO output is incomplete: {processed} predictions, {len(actual)} saved images, {len(expected)} input frames.')
    # Ultralytics can omit labels when no objects are found in the entire run.
    # herd_alert_3d.py requires this directory even for a zero-detection batch.
    (actual_run / 'labels').mkdir(exist_ok=True)
    return actual_run


def open_folder(folder: Path) -> None:
    if os.name == 'nt':
        os.startfile(str(folder))
    elif sys.platform == 'darwin':
        subprocess.Popen(['open', str(folder)])
    else:
        subprocess.Popen(['xdg-open', str(folder)])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path, help='Full path to the input video, in quotes if it contains spaces')
    parser.add_argument('--fps', type=float, default=1.0, help='Frames to extract per second (default 1 = one frame every second)')
    default_model = ROOT / 'models' / 'best.pt'
    parser.add_argument('--model', type=Path, default=default_model)
    parser.add_argument('--herd-script', type=Path, default=ROOT / 'herd_alert_3d.py')
    parser.add_argument('--results', type=Path, default=ROOT / 'results')
    parser.add_argument('--imgsz', type=int, default=1280)
    parser.add_argument('--conf', type=float, default=0.25)
    parser.add_argument('--cow-class', type=int, help='Class ID for multi-class models (COCO cow = 19)')
    parser.add_argument('--no-beep', action='store_true')
    parser.add_argument('--no-open', action='store_true', help='Do not open the final directory automatically')
    args = parser.parse_args()
    if not math.isfinite(args.fps) or args.fps <= 0 or not 0 <= args.conf <= 1 or args.imgsz <= 0:
        parser.error('FPS and image size must be positive; confidence must be between 0 and 1.')
    if args.cow_class is not None and args.cow_class < 0:
        parser.error('Class ID must be nonnegative.')
    video, model, herd = (p.expanduser().resolve() for p in (args.video, args.model, args.herd_script))
    for label, path in [('Video', video), ('Model', model), ('Herd script', herd)]:
        if not path.is_file():
            parser.error(f'{label} not found: {path}')
    run = args.results.expanduser().resolve() / ('video_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + uuid4().hex[:6])
    try:
        # Check installation before potentially lengthy video extraction.
        import ultralytics  # noqa: F401
        run.mkdir(parents=True, exist_ok=False)
        frames, yolo_dir, herd_dir = (run / name for name in ('frames', 'drive_yolo', 'drive_herd_analysis'))
        print(f'Run directory: {run}', flush=True)
        print('\n[1/3] Extracting video frames...', flush=True)
        manifest = extract_frames(video, frames, args.fps)
        (run / 'frames.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
        print(f"Extracted {manifest['extracted_frames']} images at nominal {manifest['sampling_fps']:g} FPS.", flush=True)
        print('\n[2/3] Running YOLO on CPU...', flush=True)
        actual_run = predict(model, frames, yolo_dir, args.imgsz, args.conf, args.cow_class)
        print('\n[3/3] Running herd_alert_3d.py...', flush=True)
        command = [sys.executable, str(herd), '--run-dir', str(actual_run),
                   '--original-dir', str(frames), '--out-dir', str(herd_dir)]
        if args.cow_class is not None:
            command += ['--cow-class', str(args.cow_class)]
        if not args.no_beep:
            command.append('--beep')
        subprocess.run(command, cwd=str(ROOT), check=True)
        for name in ('report.json', 'alerts.json'):
            if not (herd_dir / name).is_file():
                raise RuntimeError(f'Herd script did not produce {name}')
        print(f'\nDONE. Final results: {herd_dir}', flush=True)
        if not args.no_open:
            try:
                open_folder(herd_dir)
            except OSError as exc:
                print(f'Could not open folder automatically: {exc}. Open the path printed above.')
        return 0
    except KeyboardInterrupt:
        print(f'\nStopped by user. Partial results, if any: {run}', file=sys.stderr)
        return 130
    except Exception as exc:
        print(f'\nERROR: {exc}\nPartial results, if any: {run}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
