"""Independent CPU cattle mobility screening. Research only; not a diagnosis.
See README.md for use, model sources, and known limitations.
"""
from __future__ import annotations
import argparse, csv, json, math, os, subprocess, sys, time
from collections import defaultdict, deque, Counter
from datetime import datetime
from pathlib import Path
from uuid import uuid4
import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent if HERE.name == 'cattle_health' else HERE
MODELS = {
    'rtmpose': ('https://download.openmmlab.com/mmpose/v1/projects/rtmposev1/onnx_sdk/rtmpose-m_simcc-ap10k_pt-aic-coco_210e-256x256-7a041aa1_20230206.zip', (256,256)),
    'vitpose': ('https://huggingface.co/JunkyByte/easy_ViTPose/resolve/main/onnx/apt36k/vitpose-s-apt36k.onnx', (192,256)),
}
KEYS = ['left_eye','right_eye','nose','neck','tail_root','left_shoulder','left_front_joint','left_front_hoof','right_shoulder','right_front_joint','right_front_hoof','left_hip','left_hind_joint','left_hind_hoof','right_hip','right_hind_joint','right_hind_hoof']
EDGES = [(0,2),(1,2),(2,3),(3,4),(3,5),(5,6),(6,7),(3,8),(8,9),(9,10),(4,11),(11,12),(12,13),(4,14),(14,15),(15,16)]
HOOFS = [7,10,13,16]
COLORS = {'possible_mobility_issue':(0,70,245), 'no_flag_in_observed_gait':(50,180,55), 'insufficient_evidence':(135,135,135)}
FEATURES = ['front_asymmetry','hind_asymmetry','head_bob_range','front_timing_cv','hind_timing_cv']

def load_json(p):
    return json.loads(Path(p).read_text(encoding='utf-8-sig'))

def dump(p, data):
    Path(p).write_text(json.dumps(data,indent=2,allow_nan=False),encoding='utf-8')

def read_image(p):
    im=cv2.imdecode(np.fromfile(str(p),dtype=np.uint8),cv2.IMREAD_COLOR)
    if im is None: raise ValueError(f'Cannot read {p}')
    return im

def save_image(p, im):
    ok, data=cv2.imencode('.jpg',im,[cv2.IMWRITE_JPEG_QUALITY,91])
    if not ok: raise RuntimeError('JPEG encoding failed')
    data.tofile(str(p))

def model_file(kind, folder):
    import urllib.request, zipfile, shutil
    url,_=MODELS[kind]; folder.mkdir(parents=True,exist_ok=True)
    target=folder/f'{kind}_animal.onnx'
    if target.is_file() and target.stat().st_size>1024: return target
    temp=folder/(kind+'.download'); partial=folder/(kind+'.onnx.part')
    print(f'Downloading published {kind} animal pose model: {url}',flush=True)
    try:
        with urllib.request.urlopen(url,timeout=90) as src, temp.open('wb') as dst:
            shutil.copyfileobj(src,dst)
        if url.endswith('.zip'):
            with zipfile.ZipFile(temp) as z:
                names=[n for n in z.namelist() if n.lower().endswith('.onnx')]
                if len(names)>1:
                    e=[n for n in names if Path(n).name=='end2end.onnx']; names=e or names
                if len(names)!=1: raise ValueError(f'Unexpected archive ONNX files: {names}')
                with z.open(names[0]) as src, partial.open('wb') as dst: shutil.copyfileobj(src,dst)
        else: temp.replace(partial)
        partial.replace(target)
    finally:
        temp.unlink(missing_ok=True); partial.unlink(missing_ok=True)
    return target

class Pose:
    def __init__(self,args):
        # Keep inference CPU-only. rtmlib provides the model-specific preprocessing and decoder.
        try:
            from rtmlib import RTMPose, ViTPose
        except ImportError as e:
            raise RuntimeError('Install rtmlib and onnxruntime: python -m pip install -r requirements.txt') from e
        kind=args.pose; path=args.pose_weights or model_file(kind,args.models_dir)
        if not Path(path).is_file(): raise FileNotFoundError(path)
        cls=RTMPose if kind=='rtmpose' else ViTPose
        self.model=cls(str(path),model_input_size=MODELS[kind][1],backend='onnxruntime',device='cpu',to_openpose=False)
    def __call__(self,image,boxes):
        if not boxes: return []
        points,scores=self.model(image,bboxes=[list(map(float,b)) for b in boxes])
        points=np.asarray(points); scores=np.asarray(scores)
        if points.shape!=(len(boxes),17,2) or scores.shape!=(len(boxes),17):
            raise ValueError(f'Expected AP-10K-compatible 17-point output, got {points.shape}, {scores.shape}')
        return list(zip(points,scores))

