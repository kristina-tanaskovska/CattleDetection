# Пасиште — Python monitoring API

FastAPI сервисот ја зема видео-снимката, анализира кадар на секои половина секунда со YOLO и ја изложува тековната состојба на апликацијата преку HTTP API.

## Податоци и обработка

1. Сервисот отвора локален `VIDEO_PATH`, или го презема `GOOGLE_DRIVE_FILE_ID` ако датотеката не постои.
2. Ultralytics го вчитува `MODEL_PATH` и извршува детекција.
3. `herd_alert_3d.analyze_herd()` ги проценува кравите што се одвоиле од стадото; означениот кадар се сервира како JPEG.
4. По три последователни алармни примероци се создава еден активен инцидент. По три чисти примероци инцидентот се разрешува.
5. Frontend-от ги чита статусот и историјата преку `GET /api/v1/status` и ги освежува периодично.

Инцидентите во моменталната верзија се чуваат во меморија на процесот, па се губат при рестартирање на бекендот. Подоцна може да се додаде самостојна база или постојано складирање во бекендот.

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

За batch извештај, од директориумот `backend/`:

```powershell
python video_herd_pipeline.py <video-path> --fps 0.5 --no-beep --no-open
```
