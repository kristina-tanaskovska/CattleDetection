# Пасиште

Мобилна Vue 3 PWA апликација за преглед на стадо, видео-пренос и аларми. Апликацијата се поврзува директно со Python FastAPI сервисот преку HTTP API.

## Состав

- `app/` — Vue, TypeScript, PWA и корисничкиот интерфејс.
- `backend/monitor.py` — FastAPI сервис за обработени кадри, состојба и инциденти.
- `backend/herd_alert_3d.py` — логика за процена на центарот и границата на стадото.
- `backend/video_herd_pipeline.py` — offline YOLO анализа на видео.
- `backend/herd_alert.py` — анализа на зачувани YOLO детекции.

## Стартување локално

Потребни се Node.js 22 и Python 3.10 или понов.

```powershell
npm --prefix app install
Copy-Item app/.env.example app/.env.local
Copy-Item backend/.env.example backend/.env
npm --prefix app run dev:all
```

Командата `dev:all` подготвува Python виртуелна околина, ги инсталира зависностите, стартува мониторинг-сервис и потоа ја отвора апликацијата. При првото стартување може да потрае додека се преземат видео и YOLO зависности. Отворете ја адресата што ја испишува Vite, обично `http://127.0.0.1:5173`.

Може да се стартуваат одделно:

```powershell
uvicorn monitor:app --app-dir backend --host 0.0.0.0 --port 8000
npm --prefix app run dev
```

Во овој случај поставете `VITE_BACKEND_URL=http://127.0.0.1:8000` во `app/.env.local`.

## Видео и AI модел

Во `backend/.env` поставете еден од следниве извори:

- `VIDEO_PATH` — локална датотека или датотека монтирана во Docker контејнерот.
- `GOOGLE_DRIVE_FILE_ID` — јавен Google Drive фајл или папка со точно едно видео.

Поставете го YOLO моделот на патеката `MODEL_PATH` (стандардно `backend/models/best.pt`) или сменете ја променливата. Не додавајте видео или приватен модел во Git.

## API на бекендот

- `GET /health` — состојба на сервисот и обработката.
- `GET /api/v1/status` — број на крави, статус и активни/разрешени инциденти.
- `GET /api/v1/current-frame.jpg` — последниот AI-означен кадар.
- `GET /api/v1/test-video.mp4` — изворното видео.
- `POST /api/v1/incidents/{id}/acknowledge` — означување инцидент како виден.

Frontend-от ги чита податоците од `VITE_BACKEND_URL`. Ако frontend и backend се достапни на иста адреса преку reverse proxy, вредноста може да биде празна и proxy-то треба да ги препрати `/api/*` барањата до FastAPI. За одделни домени, внесете го HTTPS URL-то на бекендот и поставете `CORS_ORIGINS` во `backend/.env` на origin-от на апликацијата.

## Известувања

Активните аларми и нивниот статус доаѓаат од API-то на бекендот. Додека апликацијата е отворена, таа периодично проверува за нови инциденти и може да прикаже известување во прелистувачот. Известувањата кога апликацијата е затворена ќе бараат Web Push subscription и испраќање од бекендот; ова сè уште не е конфигурирано.

## Изградба

```powershell
npm --prefix app run build
```

Статичките PWA датотеки се во `app/dist`. При хостирање од контејнер, поставете `VITE_BACKEND_URL` при изградба или користете reverse proxy на ист origin. Поставете `CORS_ORIGINS` на бекендот според доменот од кој се отвора апликацијата.

## RepoRun

Коренот на репозиториумот содржи `docker-compose.yml` и `stack.yml` за RepoRun. Frontend-от се сервира на портата 3000; Nginx ги препраќа `/api/*` повиците до FastAPI во приватната Compose мрежа. Само frontend-от е изложен, со пристап `team`.

Docker-образот вклучува CPU верзија на PyTorch и YOLO11n тежини. Во RepoRun се користи COCO класата за крава (ID 19), со големина на кадар 640. `GOOGLE_DRIVE_FILE_ID` стандардно покажува на демо-папката од `backend/.env.example`; во RepoRun Stack → Environment поставете друга вредност ако снимката не е достапна за тимот. Снимките преземени за време на работа се чуваат во `.stack-data/`, единствената трајна папка при повторно распоредување.

За локално да ја изградите и стартувате истата конфигурација:

```powershell
docker compose -f docker-compose.yml -f docker-compose.local.yml up --build
```

Отворете `http://localhost:3000`. RepoRun endpoint-от е само за најавени членови на тимот; за презентација, отворете го со сметката на членот што ќе го демонстрира решението.