def bbox_xyxy(xywh,w,h):
    x,y,bw,bh=map(float,xywh)
    if not all(map(math.isfinite,(x,y,bw,bh))) or bw<=0 or bh<=0: raise ValueError('Bad box')
    return [max(0.,x-bw/2),max(0.,y-bh/2),min(float(w-1),x+bw/2),min(float(h-1),y+bh/2)]

def find_saved(run,explicit=None):
    manifest=load_json(run/'frames.json'); entries=manifest['frames']
    if not entries: raise ValueError('Empty frame manifest')
    times=[float(e['time_seconds']) for e in entries]
    if not all(map(math.isfinite,times)) or any(b<=a for a,b in zip(times,times[1:])): raise ValueError('Nonmonotonic frame times')
    paths=[explicit] if explicit else sorted(run.glob('filtered_yolo_*/filter_report.json'),key=lambda p:p.stat().st_mtime,reverse=True)
    if not explicit: paths+=sorted(run.glob('drive_herd*/filter_report.json'),key=lambda p:p.stat().st_mtime,reverse=True)
    for p in paths:
        try:
            records=load_json(p)['frames']
            if len(records)!=len(entries) or any(a['image']!=b['image'] or abs(float(a['time_seconds'])-float(b['time_seconds']))>1e-5 for a,b in zip(records,entries)): raise ValueError('Track report does not match manifest')
            if any(not (run/'frames'/e['image']).is_file() for e in entries): raise ValueError('Missing clean original frames')
            return records,p
        except (OSError,ValueError,KeyError,TypeError) as e:
            print(f'Skipping {p}: {e}',file=sys.stderr)
    raise RuntimeError(f'No matching filter_report.json in {run}; run the existing herd pipeline with filtering first, or use --video.')

def saved_source(run, records, args):
    # Target evenly spaced samples rather than dropping every other frame when 10 FPS -> 8 FPS.
    next_sample=args.start
    for rec in records:
        t=float(rec['time_seconds'])
        if t<args.start or (args.duration and t>=args.start+args.duration): continue
        if t < next_sample-1e-6: continue
        next_sample += (math.floor(max(0., t-next_sample)*args.fps+1e-6)+1)/args.fps
        im=read_image(run/'frames'/rec['image']); h,w=im.shape[:2]; boxes=[]
        for i,ob in enumerate(rec['detections']):
            if not ob.get('accepted'): continue
            tid=ob.get('track_id'); key=f'T{tid}' if tid is not None else f'frame:{rec["image"]}:{i}'
            boxes.append((key,bbox_xyxy(ob['box_xywh_px'],w,h),ob.get('confidence')))
        yield t,im,boxes,rec['image']

