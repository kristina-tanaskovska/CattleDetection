"""Extract video frames, run YOLO, filter detections, and analyze the herd.

Windows examples (Command Prompt):
  python video_herd_pipeline_filtered.py "G:\\My Drive\\drone.mp4"
  python video_herd_pipeline_filtered.py --reuse-latest --geometry image
  python video_herd_pipeline_filtered.py --reuse-latest --reuse-filtered
  python video_herd_pipeline_filtered.py --reuse-run "results/video_..." --geometry moge2
Filters flickering detections across saved video frames before herd analysis.
Image mode uses backend/herd_alert.py. Optional depth modes use herd_alert_3d.py.
Requires NumPy, OpenCV and SciPy for filtering. New video runs require YOLO;
MoGe-2 mode requires its Python package and PyTorch.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import shutil
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from uuid import uuid4

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent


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
    # herd_alert.py requires this directory even for a zero-detection batch.
    (actual_run / 'labels').mkdir(exist_ok=True)
    return actual_run


def open_folder(folder: Path) -> None:
    if os.name == 'nt':
        os.startfile(str(folder))
    elif sys.platform == 'darwin':
        subprocess.Popen(['open', str(folder)])
    else:
        subprocess.Popen(['xdg-open', str(folder)])


def validate_saved_run(run: Path) -> tuple[Path, Path]:
    """Check that extracted frames and YOLO outputs from a previous run agree."""
    frames, yolo = run / 'frames', run / 'drive_yolo'
    if not frames.is_dir() or not yolo.is_dir() or not (yolo / 'labels').is_dir():
        raise RuntimeError(f'Missing frames, drive_yolo or drive_yolo/labels in {run}')
    expected = {p.name for p in frames.glob('*.jpg') if p.is_file()}
    actual = {p.name for p in yolo.glob('*.jpg') if p.is_file()}
    if not expected or actual != expected:
        raise RuntimeError(f'Incomplete YOLO run: {len(expected)} frames, {len(actual)} YOLO images in {run}')
    manifest_path = run / 'frames.json'
    if not manifest_path.is_file():
        raise RuntimeError(f'Missing extraction manifest: {manifest_path}')
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    listed = [entry['image'] for entry in manifest['frames']]
    if len(listed) != len(expected) or set(listed) != expected or manifest['extracted_frames'] != len(expected):
        raise RuntimeError(f'Extraction manifest does not match the saved frames: {run}')
    return frames, yolo


def latest_saved_run(results: Path) -> Path:
    # Folder names begin with a timestamp generated by the original pipeline.
    for run in sorted(results.glob('video_*'), reverse=True):
        if not run.is_dir():
            continue
        try:
            validate_saved_run(run)
        except (RuntimeError, OSError, ValueError, KeyError, TypeError) as exc:
            print(f'Skipping incomplete run {run.name}: {exc}', flush=True)
            continue
        return run
    raise RuntimeError(f'No completed saved YOLO run found in {results}')


def new_analysis_dir(run: Path, geometry: str) -> Path:
    name = 'drive_herd_ellipse' if geometry == 'image' else 'drive_herd_3d'
    target = run / name
    if target.exists():
        target = run / (name + '_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + uuid4().hex[:6])
    return target


@dataclass
class Observation:
    frame: int
    cls: int
    box: np.ndarray  # full-resolution center x, center y, width, height
    conf: float | None
    line: str
    track_id: int | None = None
    reason: str | None = None


@dataclass
class Track:
    id: int
    cls: int
    box: np.ndarray
    last_frame: int
    observations: list = field(default_factory=list)


def load_observations(path, frame, w, h, cow_class):
    detections = []
    if not path.is_file():
        return detections
    for n, line in enumerate(path.read_text(encoding='utf-8-sig').splitlines(), 1):
        if not line.strip():
            continue
        fields = line.split()
        if len(fields) not in (5, 6):
            raise ValueError(f'{path}:{n}: expected YOLO detection labels (5 or 6 fields)')
        vals = list(map(float, fields))
        cls, x, y, bw, bh = vals[:5]
        conf = vals[5] if len(vals) == 6 else None
        if (not all(math.isfinite(v) for v in vals) or not cls.is_integer() or cls < 0
                or not (0 <= x <= 1 and 0 <= y <= 1 and 0 < bw <= 1 and 0 < bh <= 1)
                or (conf is not None and not 0 <= conf <= 1)):
            raise ValueError(f'{path}:{n}: invalid YOLO detection')
        if cow_class is not None and int(cls) != cow_class:
            continue
        detections.append(Observation(frame, int(cls), np.array([x*w, y*h, bw*w, bh*h]), conf, line.strip()))
    return detections


def frame_gray(path, max_side=800):
    frame = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if frame is None:
        raise ValueError(f'Cannot read frame {path}')
    h, w = frame.shape
    scale = min(1., max_side / max(h, w))
    if scale < 1:
        frame = cv2.resize(frame, (max(1, round(w*scale)), max(1, round(h*scale))), interpolation=cv2.INTER_AREA)
    return frame, w, h


def background_mask(gray, observations, sx, sy):
    mask = np.full(gray.shape, 255, np.uint8)
    for obs in observations:
        x, y, w, h = obs.box
        x1 = max(0, int((x-.65*w)*sx)); x2 = min(gray.shape[1]-1, math.ceil((x+.65*w)*sx))
        y1 = max(0, int((y-.65*h)*sy)); y2 = min(gray.shape[0]-1, math.ceil((y+.65*h)*sy))
        cv2.rectangle(mask, (x1, y1), (x2, y2), 0, -1)
    return mask


def camera_transform(prev, cur, prev_obs, cur_obs, w, h):
    """Estimate a background similarity transform; fall back to identity if unreliable."""
    identity = np.eye(3)
    sx, sy = prev.shape[1]/w, prev.shape[0]/h
    prev_mask = background_mask(prev, prev_obs, sx, sy)
    cur_mask = background_mask(cur, cur_obs, sx, sy)
    p = cv2.goodFeaturesToTrack(prev, maxCorners=500, qualityLevel=.012, minDistance=7, mask=prev_mask)
    if p is None or len(p) < 15:
        return identity, False
    q, ok, _ = cv2.calcOpticalFlowPyrLK(prev, cur, p, None, winSize=(25,25), maxLevel=3)
    if q is None or ok is None:
        return identity, False
    back, ok_back, _ = cv2.calcOpticalFlowPyrLK(cur, prev, q, None, winSize=(25,25), maxLevel=3)
    if back is None or ok_back is None:
        return identity, False
    p = p.reshape(-1,2); q = q.reshape(-1,2); back = back.reshape(-1,2)
    valid = ((ok.ravel()==1) & (ok_back.ravel()==1) & np.isfinite(q).all(axis=1)
             & (np.linalg.norm(back-p, axis=1)<1.7)
             & (q[:,0]>=0) & (q[:,0]<cur.shape[1]) & (q[:,1]>=0) & (q[:,1]<cur.shape[0]))
    p, q = p[valid], q[valid]
    if len(p):
        ij = q.astype(int)
        valid = cur_mask[ij[:,1],ij[:,0]] > 0
        p, q = p[valid], q[valid]
    if len(p) < 15:
        return identity, False
    A, inliers = cv2.estimateAffinePartial2D(p, q, method=cv2.RANSAC, ransacReprojThreshold=2.5,
                                             maxIters=1000, confidence=.99)
    if A is None or inliers is None or not np.isfinite(A).all():
        return identity, False
    scale = math.hypot(A[0,0], A[1,0])
    if (inliers.sum() < 15 or inliers.mean() < .45 or not .65 <= scale <= 1.5
            or np.linalg.norm(A[:,2]) > .60*math.hypot(*cur.shape)):
        return identity, False
    T = np.eye(3); T[:2] = A
    S = np.diag([sx, sy, 1.])
    return np.linalg.inv(S) @ T @ S, True


def associate(active, candidates, transform, reliable, frame, times, fps, gap_s):
    """One-to-one matching, with a gate scaled to the size of each animal."""
    from scipy.optimize import linear_sum_assignment
    active = [t for t in active if times[frame]-times[t.last_frame] <= gap_s+1e-7]
    for tr in active:
        # A camera-compensated center and scale, not a prediction that can become a detection.
        tr.box[:2] = (transform @ np.r_[tr.box[:2], 1.])[:2]
        scale = math.sqrt(abs(np.linalg.det(transform[:2,:2])))
        tr.box[2:] *= scale
    if not active or not candidates:
        return active, set()
    cost = np.full((len(active),len(candidates)), 1e6)
    for i,tr in enumerate(active):
        missed = max(1., (times[frame]-times[tr.last_frame])*fps)
        gate = (1.20 if reliable else 1.75) * min(2.0, math.sqrt(missed))
        for j,ob in enumerate(candidates):
            if tr.cls != ob.cls:
                continue
            # Compare linear size, which is less sensitive to changes in aspect ratio.
            size_ratio = math.sqrt((ob.box[2]*ob.box[3])/(tr.box[2]*tr.box[3]))
            if not .4 <= size_ratio <= 2.5:
                continue
            diagonal = max(3., .5*(np.linalg.norm(tr.box[2:])+np.linalg.norm(ob.box[2:])))
            distance = np.linalg.norm(tr.box[:2]-ob.box[:2])/diagonal
            if distance <= gate:
                cost[i,j] = distance/gate + .45*abs(math.log(size_ratio))
    rows, cols = linear_sum_assignment(cost)
    matched = set()
    for i,j in zip(rows,cols):
        if cost[i,j] >= 1e6:
            continue
        tr,ob = active[i],candidates[j]
        ob.track_id = tr.id
        tr.box = ob.box.copy(); tr.last_frame = frame; tr.observations.append(ob)
        matched.add(int(j))
    return active, matched


def decide_observation(ob, track, times, fps, args, frame_obs, track_times=None):
    """Offline local-window confirmation, not just total track lifetime."""
    if ob.reason:
        return False, ob.reason, None, None, None, None
    half_window = max(args.filter_window/2, 2./fps)
    lo = bisect_left(times, times[ob.frame]-half_window-1e-8)
    hi = bisect_right(times, times[ob.frame]+half_window+1e-8)
    # Require four hits when possible, adapting to very short clips/edges.
    needed = max(min(4, hi-lo), math.ceil(args.filter_presence*(hi-lo)-1e-8))
    if track_times is None:
        track_times = [o.frame for o in track.observations]
    left = bisect_left(track_times, lo); right = bisect_left(track_times, hi)
    local = track.observations[left:right]
    hits = len(local)
    confs = [o.conf for o in local if o.conf is not None]
    med_conf = float(np.median(confs)) if confs else None
    presence = hits/max(1,hi-lo)
    # Relative size is a *secondary* weak-detection check, never a distance-to-herd rule.
    refs = [math.sqrt(o.box[2]*o.box[3]) for o in frame_obs if o is not ob and o.cls == ob.cls
            and o.conf is not None and o.conf >= max(.65,args.filter_confirm_confidence)]
    ratio = float(math.sqrt(ob.box[2]*ob.box[3])/np.median(refs)) if len(refs)>=4 else None
    reason = None
    if hits < needed:
        reason = 'insufficient_temporal_support'
    elif med_conf is not None and med_conf < args.filter_confirm_confidence:
        reason = 'low_track_confidence'
    elif (args.filter_min_size_ratio > 0 and ratio is not None and ratio < args.filter_min_size_ratio
          and ob.conf is not None and ob.conf < max(.65,args.filter_confirm_confidence)):
        reason = 'small_low_confidence_background_candidate'
    return reason is None, reason or 'accepted', hits, hi-lo, med_conf, ratio


def filter_video_detections(run, frames, yolo, filtered, args):
    manifest = json.loads((run/'frames.json').read_text(encoding='utf-8'))
    entries = manifest['frames']
    times = [float(e['time_seconds']) for e in entries]
    fps = float(manifest['sampling_fps'])
    if (not times or not all(math.isfinite(t) for t in times) or any(b<=a for a,b in zip(times,times[1:]))
            or not math.isfinite(fps) or fps<=0):
        raise ValueError('Invalid frame times or sampling rate in frames.json')
    gap_s = max(args.filter_gap, 2.1/fps)
    tracks = []; active = []; observations = []
    prev_gray = None; prev_obs = []; sizes = None
    compensated = 0; unknown_conf = 0
    print(f'Filtering {len(entries)} frames at {fps:g} FPS (window {max(args.filter_window,4./fps):g}s)...', flush=True)
    for i,entry in enumerate(entries):
        name = entry['image']
        gray,w,h = frame_gray(frames/name)
        if sizes is None:
            sizes = (w,h)
        if sizes != (w,h):
            raise ValueError('Frame dimensions change within the video; re-encode to constant dimensions first.')
        obs = load_observations(yolo/'labels'/(Path(name).stem+'.txt'), i,w,h,args.cow_class)
        unknown_conf += sum(o.conf is None for o in obs)
        for ob in obs:
            if ob.conf is not None and ob.conf < args.filter_min_confidence:
                ob.reason = 'low_detection_confidence'
        candidates = [o for o in obs if o.reason is None]
        T,reliable = np.eye(3),False
        if prev_gray is not None and not args.no_camera_compensation:
            try:
                T,reliable = camera_transform(prev_gray,gray,prev_obs,obs,w,h)
            except cv2.error:
                pass
            compensated += int(reliable)
        active,matched = associate(active,candidates,T,reliable,i,times,fps,gap_s)
        for j,ob in enumerate(candidates):
            if j not in matched:
                tr = Track(len(tracks)+1,ob.cls,ob.box.copy(),i,[ob])
                ob.track_id=tr.id; tracks.append(tr); active.append(tr)
        observations.append(obs)
        prev_gray,prev_obs = gray,obs
        if (i+1)%100==0:
            print(f'Tracked {i+1}/{len(entries)} frames...',flush=True)
    if unknown_conf:
        print(f'WARNING: {unknown_conf} detections lack saved confidence; only temporal/association checks apply to them.',flush=True)
    track_frames = {t.id:[o.frame for o in t.observations] for t in tracks}
    filtered.mkdir(parents=True,exist_ok=False)
    (filtered/'labels').mkdir()
    counts = Counter(); records = []
    for i,(entry,obs) in enumerate(zip(entries,observations)):
        name = entry['image']; src=frames/name; dest=filtered/name
        # Use clean frames, never the original YOLO render with false boxes burned in.
        try:
            os.link(src,dest)
        except OSError:
            shutil.copy2(src,dest)
        lines=[]; details=[]
        for ob in obs:
            track=tracks[ob.track_id-1] if ob.track_id is not None else None
            accepted,reason,hits,window_count,median_conf,size_ratio = decide_observation(
                ob,track,times,fps,args,obs,track_frames.get(ob.track_id))
            counts[reason]+=1
            if accepted:
                lines.append(ob.line)
            details.append(dict(track_id=ob.track_id, accepted=accepted, reason=reason,
                                class_id=ob.cls, confidence=ob.conf, box_xywh_px=ob.box.tolist(),
                                window_hits=hits, window_frames=window_count,
                                local_median_confidence=median_conf, relative_size_ratio=size_ratio))
        # Write empty label files deliberately; no detections is not a missing export.
        (filtered/'labels'/(Path(name).stem+'.txt')).write_text('\n'.join(lines)+ ('\n' if lines else ''),encoding='utf-8')
        records.append(dict(image=name,time_seconds=times[i],raw_count=len(obs),accepted_count=len(lines),detections=details))
    summary=dict(frames=len(entries),raw_detections=sum(counts.values()),accepted_detections=counts['accepted'],
                 rejected_detections=sum(counts.values())-counts['accepted'],rejection_counts={k:v for k,v in counts.items() if k!='accepted'},
                 tracks=len(tracks),camera_compensated_pairs=compensated,total_frame_pairs=max(0,len(entries)-1),missing_confidence=unknown_conf)
    report=dict(summary=summary,settings=dict(min_confidence=args.filter_min_confidence,confirm_confidence=args.filter_confirm_confidence,
                minimum_presence=args.filter_presence,window_seconds=max(args.filter_window,4./fps),max_track_gap_seconds=gap_s,
                min_size_ratio=args.filter_min_size_ratio,camera_compensation=not args.no_camera_compensation,
                 cow_class=args.cow_class),frames=records)
    (filtered/'filter_report.json').write_text(json.dumps(report,indent=2,allow_nan=False),encoding='utf-8')
    print(f'Filtering complete: {summary}',flush=True)
    return filtered


def reuse_filtered_run(run, frames, args):
    """Reuse an explicitly requested complete filter result for this exact run.

    Check the frame manifest and filter settings to avoid silently applying
    stale results if filtering thresholds were changed.
    """
    manifest = json.loads((run/'frames.json').read_text(encoding='utf-8'))
    entries = manifest['frames']
    fps = float(manifest['sampling_fps'])
    expected = {e['image'] for e in entries}
    desired = dict(min_confidence=args.filter_min_confidence,
                   confirm_confidence=args.filter_confirm_confidence,
                   minimum_presence=args.filter_presence,
                   window_seconds=max(args.filter_window,4./fps),
                   max_track_gap_seconds=max(args.filter_gap,2.1/fps),
                   min_size_ratio=args.filter_min_size_ratio,
                   camera_compensation=not args.no_camera_compensation)
    if args.reuse_filtered == 'auto':
        choices = sorted((p for p in run.glob('filtered_yolo_*') if p.is_dir()),
                         key=lambda p:p.stat().st_mtime, reverse=True)
    else:
        requested = Path(args.reuse_filtered).expanduser()
        if not requested.is_absolute() and (run/requested).is_dir():
            requested = run/requested
        choices = [requested.resolve()]
    problems = []
    for folder in choices:
        try:
            if folder.resolve().parent != run.resolve():
                raise ValueError('must be directly inside the selected video run')
            report = json.loads((folder/'filter_report.json').read_text(encoding='utf-8'))
            if len(report['frames'])!=len(entries) or any(
                r['image']!=e['image'] or abs(float(r['time_seconds'])-float(e['time_seconds']))>1e-6
                for r,e in zip(report['frames'],entries)):
                raise ValueError('frame manifest differs')
            if {p.name for p in folder.glob('*.jpg') if p.is_file()}!=expected:
                raise ValueError('image set differs')
            if any(not (folder/'labels'/(Path(name).stem+'.txt')).is_file() for name in expected):
                raise ValueError('missing filtered labels')
            for key,value in desired.items():
                actual=report['settings'][key]
                if isinstance(value,bool):
                    same=actual is value
                else:
                    same=math.isclose(float(actual),value,rel_tol=1e-7,abs_tol=1e-8)
                if not same:
                    raise ValueError(f'filter setting {key} differs; rerun without --reuse-filtered')
            # Old reports did not record class ID. With a class override, only
            # reuse new reports explicitly matching it.
            saved_class=report['settings'].get('cow_class')
            if saved_class!=args.cow_class:
                raise ValueError('cow class filter differs or was not recorded')
            return folder
        except (ValueError,OSError,KeyError,TypeError) as exc:
            problems.append(f'{folder.name}: {exc}')
    raise RuntimeError('No compatible saved filter result found. Run without --reuse-filtered to regenerate. '
                       + '; '.join(problems[:3]))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path, nargs='?', help='Full path to the input video (quote paths with spaces)')
    reuse = parser.add_mutually_exclusive_group()
    reuse.add_argument('--reuse-run', type=Path, help='Use existing frames and YOLO results from this video_* folder')
    reuse.add_argument('--reuse-latest', action='store_true', help='Use the newest complete video_* folder under --results')
    parser.add_argument('--fps', type=float, default=10, help='Frames to extract per second for new videos (default 10)')
    parser.add_argument('--model', type=Path, default=(ROOT/'best.pt' if (ROOT/'best.pt').is_file() else ROOT/'backend'/'models'/'best.pt'))
    parser.add_argument('--herd-script', type=Path, help='Override herd script; defaults to backend/herd_alert.py in image mode, herd_alert_3d.py for depth modes')
    parser.add_argument('--results', type=Path, default=ROOT / 'results')
    parser.add_argument('--imgsz', type=int, default=1280)
    parser.add_argument('--conf', type=float, default=0.25)
    parser.add_argument('--cow-class', type=int, help='Class ID for multi-class models (COCO cow = 19)')
    parser.add_argument('--geometry', choices=['image', 'moge2', 'depth-anything'], default='image',
                        help='Herd geometry: image-only ellipse (default), MoGe-2 or Depth Anything V2')
    parser.add_argument('--device', choices=['cpu', 'cuda'], default='cpu', help='Depth-model device; YOLO remains on CPU')
    parser.add_argument('--shape', choices=['ellipse', 'circle'], default='ellipse')
    parser.add_argument('--anchor', choices=['center', 'bottom'], default='center')
    parser.add_argument('--fov-x', type=float, help='Actual horizontal camera FOV in degrees (required for Depth Anything V2)')
    parser.add_argument('--depth-resolution', type=int, default=3, help='MoGe-2 inference resolution level (0-9)')
    parser.add_argument('--depth-max-side', type=int, default=768, help='Maximum MoGe-2 input image side in pixels')
    parser.add_argument('--margin-factor', type=float, default=0.5)
    parser.add_argument('--link-factor', type=float, default=1.8)
    parser.add_argument('--merge-factor', type=float, default=1.35, help='Image-mode group merge multiplier')
    parser.add_argument('--dominance-ratio', type=float, default=1.25, help='Image-mode largest-to-runner-up size ratio')
    parser.add_argument('--max-link-box-diags', type=float, default=2.7, help='Image-mode maximum strong link in local box diagonals')
    parser.add_argument('--min-herd', type=int, default=2, help='Minimum connected herd size in image mode')
    parser.add_argument('--alert-delay', type=float, default=.5, help='Image-mode seconds continuously outside (with track IDs)')
    parser.add_argument('--switch-seconds', type=float, default=1., help='Image-mode reference switch persistence')
    parser.add_argument('--no-herd-history', action='store_true', help='Keep the detection filter but disable reference tracking/alert delay')
    parser.add_argument('--model-id', help='Optional compatible depth checkpoint override')
    parser.add_argument('--no-filter', action='store_true', help='Disable temporal detection filtering (baseline comparison)')
    parser.add_argument('--reuse-filtered', nargs='?', const='auto', metavar='FOLDER',
                        help='Reuse compatible filtered detections in selected saved run (newest if no folder specified)')
    parser.add_argument('--filter-min-confidence', type=float, default=.30, help='Minimum confidence per detection (default .30)')
    parser.add_argument('--filter-confirm-confidence', type=float, default=.50, help='Minimum local median track confidence (default .50)')
    parser.add_argument('--filter-presence', type=float, default=.70, help='Minimum fraction of frames with detections on the same track (default .70)')
    parser.add_argument('--filter-window', type=float, default=1.0, help='Local confirmation window in seconds; at least five sampled frames in the interior (default 1.0)')
    parser.add_argument('--filter-gap', type=float, default=.45, help='Maximum association gap in seconds; automatically at least two frame intervals (default .45)')
    parser.add_argument('--filter-min-size-ratio', type=float, default=.35, help='Reject weak boxes below this fraction of typical reliable box linear size; 0 disables (default .35)')
    parser.add_argument('--no-camera-compensation', action='store_true', help='Disable background optical flow for static-camera testing')
    parser.add_argument('--no-beep', action='store_true')
    parser.add_argument('--no-open', action='store_true', help='Do not open the final directory automatically')
    args = parser.parse_args()
    reusing = args.reuse_run is not None or args.reuse_latest
    if (args.video is None) == (not reusing):
        parser.error('Provide a video path OR --reuse-run / --reuse-latest, not both.')
    if args.reuse_filtered is not None and (not reusing or args.no_filter):
        parser.error('--reuse-filtered requires --reuse-latest or --reuse-run and cannot be combined with --no-filter')
    if (not all(math.isfinite(v) for v in (args.merge_factor,args.dominance_ratio,args.max_link_box_diags,args.alert_delay,args.switch_seconds))
        or args.merge_factor<1 or args.dominance_ratio<=1 or args.max_link_box_diags<=0
        or args.min_herd<2 or args.alert_delay<0 or args.switch_seconds<0):
        parser.error('Invalid adaptive herd settings.')
    if not math.isfinite(args.fps) or args.fps <= 0 or not 0 <= args.conf <= 1 or args.imgsz <= 0:
        parser.error('FPS and image size must be positive; confidence must be between 0 and 1.')
    if args.cow_class is not None and args.cow_class < 0:
        parser.error('Class ID must be nonnegative.')
    if args.fov_x is not None and not 1 < args.fov_x < 179:
        parser.error('FOV must be between 1 and 179 degrees.')
    if args.geometry == 'depth-anything' and args.fov_x is None:
        parser.error('Depth Anything requires --fov-x with the actual horizontal camera field of view.')
    if not 0 <= args.depth_resolution <= 9 or args.depth_max_side < 64:
        parser.error('Invalid depth resolution or maximum side.')
    if not math.isfinite(args.margin_factor) or args.margin_factor < 0 or not math.isfinite(args.link_factor) or args.link_factor <= 0:
        parser.error('Margin factor must be nonnegative and link factor positive.')
    if (not all(math.isfinite(v) for v in (args.filter_min_confidence,args.filter_confirm_confidence,args.filter_presence,args.filter_window,args.filter_gap,args.filter_min_size_ratio))
            or not 0 <= args.filter_min_confidence <= args.filter_confirm_confidence <= 1
            or not 0 < args.filter_presence <= 1 or args.filter_window <= 0 or args.filter_gap <= 0
            or not 0 <= args.filter_min_size_ratio <= 1):
        parser.error('Invalid detection filtering thresholds.')
    herd = (args.herd_script or ROOT/('backend/herd_alert.py' if args.geometry=='image' else 'herd_alert_3d.py')).expanduser().resolve()
    adaptive = args.geometry=='image' and (args.herd_script is None or herd.name=='herd_alert.py')
    if not adaptive and (args.merge_factor!=1.35 or args.dominance_ratio!=1.25 or args.max_link_box_diags!=2.7
                         or args.min_herd!=2 or args.alert_delay!=.5 or args.switch_seconds!=1. or args.no_herd_history):
        print('WARNING: adaptive herd settings are only forwarded to the updated image-mode herd_alert.py.', flush=True)
    if not herd.is_file():
        parser.error(f'Herd script not found: {herd}')
    results = args.results.expanduser().resolve()
    run = None
    try:
        if reusing:
            run = args.reuse_run.expanduser().resolve() if args.reuse_run is not None else latest_saved_run(results)
            frames, actual_run = validate_saved_run(run)
            print(f'Reusing run: {run}', flush=True)
            print('[1/3] Skipping video extraction: saved frames found.', flush=True)
            print('[2/3] Skipping YOLO: saved detections found.', flush=True)
        else:
            video, model = (p.expanduser().resolve() for p in (args.video, args.model))
            for label, path in [('Video', video), ('Model', model)]:
                if not path.is_file():
                    parser.error(f'{label} not found: {path}')
            import ultralytics  # noqa: F401
            run = results / ('video_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + uuid4().hex[:6])
            run.mkdir(parents=True, exist_ok=False)
            frames, yolo_dir = (run / name for name in ('frames', 'drive_yolo'))
            print(f'Run directory: {run}', flush=True)
            print('\n[1/3] Extracting video frames...', flush=True)
            manifest = extract_frames(video, frames, args.fps)
            (run / 'frames.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
            print(f"Extracted {manifest['extracted_frames']} images at nominal {manifest['sampling_fps']:g} FPS.", flush=True)
            print('\n[2/3] Running YOLO on CPU...', flush=True)
            actual_run = predict(model, frames, yolo_dir, args.imgsz, args.conf, args.cow_class)
        herd_dir = new_analysis_dir(run, args.geometry) if reusing else run / 'drive_herd_analysis'
        filtered = None
        if args.reuse_filtered is not None:
            filtered = reuse_filtered_run(run,frames,args)
            print(f'\n[3/3] Reusing filtered detections: {filtered}', flush=True)
        elif not args.no_filter:
            # Separate, unique directory; raw YOLO output and prior analyses remain untouched.
            filtered = run / ('filtered_yolo_' + uuid4().hex[:10])
            print('\n[3/3] Filtering YOLO detections across video frames...', flush=True)
            filter_video_detections(run, frames, actual_run, filtered, args)
        print(f'\n[3/3] Running {herd.name} ({args.geometry}, {args.shape})...', flush=True)
        command = [sys.executable, str(herd), '--run-dir', str(filtered or actual_run),
                   '--original-dir', str(frames), '--out-dir', str(herd_dir),
                   '--geometry', args.geometry, '--shape', args.shape,
                   '--anchor', args.anchor, '--margin-factor', str(args.margin_factor),
                   '--link-factor', str(args.link_factor)]
        if adaptive:
            command += ['--merge-factor', str(args.merge_factor), '--dominance-ratio', str(args.dominance_ratio),
                        '--max-link-box-diags', str(args.max_link_box_diags), '--min-herd', str(args.min_herd),
                        '--alert-delay', str(args.alert_delay), '--switch-seconds', str(args.switch_seconds)]
            if args.no_herd_history or filtered is None:
                command.append('--no-herd-history')
        else:
            command += ['--device', args.device, '--depth-resolution', str(args.depth_resolution),
                        '--depth-max-side', str(args.depth_max_side)]
            if args.fov_x is not None:
                command += ['--fov-x', str(args.fov_x)]
            if args.model_id:
                command += ['--model-id', args.model_id]
        if args.cow_class is not None:
            command += ['--cow-class', str(args.cow_class)]
        if not args.no_beep:
            command.append('--beep')
        subprocess.run(command, cwd=str(ROOT), check=True)
        for name in ('report.json', 'alerts.json'):
            if not (herd_dir / name).is_file():
                raise RuntimeError(f'Herd script did not produce {name}')
        if filtered is not None:
            shutil.copy2(filtered/'filter_report.json',herd_dir/'filter_report.json')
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
        print(f'\nERROR: {exc}\nRun directory, if available: {run}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
