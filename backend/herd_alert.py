"""Detect cattle outside an adaptive image-space herd boundary using saved YOLO detections.

Input: an Ultralytics *predict* run folder with images and labels/*.txt
       (class x_center y_center width height [confidence], normalized).
Run:   python herd_alert.py --run-dir results/herd_input --beep
No model inference, SciPy, or additional ML packages are required.
Uses existing filter_report.json track IDs when available; no second tracker.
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


def _components(edges):
    """Connected components of a symmetric adjacency matrix."""
    parent = list(range(len(edges)))
    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, j in zip(*np.nonzero(np.tril(edges, -1))):
        a, b = root(int(i)), root(int(j))
        if a != b:
            parent[b] = a
    groups = {}
    for i in range(len(edges)):
        groups.setdefault(root(i), []).append(i)
    return list(groups.values())


def connected_components(points, link_distance):
    # Keep the original public helper for other project code.
    p = np.asarray(points, dtype=float).reshape(-1, 2)
    distances = np.linalg.norm(p[:, None] - p[None, :], axis=2)
    return sorted(_components(distances <= link_distance), key=lambda g: (-len(g), g[0]))


def group_cattle(points, diagonals, link_factor, merge_factor, max_link_box_diags, link_px):
    """Group using local apparent animal size, with capped adaptive spacing.

    Weak cross-group links need multiple independent nearby animals. A single
    accidental edge is insufficient to merge two established groups.
    This is image geometry, not calibrated ground distance.
    """
    dist = np.linalg.norm(points[:, None] - points[None, :], axis=2)
    scale = np.sqrt(diagonals[:, None] * diagonals[None, :])
    norm = dist / scale
    np.fill_diagonal(norm, np.inf)
    np.fill_diagonal(dist, np.inf)
    typical_size = float(np.median(diagonals))
    spacing_units = float(np.clip(np.median(norm.min(axis=1)), .5,
                                  max(.5, max_link_box_diags / link_factor)))
    spacing = spacing_units * typical_size
    if link_px is None:
        metric = norm
        link = min(link_factor * spacing_units, max_link_box_diags)
        link_report = link * typical_size  # representative, not global pixel cutoff
    else:
        metric = dist
        link = link_report = float(link_px)
    groups = _components(metric <= link)
    # Merge only with corroboration. Repeat as groups grow, but don't join
    # isolated singleton pairs using the weaker threshold alone.
    loose = metric <= link * merge_factor
    if merge_factor > 1:
        while True:
            best = None
            for i, a in enumerate(groups):
                for j in range(i+1, len(groups)):
                    b = groups[j]
                    if len(a) == len(b) == 1:
                        continue
                    cross = loose[np.ix_(a,b)]
                    if (cross.any(axis=1).sum() >= min(2,len(a)) and
                        cross.any(axis=0).sum() >= min(2,len(b)) and cross.sum() >= 2):
                        gap = float(metric[np.ix_(a,b)].min())
                        if best is None or gap < best[0]:
                            best = (gap,i,j)
            if best is None:
                break
            _, i, j = best
            groups[i] = sorted(groups[i] + groups[j]); del groups[j]
    def rank(g):
        sub = points[g]
        c = np.median(sub, axis=0)
        # Count first, then compactness in animal-size units; geometric tie-break
        # independent of YOLO's detection order.
        compactness = float(np.mean(np.linalg.norm(sub-c, axis=1)/diagonals[g]))
        return (-len(g), compactness, float(c[0]), float(c[1]))
    return sorted(groups, key=rank), spacing, link_report


class HerdHistory:
    """Causal reference selection from the pipeline's existing track IDs.

    Do not associate unrelated images by pixel position. Keep an established
    reference through brief size changes; let a persistent larger group win.
    """
    def __init__(self, switch_seconds=1.0, alert_delay=.5, memory_seconds=2.0):
        self.switch_seconds = switch_seconds
        self.alert_delay = alert_delay
        self.memory_seconds = memory_seconds
        self.reference_ids = set()
        self.reference_time = None
        self.challenger_ids = set()
        self.challenger_since = None
        self.outside_since = {}

    def select(self, groups, track_ids, now, spatial_confirmed, dominance_ratio):
        chosen = groups[0]
        confirmed = spatial_confirmed
        source = 'spatial' if confirmed else 'provisional'
        if track_ids is None or now is None:
            return chosen, confirmed, source
        def ids(g):
            return {track_ids[i] for i in g if track_ids[i] is not None}
        if self.reference_time is not None and now-self.reference_time > self.memory_seconds:
            self.reference_ids.clear()
            self.challenger_ids.clear(); self.challenger_since = None
        if self.reference_ids:
            overlaps = [len(ids(g) & self.reference_ids) for g in groups]
            ranked = sorted(range(len(groups)), key=lambda j: -overlaps[j])
            j = ranked[0]
            runner = overlaps[ranked[1]] if len(ranked)>1 else 0
            incumbent = groups[j]
            # Require unique identity evidence, not just an arbitrary equal split.
            if overlaps[j] >= 2 and overlaps[j] > runner and overlaps[j] >= .4*len(incumbent):
                challenger = chosen is not incumbent and len(chosen) >= max(len(incumbent)+1,
                                                                           1.5*len(incumbent))
                if challenger:
                    current = ids(chosen)
                    if not self.challenger_ids or len(current & self.challenger_ids) < max(1,.5*len(self.challenger_ids)):
                        self.challenger_since = now
                    self.challenger_ids = current
                    if self.challenger_since is None:
                        self.challenger_since = now
                    if now-self.challenger_since < self.switch_seconds:
                        chosen, confirmed, source = incumbent, True, 'history'
                    else:
                        self.challenger_ids.clear(); self.challenger_since = None
                else:
                    self.challenger_ids.clear(); self.challenger_since = None
                    chosen, confirmed, source = incumbent, True, 'history'
            else:
                self.challenger_ids.clear(); self.challenger_since = None
        if confirmed and len(ids(chosen)) >= 2:
            self.reference_ids = ids(chosen)
            self.reference_time = now
        return chosen, confirmed, source

    def confirm_outside(self, candidates, track_ids, now):
        """Require consecutive observed outside time; never invent a cow."""
        if track_ids is None or now is None:
            self.outside_since.clear()
            return set(candidates)
        updated = {}
        confirmed = set()
        for i in candidates:
            tid = track_ids[i]
            if tid is None:
                # Can't time-confirm an untracked observation.
                if self.alert_delay == 0:
                    confirmed.add(i)
                continue
            started = self.outside_since.get(tid, now)
            updated[tid] = started
            if now-started + 1e-8 >= self.alert_delay:
                confirmed.add(i)
        self.outside_since = updated
        return confirmed


def _boundary(points, main, shape, margin, radius_px):
    sub = points[main]
    center = np.median(sub, axis=0)
    offsets = sub-center
    if shape == 'circle':
        radius = float(radius_px) if radius_px is not None else float(np.linalg.norm(offsets, axis=1).max()+margin)
        radius = max(radius, 1.)
        return center, radius, None, np.linalg.norm(points-center,axis=1)/radius
    # Fit an oriented ellipse to the selected group and scale it to contain
    # all member anchors; never let a thin/collinear group create zero axes.
    cov = offsets.T @ offsets / len(sub)
    _, vecs = np.linalg.eigh(cov)
    basis = vecs[:, ::-1]
    local = offsets @ basis
    axes = np.maximum(np.abs(local).max(axis=0), 1.)
    axes *= max(1., float(np.linalg.norm(local/axes, axis=1).max()))
    axes += margin
    angle = math.degrees(math.atan2(basis[1,0],basis[0,0])) % 180
    normalized = np.linalg.norm(((points-center) @ basis)/axes, axis=1)
    ellipse = dict(semi_axes_px=axes.tolist(), angle_deg=angle)
    return center, float(max(axes)), ellipse, normalized


def analyze_herd(detections, link_factor=1.8, margin_factor=0.5,
                 min_herd=2, link_px=None, radius_px=None, *,
                 merge_factor=1.35, dominance_ratio=1.25, max_link_box_diags=2.7,
                 shape='circle', anchor='center', track_ids=None, timestamp=None, history=None):
    """Preserve legacy report keys; add explicit reference and cow states.

    Green: in the selected herd. Orange: provisional/competing group or pending
    alert. Red: outside a confirmed reference. Gray: no reliable reference.
    Cow IDs remain frame-local; track_id is a separate optional field.
    """
    points = np.array([(d.x, d.y + (d.h/2 if anchor=='bottom' else 0.))
                       for d in detections], dtype=float).reshape(-1,2)
    n = len(points)
    if track_ids is not None and len(track_ids) != n:
        raise ValueError('Track ID count does not match detections')
    base = dict(status='undetermined', reason=None, herd_center_px=None,
                herd_radius_px=None, typical_spacing_px=None, link_distance_px=None,
                main_group_ids=[], outside_ids=[], cows=[], herd_ellipse_px=None,
                shape=shape, anchor=anchor, reference_confirmed=False,
                selection_source=None, groups=[], pending_ids=[], ambiguous_ids=[])
    for i, d in enumerate(detections):
        base['cows'].append(dict(id=i+1, class_id=d.class_id, confidence=d.confidence,
                                 center_px=list(d.center), box_xywh_px=[d.x,d.y,d.w,d.h],
                                 anchor_px=points[i].tolist(), track_id=None if track_ids is None else track_ids[i],
                                 distance_from_herd_px=None, outside=None, classification='unknown'))
    def insufficient(reason):
        base['reason'] = reason
        if history is not None:
            history.confirm_outside([], track_ids, timestamp)
        return base
    if n < min_herd:
        return insufficient('No cattle detected' if n==0 else f'Need at least {min_herd} nearby cattle')
    diagonals = np.maximum(1., np.array([math.hypot(d.w,d.h) for d in detections]))
    groups, spacing, link = group_cattle(points, diagonals, link_factor, merge_factor,
                                         max_link_box_diags, link_px)
    base.update(typical_spacing_px=spacing, link_distance_px=link,
                groups=[[i+1 for i in g] for g in groups])
    candidates = [g for g in groups if len(g)>=min_herd]
    if not candidates:
        return insufficient('No sufficiently connected cattle group')
    main = candidates[0]
    second = len(groups[1]) if len(groups)>1 else 0
    # Plurality is sufficient, but don't call a lone pair among many scattered
    # animals a confirmed reference. A compact pair alone is a valid herd.
    confirmed = (second==0 or len(main)>=dominance_ratio*second) and (len(main)>=3 or len(main)>=n/2)
    source = 'spatial' if confirmed else 'provisional'
    if history is not None:
        main, confirmed, source = history.select(candidates, track_ids, timestamp, confirmed, dominance_ratio)
    main_set = set(main)
    # Determine margin from local scale inside the reference, not the size of
    # distant animals. The pixel value is an approximate image-space measure.
    reference_spacing = spacing / float(np.median(diagonals)) * float(np.median(diagonals[main]))
    center, radius, ellipse, normdist = _boundary(points, main, shape, margin_factor*reference_spacing, radius_px)
    base.update(herd_center_px=center.tolist(), herd_radius_px=radius, herd_ellipse_px=ellipse,
                main_group_ids=[i+1 for i in main], reference_confirmed=confirmed, selection_source=source)
    competing = {i for g in groups if g is not main and len(g)>=min_herd
                 and len(g)*dominance_ratio>len(main) for i in g}
    outside_candidates = []
    for i, cow in enumerate(base['cows']):
        cow['distance_from_herd_px'] = float(np.linalg.norm(points[i]-center))
        cow['boundary_score'] = float(normdist[i])
        # With a fixed manual radius, preserve explicit boundary semantics.
        if i in main_set and (radius_px is None or normdist[i]<=1.+1e-8):
            cow.update(outside=False, classification='herd')
        elif not confirmed or i in competing:
            cow['classification'] = 'secondary_group'
            base['ambiguous_ids'].append(i+1)
        elif normdist[i] <= 1.+1e-8:
            cow.update(outside=False, classification='herd')
        else:
            outside_candidates.append(i)
    allowed = (history.confirm_outside(outside_candidates, track_ids, timestamp)
               if history is not None else set(outside_candidates))
    for i in outside_candidates:
        cow = base['cows'][i]
        if i in allowed:
            cow.update(outside=True, classification='outside')
            base['outside_ids'].append(i+1)
        else:
            cow['classification'] = 'pending_outside'
            base['pending_ids'].append(i+1)
    if base['outside_ids']:
        base['status'] = 'alert'
    elif not confirmed or base['ambiguous_ids'] or base['pending_ids']:
        base['reason'] = ('Provisional reference herd' if not confirmed else
                          'Competing cattle group' if base['ambiguous_ids'] else 'Outside candidate awaiting confirmation')
    else:
        base['status'] = 'ok'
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
    green, red, blue, gray, amber = (35, 190, 35), (20, 20, 240), (245, 135, 0), (140, 140, 140), (0, 155, 235)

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
        boundary_color = green if analysis.get('reference_confirmed', True) else amber
        ellipse = analysis.get('herd_ellipse_px')
        if ellipse is not None:
            axes = tuple(max(1, round(a)) for a in ellipse['semi_axes_px'])
            cv2.ellipse(image, c, axes, ellipse['angle_deg'], 0, 360, boundary_color, thick, cv2.LINE_AA)
        else:
            cv2.circle(image, c, max(1,round(analysis['herd_radius_px'])), boundary_color, thick, cv2.LINE_AA)
        cv2.drawMarker(image, c, blue, cv2.MARKER_CROSS, max(15, thick*9), thick+1, cv2.LINE_AA)
        label('HERD CENTER' if analysis.get('reference_confirmed',True) else 'PROVISIONAL CENTER', c[0]+thick*4, c[1]-thick*4, blue)
        for cow in analysis['cows']:
            if cow['outside']:
                cv2.line(image, c, pt(*cow['center_px']), red, thick, cv2.LINE_AA)
    for d, cow in zip(detections, analysis['cows']):
        state = cow.get('classification', 'unknown')
        color = (red if cow['outside'] is True else green if cow['outside'] is False
                 else amber if state in ('secondary_group','pending_outside') else gray)
        x1, y1 = pt(d.x-d.w/2, d.y-d.h/2)
        x2, y2 = pt(d.x+d.w/2, d.y+d.h/2)
        cv2.rectangle(image, (max(0,x1),max(0,y1)), (min(w-1,x2),min(h-1,y2)), color, thick, cv2.LINE_AA)
        cv2.circle(image, pt(d.x,d.y), max(2,thick+1), color, -1, cv2.LINE_AA)
        conf = 'n/a' if d.confidence is None else f'{d.confidence:.1%}'
        prefix = {'outside':'OUTSIDE','secondary_group':'GROUP?','pending_outside':'PENDING'}.get(state,'Cow')
        ident = f"T{cow['track_id']}" if cow.get('track_id') is not None else f"#{cow['id']}"
        label(f"{prefix} {ident} {conf}", x1, y1-4, color)
    if analysis['status'] == 'alert':
        message = f"ALERT: {len(analysis['outside_ids'])} outside | {len(detections)} detected"
        color = red
    elif analysis['status'] == 'ok':
        message = f'OK: {len(detections)} detected cattle inside boundary'
        color = green
    else:
        message = f"REVIEW: {analysis['reason']}" if analysis['herd_center_px'] is not None else f"UNKNOWN: {analysis['reason']}"
        color = amber if analysis['herd_center_px'] is not None else gray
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


def load_track_report(path, images):
    """Validate that tracking metadata covers this exact frame set in time order."""
    report = json.loads(path.read_text(encoding='utf-8'))
    entries = report['frames']
    indexed = {Path(e['image']).stem.casefold():e for e in entries}
    times = [float(e['time_seconds']) for e in entries]
    if (len(indexed)!=len(entries) or set(indexed)!=set(images) or
            not all(math.isfinite(t) for t in times) or any(b<=a for a,b in zip(times,times[1:]))):
        raise ValueError('filter_report.json does not match input frame set/timestamps')
    return indexed


def track_ids_for_frame(entry, dets, cow_class, min_confidence):
    accepted = [o for o in entry['detections'] if o['accepted']
                and (cow_class is None or o['class_id']==cow_class)
                and (o['confidence'] is None or o['confidence']>=min_confidence)]
    if len(accepted)!=len(dets):
        raise ValueError('Tracking report and label count differ; rerun filtering or use --no-herd-history')
    ids = []
    for ob,d in zip(accepted,dets):
        if (ob['class_id']!=d.class_id or ob['confidence']!=d.confidence or
            not np.allclose(ob['box_xywh_px'], [d.x,d.y,d.w,d.h], rtol=1e-5, atol=1e-4)):
            raise ValueError('Tracking report and YOLO label order/coordinates differ')
        tid = ob['track_id']
        if tid is not None and (not isinstance(tid,int) or tid<1):
            raise ValueError('Invalid track ID')
        ids.append(tid)
    known = [i for i in ids if i is not None]
    if len(set(known))!=len(known):
        raise ValueError('Duplicate track IDs in a frame')
    return ids


def self_test():
    def boxes(points, w=30, h=20):
        return [Detection(0,x,y,w,h,.9) for x,y in points]
    core = [(100,100),(140,100),(100,140),(140,140)]
    far = [(x+450,y+300) for x,y in core]
    near = [(x+120,y) for x,y in core]
    a = analyze_herd(boxes(core+[(500,400)]))
    assert a['status']=='alert' and a['outside_ids']==[5] and a['herd_center_px']==[120.,120.], a
    assert analyze_herd(boxes(core))['status']=='ok'
    assert analyze_herd(boxes([(100,100)]))['status']=='undetermined'
    assert analyze_herd(boxes([(100,100),(140,100)]))['status']=='ok'
    assert analyze_herd(boxes([(100,100),(500,100),(900,100)]))['herd_center_px'] is None
    a = analyze_herd(boxes(core+near))
    assert a['status']=='ok' and len(a['main_group_ids'])==8, a
    a = analyze_herd(boxes(core+far))
    assert a['herd_center_px'] is not None and not a['reference_confirmed'] and len(a['ambiguous_ids'])==4 and not a['outside_ids'], a
    a = analyze_herd(boxes(core+far[:3]+[(900,500),(940,500)]))
    assert a['reference_confirmed'] and len(a['main_group_ids'])==4 and a['status']=='alert', a
    a = analyze_herd(boxes(core+[(500,400),(540,400)]))
    assert a['outside_ids']==[5,6], a
    a = analyze_herd(boxes(core+[(500,400)]), shape='ellipse')
    assert a['herd_ellipse_px'] and a['outside_ids']==[5], a
    # Perspective-scale example: distant small cattle don't inherit a large
    # foreground pixel threshold and a remote singleton stays separate.
    a = analyze_herd(boxes(core)+boxes([(500,100),(512,100),(506,112),(570,100)],9,6))
    assert any(g==[5,6,7] for g in a['groups']) and [8] in a['groups'], a
    hist = HerdHistory(alert_delay=.5)
    a = analyze_herd(boxes(core+far[:2]), track_ids=list(range(1,7)), timestamp=0., history=hist)
    assert a['reference_confirmed'] and a['pending_ids']==[5,6], a
    a = analyze_herd(boxes(far+core), track_ids=[5,6,7,8,1,2,3,4], timestamp=.1, history=hist)
    assert a['main_group_ids']==[5,6,7,8] and a['selection_source']=='history' and not a['outside_ids'], a
    a = analyze_herd(boxes(core+[(500,400)]), track_ids=[1,2,3,4,9], timestamp=.2, history=hist)
    assert a['pending_ids']==[5], a
    a = analyze_herd(boxes(core+[(500,400)]), track_ids=[1,2,3,4,9], timestamp=.7, history=hist)
    assert a['outside_ids']==[5], a
    print('Self-test passed: proximity merge, plurality, equal groups, sparse/low count, scale, ellipse, track continuity and alert delay.')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-dir', type=Path, default=Path('results/herd_input'), help='YOLO prediction run folder')
    p.add_argument('--original-dir', type=Path, help='Optional clean original images folder; matches by filename stem')
    p.add_argument('--out-dir', type=Path, default=Path('results/herd_analysis'), help='New or empty output directory')
    p.add_argument('--cow-class', type=int, help='Class ID to keep (e.g. 0 custom model, 19 COCO). Default: all saved boxes.')
    p.add_argument('--min-confidence', type=float, default=0.0, help='Ignore detections below this confidence (default keeps all saved detections)')
    p.add_argument('--link-factor', type=float, default=1.8, help='Proximity link distance in units of typical spacing')
    p.add_argument('--margin-factor', type=float, default=0.5, help='Extra circle radius in units of typical spacing')
    p.add_argument('--min-herd', type=int, default=2, help='Minimum connected cattle per herd (default 2)')
    p.add_argument('--geometry', choices=['image'], default='image', help='CPU-only image geometry')
    p.add_argument('--shape', choices=['ellipse','circle'], default='circle')
    p.add_argument('--anchor', choices=['center','bottom'], default='center')
    p.add_argument('--merge-factor', type=float, default=1.35, help='Nearby-group merge multiplier; 1 disables extra merging')
    p.add_argument('--dominance-ratio', type=float, default=1.25, help='Minimum largest-to-runner-up count ratio')
    p.add_argument('--max-link-box-diags', type=float, default=2.7, help='Cap strong link in pair-local box diagonal units')
    p.add_argument('--alert-delay', type=float, default=.5, help='Seconds continuously outside with track IDs; 0 disables delay')
    p.add_argument('--switch-seconds', type=float, default=1., help='Seconds a much larger challenger persists before switching')
    p.add_argument('--track-report', type=Path, help='Optional filter_report.json (automatically found in run-dir)')
    p.add_argument('--no-herd-history', action='store_true', help='Ignore track report and classify frames independently')
    p.add_argument('--link-px', type=float, help='Optional fixed proximity link distance in pixels')
    p.add_argument('--radius-px', type=float, help='Optional fixed herd circle radius in pixels')
    p.add_argument('--beep', action='store_true', help='Play one notification sound per image with an alert')
    p.add_argument('--self-test', action='store_true', help='Run synthetic algorithm checks and exit')
    args = p.parse_args()
    if args.self_test:
        self_test()
        return 0
    numeric = [args.min_confidence,args.link_factor,args.margin_factor,args.merge_factor,args.dominance_ratio,args.max_link_box_diags,args.alert_delay,args.switch_seconds] + [v for v in (args.link_px,args.radius_px) if v is not None]
    if (not all(math.isfinite(v) for v in numeric) or not 0 <= args.min_confidence <= 1 or args.link_factor <= 0
        or args.margin_factor < 0 or args.merge_factor < 1 or args.dominance_ratio <= 1
        or args.max_link_box_diags <= 0 or args.alert_delay < 0 or args.switch_seconds < 0 or args.min_herd < 2 or any(v is not None and v <= 0 for v in (args.link_px,args.radius_px))
        or (args.cow_class is not None and args.cow_class < 0)):
        p.error('Invalid threshold or herd size. See --help.')
    if args.radius_px is not None and args.shape != 'circle':
        p.error('--radius-px requires --shape circle')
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
        track_report = args.track_report or run/'filter_report.json'
        tracking = None
        if not args.no_herd_history and (args.track_report is not None or track_report.is_file()):
            tracking = load_track_report(track_report, images)
            images = {key:images[key] for key in tracking}
        history = HerdHistory(args.switch_seconds,args.alert_delay) if tracking is not None else None
        args.out_dir.mkdir(parents=True, exist_ok=True)
    except (ValueError,OSError,KeyError,TypeError) as exc:
        p.error(str(exc))
    records = []
    alert_records = []
    errors = 0
    print(f'Processing {len(images)} saved prediction images from {run}')
    if args.cow_class is None:
        print('All saved boxes will be treated as cattle. Use --cow-class to filter a multi-class model.')
    print('Herd tracking: ' + ('existing filter track IDs' if history is not None else 'frame-independent (no track report used)'), flush=True)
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
            entry = tracking[key] if tracking is not None else None
            ids = track_ids_for_frame(entry,dets,args.cow_class,args.min_confidence) if entry is not None else None
            result = analyze_herd(dets,args.link_factor,args.margin_factor,args.min_herd,args.link_px,args.radius_px,
                                  merge_factor=args.merge_factor,dominance_ratio=args.dominance_ratio,
                                  max_link_box_diags=args.max_link_box_diags,shape=args.shape,anchor=args.anchor,
                                  track_ids=ids,timestamp=float(entry['time_seconds']) if entry else None,history=history)
            if entry is not None:
                result['time_seconds'] = float(entry['time_seconds'])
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
                             herd_ellipse_px=result['herd_ellipse_px'], shape=result['shape'],
                             outside_cows=[cow for cow in result['cows'] if cow['outside']])
                alert_records.append(event)
                print(f"ALERT {path.name}: outside cow IDs {result['outside_ids']}", flush=True)
                if args.beep:
                    notify()
            else:
                print(f"{result['status'].upper()} {path.name}: {result['reason'] or f'{len(dets)} cattle inside'}")
        except (ValueError,OSError,cv2.error,KeyError,TypeError) as exc:
            if history is not None:
                history.outside_since.clear()
            errors += 1
            records.append(dict(image=path.name,status='error',reason=str(exc)))
            print(f'ERROR {path.name}: {exc}',file=sys.stderr)
    summary = dict(images=len(records), alert_images=len(alert_records),
                   ok_images=sum(r['status']=='ok' for r in records),
                   undetermined_images=sum(r['status']=='undetermined' for r in records), errors=errors,
                   reference_images=sum(r.get('herd_center_px') is not None for r in records),
                   provisional_images=sum(r.get('herd_center_px') is not None and not r.get('reference_confirmed') for r in records),
                   no_reference_images=sum(r['status']=='undetermined' and r.get('herd_center_px') is None for r in records),
                   ambiguous_images=sum(bool(r.get('ambiguous_ids')) for r in records),
                   pending_images=sum(bool(r.get('pending_ids')) for r in records))
    settings = dict(cow_class=args.cow_class, min_confidence=args.min_confidence, link_factor=args.link_factor,
                    margin_factor=args.margin_factor,min_herd=args.min_herd, link_px=args.link_px,radius_px=args.radius_px,
                    merge_factor=args.merge_factor, dominance_ratio=args.dominance_ratio,
                    max_link_box_diags=args.max_link_box_diags,shape=args.shape,anchor=args.anchor,
                    track_history=history is not None,alert_delay=args.alert_delay,switch_seconds=args.switch_seconds)
    write_json(args.out_dir / 'report.json', dict(summary=summary,settings=settings,images=records))
    write_json(args.out_dir / 'alerts.json', alert_records)
    print(f'\nFinished: {summary}\nResults and alert JSON: {args.out_dir.resolve()}')
    return 1 if errors else 0


if __name__ == '__main__':
    sys.exit(main())