def video_source(args):
    try: from ultralytics import YOLO
    except ImportError as e: raise RuntimeError('Video mode requires your existing ultralytics installation.') from e
    path=args.detector or ROOT/'backend'/'models'/'best.pt'
    if args.coco: path='yolo11n.pt'
    else:
        if not path.is_file() and args.detector is None: path=ROOT/'best.pt'
        if not path.is_file():
            if args.detector is not None: raise FileNotFoundError(path)
            print('Custom detector not found; using Ultralytics COCO YOLO11n (downloads on first use).',flush=True); path='yolo11n.pt'
    model=YOLO(str(path)); names=model.names
    if args.cow_class is not None: cls=args.cow_class
    elif len(names)==1: cls=next(iter(names)) if isinstance(names,dict) else 0
    else:
        matches=[i for i,v in (names.items() if isinstance(names,dict) else enumerate(names)) if str(v).lower() in ('cow','cattle')]
        if len(matches)!=1: raise ValueError('Specify --cow-class for this detector')
        cls=matches[0]
    cap=cv2.VideoCapture(str(args.video))
    try:
        fps=float(cap.get(cv2.CAP_PROP_FPS))
        if not cap.isOpened() or not math.isfinite(fps) or fps<=0: raise ValueError('Cannot open video or invalid FPS')
        actual=min(fps,args.fps); start_index=round(args.start*fps); cap.set(cv2.CAP_PROP_POS_FRAMES,start_index)
        i=start_index; k=0; next_i=start_index
        while True:
            ok,im=cap.read()
            if not ok: break
            t=i/fps
            if args.duration and t>=args.start+args.duration: break
            if i>=next_i:
                result=model.track(im,persist=True,tracker='bytetrack.yaml',device='cpu',imgsz=args.imgsz,classes=[cls],conf=args.det_conf,verbose=False)[0]
                b=result.boxes; boxes=[]
                if b is not None and len(b):
                    coords=b.xyxy.cpu().numpy(); conf=b.conf.cpu().numpy(); ids=b.id
                    ids=ids.int().cpu().tolist() if ids is not None else [None]*len(b)
                    boxes=[(f'T{tid}' if tid is not None else f'frame:{i}:{j}',box.tolist(),float(c)) for j,(tid,box,c) in enumerate(zip(ids,coords,conf))]
                yield t,im,boxes,f'frame_{i:08d}.jpg'
                k+=1; next_i=max(i+1,start_index+round(k*fps/actual))
            i+=1
    finally: cap.release()

def image_source(args):
    paths=[args.image] if args.image.is_file() else sorted(p for p in args.image.iterdir() if p.suffix.lower() in ('.jpg','.jpeg','.png','.webp','.bmp'))
    # Single-cow cropped photos; no ID association or temporal conclusions.
    for i,p in enumerate(paths):
        im=read_image(p); h,w=im.shape[:2]
        yield float(i),im,[(f'photo:{i+1}',[0,0,w-1,h-1],None)],p.name

def features_frame(points,scores,box,args):
    p=np.asarray(points,float); s=np.asarray(scores,float)
    valid=np.isfinite(p).all(axis=1)&np.isfinite(s)&(s>=args.kpt_conf)
    x1,y1,x2,y2=box; w=x2-x1; h=y2-y1
    valid &= (p[:,0]>=x1-.12*w)&(p[:,0]<=x2+.12*w)&(p[:,1]>=y1-.12*h)&(p[:,1]<=y2+.12*h)
    out={'visible_keypoints':int(valid.sum()),'side_view_candidate':False,'head':None,'limbs':[None]*4}
    if not valid[[3,4]].all(): return out,valid
    neck,tail=p[3],p[4]; delta=neck-tail; length=np.linalg.norm(delta)
    if length<max(18.,.32*w) or w<args.min_box or h<args.min_box*.40: return out,valid
    axis=delta/length; down=np.array([-axis[1],axis[0]])
    if down[1]<0: down=-down
    norm=(p-tail)/length
    # View proxy: torso horizontal, at least 2 visible hooves substantially below torso.
    below=[float(norm[j]@down) for j in HOOFS if valid[j]]
    candidate=abs(axis[0])>=.72 and w/h>=.85 and sum(v>.13 for v in below)>=2
    out['side_view_candidate']=bool(candidate)
    if args.view=='overhead' or not candidate: return out,valid
    if valid[2]: out['head']=float((norm[2]-norm[3])@down)
    for k,(joint,hoof) in enumerate(zip([5,8,11,14],HOOFS)):
        if valid[joint] and valid[hoof]: out['limbs'][k]=float((norm[hoof]-norm[joint])@axis)
    return out,valid

def robust_range(x): return float(np.percentile(x,90)-np.percentile(x,10))

def peak_cv(t,x):
    # An exploratory cycle-timing proxy, not a hoof-contact detector.
    if len(x)<12: return None
    from scipy.signal import find_peaks
    dt=float(np.median(np.diff(t)))
    if dt<=0 or np.max(np.diff(t))>2.2*dt: return None
    grid=np.arange(t[0],t[-1]+dt*.1,dt); values=np.interp(grid,t,x)
    peaks,_=find_peaks(values,prominence=max(.025,.22*robust_range(values)),distance=max(1,round(.35/dt)))
    if len(peaks)<4: return None
    gaps=np.diff(grid[peaks]); return float(np.std(gaps)/np.mean(gaps))

