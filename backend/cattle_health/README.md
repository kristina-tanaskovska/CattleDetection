# Cattle health screening (independent experimental module)

Research prototype. This is not a veterinary diagnosis, disease detector, validated lameness classifier, or proof of health. It uses pretrained animal pose estimation and explicit, uncalibrated temporal gait thresholds. Do not use it to make autonomous treatment decisions. The two ONNX pose models predict anatomical landmarks, not disease probabilities.

## Installation (Windows Command Prompt)

Extract the ZIP so the folder is `C:\cattledetection\cattle_health`. The existing backend, website, YOLO weights, herd pipeline, and saved results are not changed. From your project virtual environment:

```cmd
cd /d C:\cattledetection
venv\Scripts\activate
python -m pip install -r cattle_health\requirements.txt
python cattle_health\cattle_health_pipeline.py --self-test
```

Use Python 3.10+; existing Ultralytics is needed only when processing a new video. If pip dependency resolution affects your existing backend, install in a separate environment instead, and install Ultralytics there only if using new-video mode. The first real run downloads the chosen ONNX model to `cattle_health\models`. Alternative: download the linked checkpoint manually, extract its ONNX file (if ZIP), then supply `--pose-weights PATH`. Internet access is needed for initial weight download. Check model and dataset licenses before deploying commercially.

## Existing drone footage (reuse tracking, no YOLO)

```cmd
python cattle_health\cattle_health_pipeline.py --reuse-latest --duration 15 --fps 8 --save-frames
```

For a particular completed `video_*` folder:

```cmd
python cattle_health\cattle_health_pipeline.py --reuse-run "C:\cattledetection\results\video_20261212_165449_20615f" --duration 15
```

Automatically selects the newest matching `filtered_yolo_*/filter_report.json` or `drive_herd*/filter_report.json`. Specify `--filter-report PATH` to select an exact report from the run. Uses accepted detections, original clean frames and existing track IDs, verifies frame manifest alignment. The IDs are tracking IDs within one run, not permanent ear-tag identities. No changes are made to those files. With top-down drone imagery, use `--view overhead` (pose-only, no gait flag); the automatic side-view candidate is an imperfect geometry proxy. For genuine side-view footage use `--view side`. A completely overhead image cannot reliably assess hoof motion. If no filtering report exists, first generate one with your existing pipeline or use independent video mode.

## Test on a known lame cow

For a local, lawful copy of a short side-on walking clip, ideally one cow, 6–10 uninterrupted steps, full head/body/feet visible:

```cmd
python cattle_health\cattle_health_pipeline.py --video "G:\My Drive\lame_cow.mp4" --coco --view side --fps 8 --duration 12 --save-frames
```

`--coco` uses the general YOLO11n cow class rather than the drone-trained detector (automatic download on first use). Without it, the script uses `backend\models\best.pt` when available. A new video has separate ByteTrack IDs. For the alternative model add `--pose vitpose`. For a cropped single-cow photo (pose visualization only, no gait classification):

```cmd
python cattle_health\cattle_health_pipeline.py --image "C:\test\cow.jpg"
```

## Demonstration video sources (view/download only when permitted)

- NADIS veterinary mobility scoring page (individual labeled examples 0, 1, 2, 3): https://www.nadis.org.uk/disease-a-z/cattle/lameness-control-in-dairy-herds/part-2-mobility-scoring-how-do-you-score/
- NADIS embedded Score 0: https://www.youtube.com/watch?v=1ccDNknK9A8 ; Score 2: https://www.youtube.com/watch?v=-8kbieszQzg ; Score 3: https://www.youtube.com/watch?v=-Ujq1PyexaI . These IDs come from the veterinary page; playback not verified here.
- AHDB labeled quiz with 10 clips and answers: https://ahdb.org.uk/dairy-cow-mobility-scoring
- University of Missouri Extension locomotion-scoring demonstration: https://www.youtube.com/watch?v=TIKy13ZCMBs
- Research dataset with normal/lame clips or frames, README and video source list: https://github.com/fahimsohan/CattleLameness/blob/main/Data/README.md . Research/education only; original YouTube video redistribution prohibited. Individual media availability not verified. Check rights and use a legally obtained local clip.

