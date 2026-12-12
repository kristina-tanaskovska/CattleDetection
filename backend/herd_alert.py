"""Detect cattle outside an estimated herd circle using saved YOLO detections.

Input: an Ultralytics *predict* run folder with images and labels/*.txt
       (class x_center y_center width height [confidence], normalized).
Run:   python herd_alert.py --run-dir results/herd_input --beep
No model inference, SciPy, or additional ML packages are required.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from statistics import median

import cv2
import numpy as np

IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.bmp', '.webp', '.tif', '.tiff'}


@dataclass(frozen=True)
class Detection:
    class_id: int
    x: float
    y: float
    w: float
    h: float
    confidence: float | None = None

    @property
    def center(self):
        return (self.x, self.y)


def read_predictions(path, width, height, cow_class=None, min_confidence=0.0):
    """Convert normalized YOLO prediction boxes to original-image pixels."""
    detections = []
    for line_no, line in enumerate(path.read_text(encoding='utf-8-sig').splitlines(), 1):
        if not line.strip():
            continue
        fields = line.split()
        if len(fields) not in (5, 6):
            raise ValueError(f'{path.name}:{line_no}: expected 5 or 6 detection fields (not tracking or segmentation).')
        try:
            cls_f, x, y, w, h = map(float, fields[:5])
            conf = float(fields[5]) if len(fields) == 6 else None
            vals = [cls_f, x, y, w, h] + ([] if conf is None else [conf])
            if not all(math.isfinite(v) for v in vals):
                raise ValueError('non-finite value')
            if not cls_f.is_integer() or cls_f < 0:
                raise ValueError('invalid class ID')
            if not (0 <= x <= 1 and 0 <= y <= 1 and 0 < w <= 1 and 0 < h <= 1):
                raise ValueError('expected normalized xywh in [0, 1]')
            if conf is not None and not 0 <= conf <= 1:
                raise ValueError('invalid confidence')
        except ValueError as exc:
            raise ValueError(f'{path.name}:{line_no}: {exc}') from exc
        cls = int(cls_f)
        if cow_class is not None and cls != cow_class:
            continue
        if min_confidence > 0 and conf is None:
            raise ValueError(f'{path.name}:{line_no}: confidence missing; rerun YOLO with save_conf=True or omit --min-confidence.')
        if conf is not None and conf < min_confidence:
            continue
        detections.append(Detection(cls, x * width, y * height, w * width, h * height, conf))
    return detections


def connected_components(points, link_distance):
    """Connect two cattle when their center distance is within link_distance."""
    n = len(points)
    parent = list(range(n))
    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(n):
        for j in range(i):
            if math.dist(points[i], points[j]) <= link_distance:
                a, b = root(i), root(j)
                if a != b:
                    parent[b] = a
    groups = {}
    for i in range(n):
        groups.setdefault(root(i), []).append(i)
    return sorted(groups.values(), key=lambda g: (-len(g), g[0]))


def analyze_herd(detections, link_factor=1.8, margin_factor=0.5,
                 min_herd=3, link_px=None, radius_px=None):
    """Return a JSON-ready, per-image herd estimate. IDs are frame-local.

    The typical spacing is the median nearest-neighbor distance, with a
    half-box-diagonal floor to avoid unstable spacing from close detections.
    A strict majority proximity component is required to establish the herd.
    The circle covers the main group's centers plus a spacing-based margin.
    A cow is outside if its *center* is farther than the circle's radius.
    """
    points = [d.center for d in detections]
    n = len(points)
    base = dict(status='undetermined', reason=None, herd_center_px=None,
                herd_radius_px=None, typical_spacing_px=None,
                link_distance_px=None, main_group_ids=[], outside_ids=[], cows=[])
    for i, d in enumerate(detections):
        base['cows'].append(dict(id=i+1, class_id=d.class_id, confidence=d.confidence,
                                 center_px=list(d.center), box_xywh_px=[d.x, d.y, d.w, d.h],
                                 distance_from_herd_px=None, outside=None))
    if n < min_herd:
        base['reason'] = 'No cattle detected' if n == 0 else f'Need at least {min_herd} cattle to estimate a herd'
        return base
    nearest = [min(math.dist(p, q) for j, q in enumerate(points) if i != j)
               for i, p in enumerate(points)]
    size_floor = 0.5 * median(math.hypot(d.w, d.h) for d in detections)
    spacing = max(median(nearest), size_floor, 1.0)
    link = float(link_px) if link_px is not None else link_factor * spacing
    groups = connected_components(points, link)
    main = groups[0]
    base.update(typical_spacing_px=spacing, link_distance_px=link)
    if len(main) < min_herd or len(main) <= n / 2:
        base['reason'] = 'No clear majority herd; multiple or sparse groups'
        return base
    center = (float(median(points[i][0] for i in main)),
              float(median(points[i][1] for i in main)))
    radius = (float(radius_px) if radius_px is not None else
              max(math.dist(center, points[i]) for i in main) + margin_factor * spacing)
    base.update(herd_center_px=list(center), herd_radius_px=radius,
                main_group_ids=[i+1 for i in main])
    for cow in base['cows']:
        distance = math.dist(center, cow['center_px'])
        cow['distance_from_herd_px'] = distance
        cow['outside'] = distance > radius
        if cow['outside']:
            base['outside_ids'].append(cow['id'])
    base['status'] = 'alert' if base['outside_ids'] else 'ok'
    return base


def read_image(path):
    # imdecode/fromfile handles Windows paths containing non-ASCII characters.
    image = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f'Cannot decode image: {path}')
    return image


def save_image(path, image):
    ok, encoded = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 94])
    if not ok:
        raise OSError(f'Cannot encode image: {path}')
    encoded.tofile(str(path))


def annotate(image, detections, analysis):
    """Draw the herd circle, center, colored boxes, confidence and alert."""
    h, w = image.shape[:2]
    scale = max(0.45, min(w, h) / 1000 * 0.65)
    thick = max(2, round(min(w, h) / 450))
    font = cv2.FONT_HERSHEY_SIMPLEX
    green, red, blue, gray = (35, 190, 35), (20, 20, 240), (245, 135, 0), (140, 140, 140)

    def pt(x, y):
        return int(round(x)), int(round(y))

    def label(s, x, y, color):
        (tw, th), baseline = cv2.getTextSize(s, font, scale, thick)
        x = max(0, min(int(x), max(0, w - tw - 8)))
        y = max(th + 5, min(int(y), h - baseline - 5))
        cv2.rectangle(image, (x, y-th-5), (min(w-1, x+tw+7), min(h-1, y+baseline+3)), color, -1)
        cv2.putText(image, s, (x+3, y), font, scale, (255, 255, 255), thick, cv2.LINE_AA)

    if analysis['herd_center_px'] is not None:
        c = pt(*analysis['herd_center_px'])
        cv2.circle(image, c, round(analysis['herd_radius_px']), green, thick, cv2.LINE_AA)
        cv2.drawMarker(image, c, blue, cv2.MARKER_CROSS, max(15, thick*9), thick+1, cv2.LINE_AA)
        label('HERD CENTER', c[0]+thick*4, c[1]-thick*4, blue)
        for cow in analysis['cows']:
            if cow['outside']:
                cv2.line(image, c, pt(*cow['center_px']), red, thick, cv2.LINE_AA)
    for d, cow in zip(detections, analysis['cows']):
        color = red if cow['outside'] is True else green if cow['outside'] is False else gray
        x1, y1 = pt(d.x-d.w/2, d.y-d.h/2)
        x2, y2 = pt(d.x+d.w/2, d.y+d.h/2)
        cv2.rectangle(image, (max(0,x1),max(0,y1)), (min(w-1,x2),min(h-1,y2)), color, thick, cv2.LINE_AA)
        cv2.circle(image, pt(d.x,d.y), max(2,thick+1), color, -1, cv2.LINE_AA)
        conf = 'n/a' if d.confidence is None else f'{d.confidence:.1%}'
        prefix = 'OUTSIDE' if cow['outside'] is True else 'Cow'
        label(f"{prefix} #{cow['id']} {conf}", x1, y1-4, color)
    if analysis['status'] == 'alert':
        message = f"ALERT: {len(analysis['outside_ids'])} outside | {len(detections)} detected"
        color = red
    elif analysis['status'] == 'ok':
        message = f'OK: {len(detections)} detected cattle inside boundary'
        color = green
    else:
        message = f"UNKNOWN: {analysis['reason']}"
        color = gray
    label(message, 8, max(28, round(35*scale/0.65)), color)
    return image


def image_index(folder, recursive=False):
    paths = folder.rglob('*') if recursive else folder.iterdir()
    index = {}
    for path in sorted(paths):
        if path.is_file() and path.suffix.lower() in IMAGE_EXTS:
            key = path.stem.casefold()
            if key in index:
                raise ValueError(f'Duplicate image filename stem: {path} and {index[key]}. Process one folder at a time.')
            index[key] = path
    return index


def notify():
    try:
        import winsound
        winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
    except (ImportError, RuntimeError):
        print('\a', end='', flush=True)


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + '\n', encoding='utf-8')


def self_test():
    def boxes(points):
        return [Detection(0,x,y,30,20,0.9) for x,y in points]
    core = [(100,100),(140,100),(100,140),(140,140)]
    a = analyze_herd(boxes(core + [(500,400)]))
    assert a['status'] == 'alert' and a['outside_ids'] == [5], a
    assert a['herd_center_px'] == [120.0,120.0], a
    assert analyze_herd(boxes(core))['status'] == 'ok'
    assert analyze_herd(boxes([(100,100)]))['status'] == 'undetermined'
    assert analyze_herd(boxes(core + [(500+x,400+y) for x,y in core]))['status'] == 'undetermined'
    assert analyze_herd(boxes(core + [(500,400),(540,400)]))['outside_ids'] == [5,6]
    print('Self-test passed: compact herd, isolated cow, two strays, too few cows, and equally sized groups.')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-dir', type=Path, default=Path('results/herd_input'), help='YOLO prediction run folder')
    p.add_argument('--original-dir', type=Path, help='Optional clean original images folder; matches by filename stem')
    p.add_argument('--out-dir', type=Path, default=Path('results/herd_analysis'), help='New or empty output directory')
    p.add_argument('--cow-class', type=int, help='Class ID to keep (e.g. 0 custom model, 19 COCO). Default: all saved boxes.')
    p.add_argument('--min-confidence', type=float, default=0.0, help='Ignore detections below this confidence (default keeps all saved detections)')
    p.add_argument('--link-factor', type=float, default=1.8, help='Proximity link distance in units of typical spacing')
    p.add_argument('--margin-factor', type=float, default=0.5, help='Extra circle radius in units of typical spacing')
    p.add_argument('--min-herd', type=int, default=3, help='Minimum size of main herd (at least 2)')
    p.add_argument('--link-px', type=float, help='Optional fixed proximity link distance in pixels')
    p.add_argument('--radius-px', type=float, help='Optional fixed herd circle radius in pixels')
    p.add_argument('--beep', action='store_true', help='Play one notification sound per image with an alert')
    p.add_argument('--self-test', action='store_true', help='Run synthetic algorithm checks and exit')
    args = p.parse_args()
    if args.self_test:
        self_test()
        return 0
    numeric = [args.min_confidence,args.link_factor,args.margin_factor] + [v for v in (args.link_px,args.radius_px) if v is not None]
    if (not all(math.isfinite(v) for v in numeric) or not 0 <= args.min_confidence <= 1 or args.link_factor <= 0
        or args.margin_factor < 0 or args.min_herd < 2 or any(v is not None and v <= 0 for v in (args.link_px,args.radius_px))
        or (args.cow_class is not None and args.cow_class < 0)):
        p.error('Invalid threshold or herd size. See --help.')
    run = args.run_dir
    labels = run / 'labels'
    if not run.is_dir() or not labels.is_dir():
        p.error(f'Cannot find {labels}. Run YOLO predict with save=True save_txt=True save_conf=True (no labels folder is also possible when there are zero detections).')
    if args.original_dir is not None and not args.original_dir.is_dir():
        p.error(f'Original image folder does not exist: {args.original_dir}')
    try:
        images = image_index(run)
        originals = image_index(args.original_dir, recursive=True) if args.original_dir else {}
        if not images:
            raise ValueError(f'No saved prediction images in {run}; run YOLO with save=True.')
        if args.out_dir.exists() and (not args.out_dir.is_dir() or any(args.out_dir.iterdir())):
            raise ValueError(f'Output directory is not empty: {args.out_dir}. Use a new --out-dir.')
        if args.out_dir.resolve() in (run.resolve(), labels.resolve()) or (args.original_dir and args.out_dir.resolve() == args.original_dir.resolve()):
            raise ValueError('Output directory must be separate from the input folders.')
        args.out_dir.mkdir(parents=True, exist_ok=True)
    except (ValueError,OSError) as exc:
        p.error(str(exc))
    records = []
    alert_records = []
    errors = 0
    print(f'Processing {len(images)} saved prediction images from {run}')
    if args.cow_class is None:
        print('All saved boxes will be treated as cattle. Use --cow-class to filter a multi-class model.')
    for key, path in images.items():
        try:
            image = read_image(path)
            h,w = image.shape[:2]
            original = originals.get(key)
            if original is not None:
                raw = read_image(original)
                if raw.shape[:2] == (h,w):
                    image = raw
                else:
                    print(f'WARNING {path.name}: original size mismatch; drawing on the saved prediction image.')
            elif args.original_dir:
                print(f'WARNING {path.name}: no matching original; drawing on the saved prediction image.')
            label_path = labels / (path.stem + '.txt')
            missing = not label_path.is_file()
            dets = [] if missing else read_predictions(label_path, w,h,args.cow_class,args.min_confidence)
            result = analyze_herd(dets,args.link_factor,args.margin_factor,args.min_herd,args.link_px,args.radius_px)
            if missing:
                result['reason'] = 'No prediction label file (zero detections or missing export)'
            output = args.out_dir / (path.stem + '.jpg')
            result.update(image=path.name, annotated_image=output.name, source_label=str(label_path),
                          prediction_label_missing=missing, image_width=w, image_height=h, detected_cows=len(dets))
            save_image(output, annotate(image,dets,result))
            records.append(result)
            if result['status'] == 'alert':
                event = dict(event='cow_outside_herd', image=path.name, annotated_image=output.name,
                             herd_center_px=result['herd_center_px'], herd_radius_px=result['herd_radius_px'],
                             outside_cows=[cow for cow in result['cows'] if cow['outside']])
                alert_records.append(event)
                print(f"ALERT {path.name}: outside cow IDs {result['outside_ids']}", flush=True)
                if args.beep:
                    notify()
            else:
                print(f"{result['status'].upper()} {path.name}: {result['reason'] or f'{len(dets)} cattle inside'}")
        except (ValueError,OSError,cv2.error) as exc:
            errors += 1
            records.append(dict(image=path.name,status='error',reason=str(exc)))
            print(f'ERROR {path.name}: {exc}',file=sys.stderr)
    summary = dict(images=len(records), alert_images=len(alert_records),
                   ok_images=sum(r['status']=='ok' for r in records),
                   undetermined_images=sum(r['status']=='undetermined' for r in records), errors=errors)
    settings = dict(cow_class=args.cow_class, min_confidence=args.min_confidence, link_factor=args.link_factor,
                    margin_factor=args.margin_factor,min_herd=args.min_herd, link_px=args.link_px,radius_px=args.radius_px)
    write_json(args.out_dir / 'report.json', dict(summary=summary,settings=settings,images=records))
    write_json(args.out_dir / 'alerts.json', alert_records)
    print(f'\nFinished: {summary}\nResults and alert JSON: {args.out_dir.resolve()}')
    return 1 if errors else 0


if __name__ == '__main__':
    sys.exit(main())