def summarize(history,args):
    out=dict(status='insufficient_evidence',reason='Need sustained, visible side-view walking',flags=[],features={k:None for k in FEATURES},samples=len(history),window_seconds=0.,view_fraction=0.,movement_proxy=None)
    if not history: return out
    t=np.array([r[0] for r in history]); fs=[r[1] for r in history]; out['window_seconds']=float(t[-1]-t[0]); out['view_fraction']=float(np.mean([r['side_view_candidate'] for r in fs]))
    if args.view=='overhead': out['reason']='Overhead view: gait screening disabled'; return out
    if len(t)<max(8,math.ceil(args.min_seconds*args.fps*.55)) or t[-1]-t[0]<args.min_seconds or np.max(np.diff(t))>max(.55,2.5/args.fps) or out['view_fraction']<.70: return out
    limbs=np.array([[np.nan if x is None else x for x in f['limbs']] for f in fs]); head=np.array([np.nan if f['head'] is None else f['head'] for f in fs]); movements=[]; flags=[]; valid_pairs=0
    for pair,name in [((0,1),'front'),((2,3),'hind')]:
        a,b=pair; good=np.isfinite(limbs[:,a])&np.isfinite(limbs[:,b])
        if good.mean()<.70 or good.sum()<8: continue
        va,vb=limbs[good,a],limbs[good,b]; ra,rb=robust_range(va),robust_range(vb)
        movements.append(max(ra,rb))
        # Both legs nearly static = not evidence of walking.
        if max(ra,rb)<args.min_motion: continue
        valid_pairs+=1
        asym=abs(ra-rb)/max(ra,rb,1e-6); out['features'][name+'_asymmetry']=float(asym)
        if asym>=args.asym_threshold: flags.append(name+'_limb_excursion_asymmetry')
        cvs=[v for v in (peak_cv(t[good],va),peak_cv(t[good],vb)) if v is not None]
        if cvs: out['features'][name+'_timing_cv']=float(max(cvs))
        if cvs and max(cvs)>=args.timing_threshold: flags.append(name+'_cycle_timing_variation')
    out['movement_proxy']=max(movements) if movements else None
    good=np.isfinite(head)
    if good.mean()>=.70 and good.sum()>=8 and valid_pairs:
        r=robust_range(head[good]); out['features']['head_bob_range']=r
        if r>=args.head_threshold: flags.append('large_head_motion')
    if not valid_pairs:
        out['reason']='No reliable paired-leg motion; resting, grazing, occlusion, or inadequate view'; return out
    # Require at least one limb signal to flag mobility; head motion alone can be grazing.
    out['flags']=flags
    if any('limb' in f or 'timing' in f for f in flags):
        out['status']='possible_mobility_issue'; out['reason']='Exploratory gait threshold exceeded; inspect video and seek veterinary confirmation'
    elif valid_pairs==2:
        out['status']='no_flag_in_observed_gait'; out['reason']='No limb threshold exceeded in this observable window; not proof of health'
    else: out['reason']='Only one leg pair measurable; no all-limb assessment'
    return out

def draw(im,box,key,pose,valid,res):
    color=COLORS[res['status']]; x1,y1,x2,y2=map(lambda x:int(round(x)),box)
    cv2.rectangle(im,(x1,y1),(x2,y2),color,2)
    if pose is not None:
        p,_=pose
        for a,b in EDGES:
            if valid[a] and valid[b]: cv2.line(im,tuple(np.rint(p[a]).astype(int)),tuple(np.rint(p[b]).astype(int)),(225,205,40),2,cv2.LINE_AA)
        for pt,ok in zip(p,valid):
            if ok: cv2.circle(im,tuple(np.rint(pt).astype(int)),3,(20,220,255),-1,cv2.LINE_AA)
    label={'possible_mobility_issue':'REVIEW GAIT','no_flag_in_observed_gait':'NO GAIT FLAG','insufficient_evidence':'NEEDS VIEW'}[res['status']]
    txt=f'{key} {label}'; yy=max(20,y1-5); cv2.putText(im,txt,(max(0,x1),yy),cv2.FONT_HERSHEY_SIMPLEX,.55,(0,0,0),4,cv2.LINE_AA); cv2.putText(im,txt,(max(0,x1),yy),cv2.FONT_HERSHEY_SIMPLEX,.55,color,2,cv2.LINE_AA)

