"""Detect cattle outside an adaptive herd ellipse using saved YOLO detections.

Input: an Ultralytics *predict* run folder with images and labels/*.txt
       (class x_center y_center width height [confidence], normalized).
Run:   python herd_alert_3d.py --run-dir results/herd_input --beep
Default mode needs only NumPy/OpenCV. Optional depth models or a calibrated
homography estimate the herd on a ground plane; depth models use clean images.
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


class GeometryError(ValueError):
    """Ground geometry could not be estimated reliably enough to classify."""


def perspective(points, H):
    points = np.asarray(points, dtype=np.float64).reshape(-1, 2)
    out = np.column_stack((points, np.ones(len(points)))) @ H.T
    if np.any(np.abs(out[:, 2]) < 1e-9):
        raise GeometryError('Projection reaches the horizon or is singular')
    if np.any(out[:, 2] > 0) and np.any(out[:, 2] < 0):
        raise GeometryError('Points straddle the projective horizon')
    xy = out[:, :2] / out[:, 2:]
    if not np.isfinite(xy).all():
        raise GeometryError('Non-finite projected coordinates')
    return xy


@dataclass
class Geometry:
    # Homography from original image pixels to a local 2-D analysis plane.
    H: np.ndarray
    mode: str = 'image'
    units: str = 'px'
    diagnostics: dict | None = None
    def to_plane(self, points):
        return perspective(points, self.H)
    def to_image(self, points):
        return perspective(points, np.linalg.inv(self.H))


def make_K(w, h, fov_x=None, K=None):
    if K is not None:
        return K.copy()
    if fov_x is None:
        raise GeometryError('Provide --fov-x or --intrinsics for this depth source')
    f = w / (2 * math.tan(math.radians(fov_x) / 2))
    return np.array([[f, 0, (w-1)/2], [0, f, (h-1)/2], [0, 0, 1.]])


def ground_from_depth(depth, K, detections, w, h, tolerance_ratio=.015,
                      min_inliers=.60, mode='depth-anything'):
    """RANSAC a locally planar ground surface, then build a ray-plane homography.

    depth is optical-axis (Z) depth, NOT inverse depth or ray length. Camera
    coordinates are OpenCV x-right, y-down, z-forward. Cow boxes are excluded
    from plane estimation, so body height does not move the fitted plane.
    """
    depth = np.asarray(depth, dtype=np.float64)
    if depth.ndim != 2 or min(depth.shape) < 2:
        raise GeometryError('Expected a 2-D optical-axis depth map')
    # Use original pixel coordinates, sampling the lower-res map if necessary.
    # Limit fitting to a padded region around the detections, not the whole sky.
    xs = np.array([d.x for d in detections]); ys = np.array([d.y for d in detections])
    if not len(xs):
        raise GeometryError('No detections for local ground fit')
    pad_x = max(.12*w, .3*np.ptp(xs)); pad_y = max(.12*h, .3*np.ptp(ys))
    xx, yy = np.meshgrid(np.linspace(max(0,xs.min()-pad_x), min(w-1,xs.max()+pad_x), 110),
                         np.linspace(max(0,ys.min()-pad_y), min(h-1,ys.max()+pad_y), 110))
    uv = np.column_stack((xx.ravel(), yy.ravel()))
    keep = np.ones(len(uv), dtype=bool)
    for d in detections:
        keep &= ~((np.abs(uv[:,0]-d.x) <= .60*d.w) & (np.abs(uv[:,1]-d.y) <= .60*d.h))
    uv = uv[keep]
    dh,dw = depth.shape
    ix = np.clip(np.rint((uv[:,0]+.5)*dw/w-.5).astype(int),0,dw-1)
    iy = np.clip(np.rint((uv[:,1]+.5)*dh/h-.5).astype(int),0,dh-1)
    z = depth[iy,ix]
    valid = np.isfinite(z) & (z > 0)
    uv,z = uv[valid],z[valid]
    if len(z) < 120:
        raise GeometryError('Not enough valid background depth samples')
    rng = np.random.default_rng(42)
    if len(z)>3000:
        take=rng.choice(len(z),3000,replace=False); uv,z=uv[take],z[take]
    invK = np.linalg.inv(K)
    rays = np.column_stack((uv,np.ones(len(uv)))) @ invK.T
    rays /= rays[:,2:]
    xyz = rays * z[:,None]
    tol = max(1e-6, float(np.median(z))*tolerance_ratio)
    best = np.zeros(len(z), dtype=bool); best_count=0
    for _ in range(160):
        a,b,c=xyz[rng.choice(len(z),3,replace=False)]
        normal=np.cross(b-a,c-a); length=np.linalg.norm(normal)
        if length < 1e-10: continue
        normal/=length
        mask=np.abs(np.einsum('ij,j->i',xyz-a,normal))<=tol
        count=int(mask.sum())
        if count>best_count: best,best_count=mask,count
    if best_count < max(100,min_inliers*len(z)):
        raise GeometryError(f'Weak ground plane support ({best_count/len(z):.0%})')
    for _ in range(2):
        p0=xyz[best].mean(axis=0)
        _,sing,vh=np.linalg.svd(xyz[best]-p0,full_matrices=False)
        normal=vh[-1]
        if sing[1] < 1e-8 or sing[1]/max(sing[0],1e-8)<.035:
            raise GeometryError('Ground samples are geometrically degenerate')
        best=np.abs(np.einsum('ij,j->i',xyz-p0,normal))<=tol
        if best.sum()<max(100,min_inliers*len(z)):
            raise GeometryError('Ground plane refinement rejected')
    # Inliers must span the detection region rather than a tiny distant patch.
    support=uv[best]
    if (np.ptp(support[:,0]) < max(.5*np.ptp(xs),.04*w) or
        np.ptp(support[:,1]) < max(.5*np.ptp(ys),.04*h)):
        raise GeometryError('Ground inliers do not cover the herd region')
    offset=float(normal@p0)
    if offset<0: normal=-normal; offset=-offset
    if offset < 1e-6:
        raise GeometryError('Ground plane passes too close to camera center')
    # Choose two orthonormal axes tangent to the plane. Use origin at nearest
    # point on plane to the camera, so dot(e_i, P) gives planar coordinates.
    axis=np.array([1.,0,0]); axis-=normal*(axis@normal)
    if np.linalg.norm(axis)<.1:
        axis=np.array([0.,1,0]); axis-=normal*(axis@normal)
    e1=axis/np.linalg.norm(axis); e2=np.cross(normal,e1)
    H=np.vstack((offset*e1,offset*e2,normal))@invK
    anchors=np.column_stack((xs,ys,np.ones(len(xs))))@invK.T
    denom=anchors@normal
    if np.any(denom<=.03):
        raise GeometryError('At least one cow ray is near/above the ground horizon')
    diag=dict(ground_inlier_fraction=float(best.mean()), ground_samples=len(z),
              plane_normal_camera=normal.tolist(), plane_offset=offset,
              residual_median=float(np.median(np.abs((xyz[best]-p0)@normal))),
              plane_tolerance=tol, intrinsics_px=K.tolist(), image_to_plane=H.tolist(),
              warning='Estimated local flat ground; model scale/tilt are not survey-calibrated.')
    return Geometry(H, mode, 'estimated_m', diag)


class DepthEstimator:
    def __init__(self, args):
        self.args=args
        self.model=None
        if args.geometry not in ('depth-anything','moge2'): return
        try:
            import torch
            self.torch=torch
            if args.device=='cuda' and not torch.cuda.is_available():
                raise GeometryError('CUDA requested but unavailable')
            if args.geometry=='depth-anything':
                from transformers import AutoImageProcessor, AutoModelForDepthEstimation
                name=args.model_id or 'depth-anything/Depth-Anything-V2-Metric-Outdoor-Small-hf'
                self.processor=AutoImageProcessor.from_pretrained(name)
                self.model=AutoModelForDepthEstimation.from_pretrained(name).to(args.device).eval()
            else:
                from moge.model.v2 import MoGeModel
                name=args.model_id or 'microsoft/moge-2-vits-normal'
                self.model=MoGeModel.from_pretrained(name).to(args.device).eval()
        except (ImportError, RuntimeError, OSError) as exc:
            raise GeometryError(f'Cannot initialize {args.geometry}: {exc}') from exc
        print(f'Loaded depth model {name} on {args.device}',flush=True)

    def infer(self, image, stem, K):
        a=self.args; h,w=image.shape[:2]
        if a.geometry=='depth-map':
            path=a.depth_dir/(stem+'_depth.npy')
            if not path.is_file(): path=a.depth_dir/(stem+'.npy')
            if not path.is_file(): raise GeometryError(f'Missing depth map: {path}')
            depth=np.load(path,allow_pickle=False)
            # The external map must have matching aspect/geometry (no crop or padding).
            if depth.ndim!=2 or abs(depth.shape[1]/depth.shape[0]/(w/h)-1)>.025:
                raise GeometryError('External depth map aspect ratio does not match original image')
            return depth,make_K(w,h,a.fov_x,K)
        rgb=cv2.cvtColor(image,cv2.COLOR_BGR2RGB)
        if a.geometry=='depth-anything':
            K=make_K(w,h,a.fov_x,K)
            inputs=self.processor(images=rgb,return_tensors='pt')
            inputs={k:v.to(a.device) for k,v in inputs.items()}
            with self.torch.inference_mode():
                outputs=self.model(**inputs)
                pred=self.processor.post_process_depth_estimation(outputs, target_sizes=[(h,w)])[0]['predicted_depth']
            return pred.detach().float().cpu().numpy(),K
        # MoGe-2 supplies normalized camera intrinsics and optical-axis depth.
        # Resize for CPU memory; normalized intrinsics are invariant to this resize.
        ratio=min(1.,a.depth_max_side/max(w,h))
        if ratio<1: rgb=cv2.resize(rgb,(max(1,round(w*ratio)),max(1,round(h*ratio))),interpolation=cv2.INTER_AREA)
        tensor=self.torch.from_numpy(rgb.copy()).to(a.device,dtype=self.torch.float32).permute(2,0,1)/255.
        fov=a.fov_x
        if K is not None:
            fov=math.degrees(2*math.atan(w/(2*K[0,0])))
        with self.torch.inference_mode():
            out=self.model.infer(tensor, fov_x=fov, resolution_level=a.depth_resolution, use_fp16=False)
        depth=out['depth'].detach().float().cpu().numpy()
        if 'mask' in out:
            depth=np.where(out['mask'].detach().cpu().numpy(),depth,np.nan)
        if K is None:
            if a.fov_x is not None:
                K=make_K(w,h,a.fov_x)
            else:
                K=np.diag([w,h,1.])@out['intrinsics'].detach().float().cpu().numpy()
        return depth,K


def analyze_herd(detections, link_factor=1.8, margin_factor=0.5,
                 min_herd=3, link_px=None, radius_px=None, *, geometry=None,
                 shape='ellipse', anchor='center', link_distance=None,
                 margin_distance=None, geometry_error=None):
    """Majority clustering, regularized PCA ellipse, then outlier scoring.

    Ellipse axes enclose the main component's anchors plus an adaptive margin.
    In ground modes, fit and classify in planar coordinates, not image pixels.
    IDs are frame-local. Radius is available only for the legacy image circle.
    """
    g=geometry or Geometry(np.eye(3))
    n=len(detections)
    anchors=np.array([(d.x, d.y + (.5*d.h if anchor=='bottom' else 0)) for d in detections],dtype=float).reshape(-1,2)
    base=dict(status='undetermined',reason=None,herd_center_px=None,herd_radius_px=None,
              typical_spacing_px=None,link_distance_px=None,main_group_ids=[],outside_ids=[],cows=[],
              geometry_mode=g.mode,geometry_units=g.units,geometry_diagnostics=g.diagnostics,
              anchor=anchor,boundary_shape=shape,herd_center_plane=None,herd_axes_plane=None,
              herd_angle_deg_plane=None,herd_boundary_px=None,typical_spacing=None,link_distance=None)
    for i,d in enumerate(detections):
        base['cows'].append(dict(id=i+1,class_id=d.class_id,confidence=d.confidence,
            center_px=list(d.center),anchor_px=anchors[i].tolist(),box_xywh_px=[d.x,d.y,d.w,d.h],
            distance_from_herd_px=None,position_plane=None,distance_from_herd_plane=None,
            boundary_score=None,outside=None))
    if geometry_error:
        base['reason']=geometry_error; return base
    if n<min_herd:
        base['reason']='No cattle detected' if n==0 else f'Need at least {min_herd} cattle to estimate a herd'
        return base
    try:
        points=g.to_plane(anchors)
        if not np.isfinite(points).all(): raise GeometryError('Invalid cow coordinates')
        for cow,p in zip(base['cows'],points): cow['position_plane']=p.tolist()
        distances=np.linalg.norm(points[:,None,:]-points[None,:,:],axis=-1)
        np.fill_diagonal(distances,np.inf)
        nearest=distances.min(axis=1)
        size_floor=.5*median(math.hypot(d.w,d.h) for d in detections) if g.units=='px' else 1e-6
        spacing=max(float(np.median(nearest)),size_floor,1. if g.units=='px' else 1e-6)
        link=float(link_distance if link_distance is not None else link_px if link_px is not None else link_factor*spacing)
        # Preserve the original strict majority proximity-component rule.
        # Single-link connectivity can absorb a stray joined by a sparse chain.
        groups=connected_components(points.tolist(),link)
        main=groups[0]
        base.update(typical_spacing=spacing,link_distance=link)
        if g.units=='px': base.update(typical_spacing_px=spacing,link_distance_px=link)
        if len(main)<min_herd or len(main)<=n/2:
            base['reason']='No clear majority herd; multiple or sparse groups'; return base
        core=points[main]; center=np.median(core,axis=0)
        centered=core-center
        margin=margin_factor*spacing if margin_distance is None else margin_distance
        if shape=='circle':
            R=float(radius_px) if radius_px is not None else float(np.linalg.norm(centered,axis=1).max()+margin)
            if radius_px is None: R=max(R,.35*spacing)
            axes=np.array([R,R]); basis=np.eye(2)
        else:
            cov=centered.T@centered/max(len(core),1)
            vals,basis=np.linalg.eigh(cov); order=np.argsort(vals)[::-1]
            basis=basis[:,order]; vals=vals[order]
            if basis[0,0]<0: basis[:,0]*=-1
            if np.linalg.det(basis)<0: basis[:,1]*=-1
            # Prevent a degenerate zero-width ellipse for a line of cattle.
            scale=np.sqrt(np.maximum(vals,(.35*spacing)**2))
            local=centered@basis
            multiplier=max(1.,float(np.linalg.norm(local/scale,axis=1).max()))
            axes=scale*multiplier+margin
        t=np.linspace(0,2*np.pi,180,endpoint=False)
        edge=np.column_stack((np.cos(t),np.sin(t)))*axes@basis.T+center
        projected=g.to_image(np.vstack((center,edge)))
        if np.abs(projected).max()>1e7: raise GeometryError('Boundary projection is implausibly far outside image')
        center_px=projected[0]
        base.update(herd_center_px=center_px.tolist(),herd_center_plane=center.tolist(),
            herd_axes_plane=axes.tolist(),herd_angle_deg_plane=float(math.degrees(math.atan2(basis[1,0],basis[0,0]))),
            herd_boundary_px=projected[1:].tolist(),main_group_ids=[i+1 for i in main])
        if g.units=='px' and shape=='circle': base['herd_radius_px']=float(axes[0])
        score=np.linalg.norm(((points-center)@basis)/axes,axis=1)
        for i,cow in enumerate(base['cows']):
            cow.update(distance_from_herd_px=float(np.linalg.norm(anchors[i]-center_px)),
                distance_from_herd_plane=float(np.linalg.norm(points[i]-center)),
                boundary_score=float(score[i]),outside=bool(score[i]>1.+1e-9))
            if cow['outside']: base['outside_ids'].append(cow['id'])
        base['status']='alert' if base['outside_ids'] else 'ok'
    except (GeometryError,np.linalg.LinAlgError) as exc:
        base['reason']=str(exc)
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
    """Draw the projected herd boundary, center, colored boxes, confidence and alert."""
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
        polygon=np.rint(analysis['herd_boundary_px']).astype(np.int32)
        cv2.polylines(image,[polygon],True,green,thick,cv2.LINE_AA)
        cv2.drawMarker(image, c, blue, cv2.MARKER_CROSS, max(15, thick*9), thick+1, cv2.LINE_AA)
        label('HERD CENTER', c[0]+thick*4, c[1]-thick*4, blue)
        for cow in analysis['cows']:
            if cow['outside']:
                cv2.line(image, c, pt(*cow['anchor_px']), red, thick, cv2.LINE_AA)
    for d, cow in zip(detections, analysis['cows']):
        color = red if cow['outside'] is True else green if cow['outside'] is False else gray
        x1, y1 = pt(d.x-d.w/2, d.y-d.h/2)
        x2, y2 = pt(d.x+d.w/2, d.y+d.h/2)
        cv2.rectangle(image, (max(0,x1),max(0,y1)), (min(w-1,x2),min(h-1,y2)), color, thick, cv2.LINE_AA)
        cv2.circle(image, pt(*cow['anchor_px']), max(2,thick+1), color, -1, cv2.LINE_AA)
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
    label(f"{analysis['geometry_mode']} | {analysis['boundary_shape']} | {analysis['geometry_units']}", 8, max(55, round(68*scale/0.65)), gray)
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
    # Long narrow herd: a circle includes the stray beside its short axis.
    long=[(100+40*i,100+5*(i%2)) for i in range(9)]
    side=(260,175)
    e=analyze_herd(boxes(long+[side]))
    c=analyze_herd(boxes(long+[side]),shape='circle')
    assert e['outside_ids']==[10] and c['outside_ids']==[],(e['outside_ids'],c['outside_ids'])
    assert e['herd_axes_plane'][0]>3*e['herd_axes_plane'][1]
    # Project synthetic known ground points into an oblique camera image.
    w,h=800,600; K=make_K(w,h,75.)
    normal=np.array([0.,.50,math.sqrt(.75)]); offset=15.
    yy,xx=np.mgrid[:h,:w]; rays=np.stack((xx,yy,np.ones_like(xx)),axis=-1)@np.linalg.inv(K).T
    depth=offset/(rays@normal)
    test_boxes=[Detection(0,x,y,12,12,.9) for x,y in [(250,300),(290,300),(330,300),(370,300),(410,300),(330,420)]]
    g=ground_from_depth(depth,K,test_boxes,w,h)
    assert abs(g.diagnostics['plane_offset']-offset)<.05,g.diagnostics
    assert np.allclose(g.to_image(g.to_plane([d.center for d in test_boxes])),[d.center for d in test_boxes])
    result=analyze_herd(test_boxes,geometry=g)
    assert result['outside_ids']==[6],result
    assert len(result['herd_boundary_px'])==180
    # Sloping plane recovery with noisy and invalid background data.
    rng=np.random.default_rng(5); noisy=depth*(1+rng.normal(0,.003,depth.shape)); noisy[::11,::3]=np.nan
    g2=ground_from_depth(noisy,K,test_boxes,w,h)
    assert abs(g2.diagnostics['plane_offset']-offset)<.20
    # A bad plane must not produce an OK alert status.
    try: ground_from_depth(np.full_like(depth,np.nan),K,test_boxes,w,h)
    except GeometryError: pass
    else: raise AssertionError('Invalid depth not rejected')
    assert analyze_herd(test_boxes,geometry_error='bad depth')['status']=='undetermined'
    print('Self-test passed: original cases, narrow ellipse vs circle, oblique depth, noisy depth, and invalid geometry.')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-dir', type=Path, default=Path('results/herd_input'), help='YOLO prediction run folder')
    p.add_argument('--original-dir', type=Path, help='Optional clean original images folder; matches by filename stem')
    p.add_argument('--out-dir', type=Path, default=Path('results/herd_analysis'), help='New or empty output directory')
    p.add_argument('--cow-class', type=int, help='Class ID to keep (e.g. 0 custom model, 19 COCO). Default: all saved boxes.')
    p.add_argument('--min-confidence', type=float, default=0.0, help='Ignore detections below this confidence (default keeps all saved detections)')
    p.add_argument('--link-factor', type=float, default=1.8, help='Proximity link distance in units of typical spacing')
    p.add_argument('--margin-factor', type=float, default=0.5, help='Extra boundary margin in units of typical spacing')
    p.add_argument('--min-herd', type=int, default=3, help='Minimum size of main herd (at least 2)')
    p.add_argument('--link-px', type=float, help='Optional fixed proximity link distance in pixels')
    p.add_argument('--radius-px', type=float, help='Optional fixed herd circle radius in pixels')
    p.add_argument('--shape', choices=['ellipse','circle'], default='ellipse')
    p.add_argument('--geometry', choices=['image','depth-anything','moge2','depth-map','homography'], default='image')
    p.add_argument('--anchor', choices=['center','bottom'], default='center', help='Cow anchor; center for overhead, bottom for oblique/side views if hooves visible')
    p.add_argument('--device', choices=['cpu','cuda'], default='cpu')
    p.add_argument('--model-id', help='Override checkpoint; must be compatible metric optical-axis depth model')
    p.add_argument('--fov-x', type=float, help='Actual horizontal field of view in degrees, for the input image including any crop')
    p.add_argument('--intrinsics', type=Path, help='JSON 3x3 pixel-space camera K matrix, for input image dimensions')
    p.add_argument('--homography', type=Path, help='JSON 3x3 pixel-to-ground matrix (meters) for a fixed calibrated viewpoint')
    p.add_argument('--depth-dir', type=Path, help='External metric optical-axis depth arrays: STEM_depth.npy or STEM.npy; aligned to input')
    p.add_argument('--depth-resolution', type=int, default=3, help='MoGe resolution level 0-9 (CPU default 3)')
    p.add_argument('--depth-max-side', type=int, default=768, help='MoGe maximum input side')
    p.add_argument('--plane-tolerance-ratio',type=float,default=.015,help='RANSAC tolerance / median optical depth')
    p.add_argument('--plane-min-inliers',type=float,default=.60,help='Minimum fraction of background depth samples on the plane')
    p.add_argument('--link-distance',type=float,help='Fixed proximity in analysis-plane units (px in image mode, estimated meters in depth mode)')
    p.add_argument('--margin-distance',type=float,help='Fixed boundary margin in analysis-plane units')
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
    if (args.fov_x is not None and not 1<args.fov_x<179) or not 0<=args.depth_resolution<=9 or args.depth_max_side<64:
        p.error('Invalid FOV or depth resolution')
    if not 0<args.plane_tolerance_ratio<.2 or not .5<=args.plane_min_inliers<=1:
        p.error('Invalid plane thresholds')
    if args.link_distance is not None and (not math.isfinite(args.link_distance) or args.link_distance<=0):
        p.error('Invalid --link-distance')
    if args.margin_distance is not None and (not math.isfinite(args.margin_distance) or args.margin_distance<0):
        p.error('Invalid --margin-distance')
    if args.geometry!='image' and (args.link_px is not None or args.radius_px is not None):
        p.error('Pixel thresholds are only for --geometry image; use --link-distance in ground modes')
    if args.radius_px is not None: args.shape='circle'  # preserve original option behavior
    if args.link_px is not None and args.link_distance is not None: p.error('Choose only one link distance')
    if args.geometry in ('depth-anything','depth-map') and args.fov_x is None and args.intrinsics is None:
        p.error('This depth source requires --fov-x or --intrinsics; MoGe2 can estimate intrinsics')
    if args.geometry in ('depth-anything','moge2','depth-map') and args.original_dir is None:
        p.error('Depth estimation requires --original-dir with clean, matching images')
    if args.geometry=='depth-map' and (args.depth_dir is None or not args.depth_dir.is_dir()):
        p.error('Provide a valid --depth-dir')
    if args.geometry=='homography' and args.homography is None:
        p.error('Provide --homography for calibrated mode')
    def load_matrix(path):
        if path is None: return None
        mat=np.asarray(json.loads(path.read_text(encoding='utf-8-sig')),dtype=float)
        if mat.shape!=(3,3) or not np.isfinite(mat).all() or np.linalg.matrix_rank(mat)<3:
            raise ValueError(f'Expected a finite nonsingular 3x3 matrix in {path}')
        return mat
    try:
        K=load_matrix(args.intrinsics)
        if K is not None and (K[0,0]<=0 or K[1,1]<=0 or not np.allclose(K[2],[0,0,1])):
            raise ValueError('Invalid camera intrinsic matrix')
        H=load_matrix(args.homography)
        estimator=DepthEstimator(args)
    except (ValueError,OSError,RuntimeError,ImportError) as exc:
        p.error(str(exc))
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
            clean=False
            if original is not None:
                raw = read_image(original)
                if raw.shape[:2] == (h,w):
                    image = raw
                    clean=True
                else:
                    print(f'WARNING {path.name}: original size mismatch; drawing on the saved prediction image.')
            elif args.original_dir:
                print(f'WARNING {path.name}: no matching original; drawing on the saved prediction image.')
            label_path = labels / (path.stem + '.txt')
            missing = not label_path.is_file()
            dets = [] if missing else read_predictions(label_path, w,h,args.cow_class,args.min_confidence)
            g=Geometry(np.eye(3),args.geometry,'px' if args.geometry=='image' else 'm' if args.geometry=='homography' else 'estimated_m')
            geom_error=None
            if args.geometry=='homography': g=Geometry(H,'homography','m',dict(image_to_plane=H.tolist()))
            elif args.geometry!='image' and len(dets)>=args.min_herd:
                try:
                    if not clean: raise GeometryError('No clean matching original image for depth estimation')
                    depth,cam=estimator.infer(image,path.stem,K)
                    g=ground_from_depth(depth,cam,dets,w,h,args.plane_tolerance_ratio,args.plane_min_inliers,args.geometry)
                except (ValueError,RuntimeError,OSError,cv2.error,np.linalg.LinAlgError) as exc:
                    geom_error=f'Ground geometry unavailable: {exc}'
            result = analyze_herd(dets,args.link_factor,args.margin_factor,args.min_herd,args.link_px,args.radius_px,
                                  geometry=g,shape=args.shape,anchor=args.anchor,link_distance=args.link_distance,
                                  margin_distance=args.margin_distance,geometry_error=geom_error)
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
                             boundary_shape=result['boundary_shape'],herd_boundary_px=result['herd_boundary_px'],
                             herd_axes_plane=result['herd_axes_plane'],herd_center_plane=result['herd_center_plane'],
                             herd_angle_deg_plane=result['herd_angle_deg_plane'],geometry_mode=result['geometry_mode'],
                             geometry_units=result['geometry_units'],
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
                    margin_factor=args.margin_factor,min_herd=args.min_herd, link_px=args.link_px,radius_px=args.radius_px,
                    shape=args.shape,geometry=args.geometry,anchor=args.anchor,link_distance=args.link_distance,
                    margin_distance=args.margin_distance,device=args.device,model_id=args.model_id,
                    fov_x=args.fov_x,plane_tolerance_ratio=args.plane_tolerance_ratio,plane_min_inliers=args.plane_min_inliers)
    write_json(args.out_dir / 'report.json', dict(summary=summary,settings=settings,images=records))
    write_json(args.out_dir / 'alerts.json', alert_records)
    print(f'\nFinished: {summary}\nResults and alert JSON: {args.out_dir.resolve()}')
    return 1 if errors else 0


if __name__ == '__main__':
    sys.exit(main())