## Output

`results\health\health_<timestamp>_<id>\` (or a fresh directory supplied by `--out-dir`).
- `annotated.mp4`: skeleton and per-track status; nominal requested FPS, exact times in JSONL.
- `health_report.json`: source path, settings, best observed window for each cow, status counts.
- `cow_summary.csv`: per-ID summary and quantitative features.
- `frames.jsonl`: frame timestamp, bounding box, pose points, measurements and status for each cow.
- `evidence\`: crops when a cow enters possible-mobility-issue status.
- `frames\`: JPEGs if `--save-frames`.

Red = possible mobility issue; green = no flag in observed gait (NOT healthy); gray = insufficient evidence. Gray is intentional for distant, occluded, stationary, untracked or overhead cattle. A missed flag cannot exclude lameness. No model diagnoses lesions, infection, fever, internal disease, or specific injured limb. No valid spine curvature measurement from two torso points. A displayed asymmetry is a movement proxy, not a measured clinical stride length or weight-bearing force. Motion due to grazing, turns, uneven ground, viewpoint shifts or bad landmarks can cause false flags. Timing proxy uses excursion peaks, not true hoof contacts. Track summaries flag a cow if any qualifying window was flagged; check the entire video and evidence.

## CPU tuning

Start with 10–15 seconds. `--fps 6` reduces pose calls but may reduce gait reliability; `--max-cows 4` rotates per-frame pose allocation, which can reduce track coverage enough to yield insufficient evidence. Default processes all adequately sized cows. `--min-box 100` minimum pixel width; tiny boxes cannot be recovered by upscaling. `--window 6 --min-seconds 3` rolling analysis window. `--asym-threshold .45` fractional excursion difference, `--timing-threshold .35` peak interval CV, `--head-threshold .16` normalized head motion, `--min-motion .12` movement gate. These are experimental starting values, not clinical thresholds. No measured real CPU throughput available; report records elapsed time and pose count. A 15s 8FPS clip of one cow needs about 120 pose passes; 10 cows can need ~1200. This is offline analysis, not true real-time streaming.

## Evaluate predictions against reference labels

Create `labels.csv` by copying `labels_template.csv`, add one row for each report/track (e.g. `C:\...\health_report.json,T1,lame`). For a report with only one persistent track, `track_id` can be blank. Use score 0 as normal, scores 2 and 3 as lame for NADIS; keep score 1 separate as uncertain. Manually check track identity. Run:

```cmd
python cattle_health\evaluate_health.py labels.csv --out evaluation.json
```

Reports confusion matrix, coverage, accuracy among assessed cows and sensitivity/specificity treating abstentions as misses. Do not tune and evaluate thresholds on the same animals; use a separate test set. One cow is a demonstration, not an accuracy estimate.

## Models and sources

RTMPose-m AP-10K ONNX 256×256: https://download.openmmlab.com/mmpose/v1/projects/rtmposev1/onnx_sdk/rtmpose-m_simcc-ap10k_pt-aic-coco_210e-256x256-7a041aa1_20230206.zip

ViTPose++ Small APT-36K ONNX 192×256 (width × height): https://huggingface.co/JunkyByte/easy_ViTPose/resolve/main/onnx/apt36k/vitpose-s-apt36k.onnx

API and model listing: https://github.com/Tau-J/rtmlib ; AP-10K mapping: https://github.com/open-mmlab/mmpose/blob/main/configs/_base_/datasets/ap10k.py . Both are 17-point animal models (not human pose). Cattle gait references: https://pmc.ncbi.nlm.nih.gov/articles/PMC12473688/ and the NADIS page above. Existing cattle-specific YOLOv8 pose project (not incorporated; checkpoint access and schema verification needed): https://github.com/AbdulDag/livestock-anomaly-detection .

## Validation status

Synthetic self-test verifies known normal and asymmetric trajectories, static and overhead abstentions, saved report adapter and IDs, drawing, video, CSV and JSON. No neural inference or real footage was tested in the generation environment because model downloads/network and required inference libraries were unavailable. First real test on your Windows machine is essential. No claim of accuracy or validated clinical classification is made.