def run(args, source, estimator, out, source_info):
    out.mkdir(parents=True,exist_ok=False); (out/'frames').mkdir(); (out/'evidence').mkdir()
    source_frames_dir=out/'.source_frames'
    if args.save_frames: source_frames_dir.mkdir()
    histories=defaultdict(deque); last_seen={}; track_stats=defaultdict(lambda:Counter()); best={}; count=0; inferences=0; writer=None; start=time.perf_counter(); last_status={}; all_keys=set()
    frame_log=(out/'frames.jsonl').open('w',encoding='utf-8')
    try:
        for t,im,boxes,name in source:
            if args.max_frames and count>=args.max_frames: break
            h,w=im.shape[:2]; drawn=im.copy(); valid_boxes=[]; selected=[]
            for key,box,conf in boxes:
                box=[max(0,min(w-1,box[0])),max(0,min(h-1,box[1])),max(0,min(w-1,box[2])),max(0,min(h-1,box[3]))]
                if box[2]>box[0] and box[3]>box[1]: valid_boxes.append((key,box,conf))
            # Prefer oldest unprocessed IDs, then larger animals. Default no cap; cap is explicitly a CPU tradeoff.
            eligible=[i for i,(_,b,_) in enumerate(valid_boxes) if b[2]-b[0]>=args.min_box and b[3]-b[1]>=args.min_box*.40]
            if args.max_cows: eligible=sorted(eligible,key=lambda i:(last_seen.get(valid_boxes[i][0],-math.inf),-(valid_boxes[i][1][2]-valid_boxes[i][1][0])))[:args.max_cows]
            poses=estimator(im,[valid_boxes[i][1] for i in eligible]) if eligible else []
            inferences+=len(poses); by_index=dict(zip(eligible,poses)); cows=[]
            for i,(key,box,conf) in enumerate(valid_boxes):
                all_keys.add(key); pose=by_index.get(i); valid=None; f=None
                if pose is not None:
                    last_seen[key]=t; f,valid=features_frame(*pose,box,args); hist=histories[key]; hist.append((t,f))
                    while hist and hist[0][0]<t-args.window: hist.popleft()
                    res=summarize(hist,args)
                else:
                    res=summarize([],args); res['reason']='Cow too small or skipped by CPU limit'
                if not key.startswith('T') or args.image:
                    res['status']='insufficient_evidence'; res['reason']='No persistent video track; single images cannot assess gait'; res['flags']=[]
                track_stats[key][res['status']]+=1
                if res['status']=='possible_mobility_issue' and last_status.get(key)!=res['status']:
                    # Save a flagged crop with skeleton and the matching time in the report.
                    selected.append((key,box,res))
                last_status[key]=res['status']; draw(drawn,box,key,pose,valid,res)
                row=dict(track_id=key,box_xyxy_px=box,detection_confidence=conf,**res)
                if f is not None: row['pose_quality']=f['visible_keypoints']
                if pose is not None:
                    row['keypoints']={n:([float(pose[0][j,0]),float(pose[0][j,1]),float(pose[1][j])] if valid[j] else None) for j,n in enumerate(KEYS)}
                cows.append(row)
                if res['status']!='insufficient_evidence' or (key not in best):
                    old=best.get(key); rank={'possible_mobility_issue':2,'no_flag_in_observed_gait':1,'insufficient_evidence':0}
                    if old is None or rank[res['status']]>rank[old['status']] or (rank[res['status']]==rank[old['status']] and res['window_seconds']>old['window_seconds']): best[key]=dict(time_seconds=t,**res)
            cv2.putText(drawn,f'HEALTH SCREEN | {t:.2f}s | research only',(12,24),cv2.FONT_HERSHEY_SIMPLEX,.65,(255,255,255),2,cv2.LINE_AA)
            for key,box,res in selected:
                x1,y1,x2,y2=map(int,box); pad=15; crop=drawn[max(0,y1-pad):min(h,y2+pad+1),max(0,x1-pad):min(w,x2+pad+1)]
                if crop.size: save_image(out/'evidence'/f'{key}_{count:06d}.jpg',crop)
            if writer is None:
                writer=cv2.VideoWriter(str(out/'annotated.mp4'),cv2.VideoWriter_fourcc(*'mp4v'),args.fps,(w,h))
                if not writer.isOpened(): raise RuntimeError('Cannot create MP4 output')
                video_size=(w,h)
            writer.write(drawn if (w,h)==video_size else cv2.resize(drawn,video_size))
            if args.save_frames: save_image(source_frames_dir/f'{count:06d}.jpg',im)
            frame_log.write(json.dumps(dict(image=name,time_seconds=t,width=w,height=h,cows=cows),allow_nan=False)+'\n')
            count+=1
            if count%10==0: print(f'{count} frames, {inferences} poses, {time.perf_counter()-start:.1f}s',flush=True)
            # Bound rolling history memory when cows leave the scene.
            for key in list(histories):
                if t-last_seen.get(key,t)>args.window*2: del histories[key]
    finally:
        frame_log.close()
        if writer is not None: writer.release()
    if not count: raise RuntimeError('No frames selected; check --start / --duration and source')
    candidates=[dict(track_id=key,counts=dict(track_stats[key]),**best[key]) for key in sorted(all_keys) if key in best]
    # This health-check page is for one cow. Keep the track with the strongest
    # usable temporal evidence instead of presenting one-frame duplicate boxes
    # as additional animals.
    tracks=[max(candidates,key=lambda tr:(tr['status']!='insufficient_evidence',tr['samples'],tr['window_seconds']))] if candidates else []
    if args.save_frames:
        selected_ids={track['track_id'] for track in tracks}
        with (out/'frames.jsonl').open(encoding='utf-8') as source_log:
            frame_rows=[json.loads(line) for line in source_log]
        video_writer=cv2.VideoWriter(str(out/'annotated.mp4'),cv2.VideoWriter_fourcc(*'mp4v'),args.fps,video_size)
        if not video_writer.isOpened(): video_writer=None
        for index,row in enumerate(frame_rows):
            image=read_image(source_frames_dir/f'{index:06d}.jpg')
            for cow in row['cows']:
                if cow['track_id'] not in selected_ids: continue
                points=np.zeros((17,2),dtype=float); scores=np.zeros(17,dtype=float); valid=np.zeros(17,dtype=bool)
                for point_index,key in enumerate(KEYS):
                    value=cow.get('keypoints',{}).get(key)
                    if value is not None:
                        points[point_index]=value[:2]; scores[point_index]=value[2]; valid[point_index]=True
                draw(image,cow['box_xyxy_px'],cow['track_id'],(points,scores),valid,cow)
            cv2.putText(image,f'HEALTH SCREEN | {row["time_seconds"]:.2f}s | research only',(12,24),cv2.FONT_HERSHEY_SIMPLEX,.65,(255,255,255),2,cv2.LINE_AA)
            save_image(out/'frames'/f'{index:06d}.jpg',image)
            if video_writer is not None:
                video_writer.write(image if image.shape[1::-1]==video_size else cv2.resize(image,video_size))
            (source_frames_dir/f'{index:06d}.jpg').unlink(missing_ok=True)
        if video_writer is not None: video_writer.release()
        source_frames_dir.rmdir()
    report=dict(source=source_info,method='pretrained animal pose + unvalidated gait heuristics',pose_model=args.pose,frames=count,pose_inferences=inferences,elapsed_seconds=round(time.perf_counter()-start,2),settings={k:getattr(args,k) for k in ['fps','view','kpt_conf','min_box','window','min_seconds','asym_threshold','head_threshold','timing_threshold','min_motion','max_cows']},tracks=tracks,limitations='Not a diagnosis. Pose confidence is not disease probability. No spine curvature, lesion or infection classification. MP4 uses nominal requested FPS; use JSON timestamps for precise time.')
    dump(out/'health_report.json',report)
    with (out/'cow_summary.csv').open('w',encoding='utf-8-sig',newline='') as f:
        cols=['track_id','status','reason','time_seconds','window_seconds','samples','view_fraction','movement_proxy','flags',*FEATURES]; writer_csv=csv.DictWriter(f,fieldnames=cols); writer_csv.writeheader()
        for tr in tracks: writer_csv.writerow({**{k:tr.get(k) for k in cols if k not in FEATURES and k!='flags'},'flags':';'.join(tr['flags']),**tr['features']})
    print(f'Finished: {count} frames, {len(tracks)} IDs, {inferences} pose calls. Results: {out}',flush=True)
    return report

