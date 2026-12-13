# Пасиште — Python monitoring API

FastAPI сервисот ја зема видео-снимката, анализира кадар на секои половина секунда со YOLO и ја изложува тековната состојба на апликацијата преку HTTP API.

## Податоци и обработка

1. Сервисот отвора локален `VIDEO_PATH`, или го презема `GOOGLE_DRIVE_FILE_ID` ако датотеката не постои.
2. Ultralytics го вчитува `MODEL_PATH` и извршува детекција.
3. `herd_alert.analyze_herd()` ја избира групата на стадото и го потврдува одвојувањето со track history; означениот кадар се сервира како JPEG.
4. По три последователни алармни примероци се создава еден активен инцидент. По три чисти примероци инцидентот се разрешува.
5. Frontend-от ги чита статусот и историјата преку `GET /api/v1/status` и ги освежува периодично.

Инцидентите во моменталната верзија се чуваат во меморија на процесот, па се губат при рестартирање на бекендот. Подоцна може да се додаде самостојна база или постојано складирање во бекендот.

За офлајн обработка со филтерот од ажурираниот pipeline, од root на проектот извршете `python video_herd_pipeline_filtered.py <video-path> --fps 2 --no-beep --no-open`. Овој режим филтрира трепкави детекции низ клипот и компензира движење на камерата; live backend користи ByteTrack ID-а и временска историја без чекање на идни кадри.

## Локално стартување

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
uvicorn monitor:app --host 0.0.0.0 --port 8000
```

Во `.env` укажете `VIDEO_PATH` на локално/монтирано видео или поставете `GOOGLE_DRIVE_FILE_ID`. Моделот по стандард е `models/best.pt`. `CORS_ORIGINS` е листа од frontend origins одделени со запирки.

За стартување на API-то и Vue апликацијата заедно, од `app/` извршете:

```powershell
npm run dev:all
```

## API

- `GET /health`
- `GET /api/v1/status`
- `GET /api/v1/current-frame.jpg`
- `GET /api/v1/test-video.mp4` — поддржува HTTP byte ranges.
- `POST /api/v1/incidents/{incident_id}/acknowledge`

`VIDEO_ACCESS_TOKEN` може да ги заштити видео и кадар API рутите. Ако го вклучите, reverse proxy-от или frontend интеграцијата треба правилно да го обезбеди токенот; за јавна продукција претпочитајте автентификуван proxy.

За batch извештај со временски филтер и трагање, од root на проектот користете ја командата погоре со `video_herd_pipeline_filtered.py`.

## Локална проверка на движењето на крава

Новата страница „Здравје“ пушта експериментален скрининг на одењето врз локален клип. Анализаторот и неговите Python зависности се одвоени од редовниот FastAPI runtime. Во PowerShell креирајте ја изолираната околина и инсталирајте ги пакетите:

```powershell
& backend/.venv/Scripts/python.exe -m venv --system-site-packages backend/.health-venv
& backend/.health-venv/Scripts/python.exe -m pip install -r backend/cattle_health/requirements.txt
```

Поставете `HEALTH_PYTHON` на `backend/.health-venv/Scripts/python.exe` и `HEALTH_VIDEO_PATH` на локалниот MP4 во `backend/.env`. Runner-от ги користи веќе инсталираните YOLO пакети од backend venv без да ги менува.

Страницата го прикажува оригиналниот клип и, откако ќе се стартува анализата, низата JPEG кадри со скелетните ознаки што ги генерира скриптата, плус резиме по следената крава. Скринингот е истражувачки и не е ветеринарна дијагноза; краток или нејасен клип може да даде „недоволно докази“. Ограничувањата се опишани во `backend/cattle_health/README.md`.