def self_test(args):
    # Inject known landmark trajectories, NOT real model predictions.
    from tempfile import TemporaryDirectory
    def skeleton(t,lame=False):
        p=np.array([[242,85],[244,85],[269,110],[210,95],[80,95],[206,125],[206,156],[206,190],[204,125],[204,156],[204,190],[82,123],[82,154],[82,190],[86,123],[86,154],[86,190]],float)
        for j,(hoof,a) in enumerate(zip(HOOFS,[18,3 if lame else 18,15,15])): p[hoof,0]+=a*math.sin(2*math.pi*t+(j%2)*math.pi)
        return p,np.ones(17)*.9
    a=args; a.fps=8; a.view='side'; a.window=5.; a.min_seconds=3.; a.min_box=65; a.min_motion=.10
    box=[55,60,290,205]
    for lame,expected in [(False,'no_flag_in_observed_gait'),(True,'possible_mobility_issue')]:
        hist=[(t,features_frame(*skeleton(t,lame),box,a)[0]) for t in np.arange(0,4.01,.125)]
        got=summarize(hist,a); assert got['status']==expected,got
    a.view='overhead'; assert summarize(hist,a)['status']=='insufficient_evidence'; a.view='side'
    still=[(t,features_frame(*skeleton(0),box,a)[0]) for t in np.arange(0,4.01,.125)]; assert summarize(still,a)['status']=='insufficient_evidence'
    a.image=None; a.save_frames=True; a.max_frames=0; a.max_cows=0
    with TemporaryDirectory() as tmp:
        root=Path(tmp); run_dir=root/'video_test'; (run_dir/'frames').mkdir(parents=True); filtered=run_dir/'filtered_yolo_test'; filtered.mkdir()
        records=[]; entries=[]
        for i,t in enumerate(np.arange(0,4.01,.125)):
            name=f'frame_{i:08d}.jpg'; save_image(run_dir/'frames'/name,np.zeros((250,340,3),np.uint8)); entries.append({'image':name,'time_seconds':float(t)})
            records.append({**entries[-1],'detections':[{'accepted':True,'track_id':7,'box_xywh_px':[172.5,132.5,235,145],'confidence':.9},{'accepted':False,'track_id':8,'box_xywh_px':[100,100,30,20],'confidence':.1}]})
        dump(run_dir/'frames.json',{'frames':entries}); dump(filtered/'filter_report.json',{'frames':records})
        records,report_path=find_saved(run_dir)
        state={'i':0}
        def fake(im,boxes):
            t=state['i']*.125; state['i']+=1; return [skeleton(t,True) for _ in boxes]
        report=run(a,saved_source(run_dir,records,a),fake,root/'out',{'test':True}); assert report['tracks'][0]['track_id']=='T7'; assert report['tracks'][0]['status']=='possible_mobility_issue'; assert len(report['tracks'])==1
        for p in ('annotated.mp4','health_report.json','cow_summary.csv','frames.jsonl'): assert (root/'out'/p).stat().st_size>0
    print('PASS: synthetic normal/asymmetric/static/overhead gait, saved-report ID adapter, annotations, video, CSV and JSON. No real-model inference tested.')

def main():
    p=argparse.ArgumentParser(description=__doc__); src=p.add_mutually_exclusive_group(); src.add_argument('--video',type=Path); src.add_argument('--image',type=Path,help='One cropped cow image or directory of such images (pose only)'); src.add_argument('--reuse-latest',action='store_true'); src.add_argument('--reuse-run',type=Path); src.add_argument('--self-test',action='store_true')
    p.add_argument('--results',type=Path,default=ROOT/'results'); p.add_argument('--filter-report',type=Path); p.add_argument('--out-dir',type=Path); p.add_argument('--models-dir',type=Path,default=HERE/'models'); p.add_argument('--pose',choices=MODELS,default='rtmpose'); p.add_argument('--pose-weights',type=Path); p.add_argument('--detector',type=Path); p.add_argument('--cow-class',type=int); p.add_argument('--imgsz',type=int,default=640); p.add_argument('--det-conf',type=float,default=.30)
    p.add_argument('--coco',action='store_true',help='Use COCO YOLO11n rather than the existing drone detector in video mode')
    p.add_argument('--fps',type=float,default=8); p.add_argument('--start',type=float,default=0); p.add_argument('--duration',type=float,default=0); p.add_argument('--max-frames',type=int,default=0); p.add_argument('--max-cows',type=int,default=0,help='Optional per-frame pose cap; may reduce track coverage'); p.add_argument('--threads',type=int,default=4); p.add_argument('--view',choices=['auto','side','overhead'],default='auto'); p.add_argument('--kpt-conf',type=float,default=.35); p.add_argument('--min-box',type=int,default=100); p.add_argument('--window',type=float,default=6.); p.add_argument('--min-seconds',type=float,default=3.); p.add_argument('--min-motion',type=float,default=.12); p.add_argument('--asym-threshold',type=float,default=.45); p.add_argument('--head-threshold',type=float,default=.16); p.add_argument('--timing-threshold',type=float,default=.35); p.add_argument('--save-frames',action='store_true'); p.add_argument('--no-open',action='store_true'); a=p.parse_args()
    vals=[a.fps,a.start,a.duration,a.kpt_conf,a.det_conf,a.window,a.min_seconds,a.min_motion,a.asym_threshold,a.head_threshold,a.timing_threshold]
    if not all(map(math.isfinite,vals)) or not 0<a.fps<=60 or a.start<0 or a.duration<0 or not 0<a.kpt_conf<=1 or not 0<a.det_conf<=1 or not 1<=a.min_seconds<a.window or min(a.min_box,a.imgsz,a.threads)<=0 or min(a.max_frames,a.max_cows)<0 or not 0<a.asym_threshold<=1 or min(a.head_threshold,a.timing_threshold,a.min_motion)<=0: p.error('Invalid sampling or screening thresholds')
    if a.self_test: self_test(a); return 0
    if not (a.video or a.image or a.reuse_latest or a.reuse_run): p.error('Select --video, --image, --reuse-latest, --reuse-run, or --self-test')
    if a.coco and (not a.video or a.detector): p.error('--coco requires --video and cannot be combined with --detector')
    if a.filter_report and not (a.reuse_latest or a.reuse_run): p.error('--filter-report requires saved-run mode')
    os.environ.setdefault('OMP_NUM_THREADS',str(a.threads)); cv2.setNumThreads(a.threads)
    if a.video: source=video_source(a); info={'video':str(a.video.resolve())}
    elif a.image: source=image_source(a); info={'image':str(a.image.resolve())}
    else:
        candidates=[a.reuse_run] if a.reuse_run else sorted(a.results.glob('video_*'),reverse=True)
        for candidate in candidates:
            try: recs,fp=find_saved(candidate,a.filter_report); run_dir=candidate; break
            except (OSError,ValueError,KeyError,RuntimeError) as e: print(e,file=sys.stderr)
        else: raise RuntimeError('No compatible saved run. Use --reuse-run with a completed video folder or --video.')
        source=saved_source(run_dir,recs,a); info={'run':str(run_dir.resolve()),'filter_report':str(fp.resolve())}; print(f'Reusing {fp}',flush=True)
    out=a.out_dir or a.results/'health'/('health_'+datetime.now().strftime('%Y%m%d_%H%M%S')+'_'+uuid4().hex[:6]); print(f'Output: {out}',flush=True)
    estimator=Pose(a); run(a,source,estimator,out,info)
    if not a.no_open and os.name=='nt': os.startfile(str(out.resolve()))
    return 0

if __name__=='__main__':
    try: sys.exit(main())
    except (ValueError,RuntimeError,OSError,ImportError) as e: print(f'ERROR: {e}',file=sys.stderr); sys.exit(1)
