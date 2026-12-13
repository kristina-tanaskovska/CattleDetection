# Пасиште

Мобилна Vue 3 PWA апликација за преглед на стадо, видео-пренос и аларми. Апликацијата се поврзува директно со Python FastAPI сервисот преку HTTP API.

## Состав

- `app/` — Vue, TypeScript, PWA и корисничкиот интерфејс.
- `backend/monitor.py` — FastAPI сервис за обработени кадри, состојба и инциденти.
- `backend/herd_alert.py` — ажурирана image-space анализа со стабилни track ID-а, историја на стадото и временско потврдување.
- `video_herd_pipeline_filtered.py` — offline pipeline со оптичка компензација на камерата, трагање и филтрирање на нестабилни детекции.
- `herd_alert_3d.py` — изборни depth/homography режими за офлајн анализа.
- `backend/video_herd_pipeline.py` — споделен YOLO loader и live tracking за backend-от.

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

## Docker Compose

`docker-compose.yml` ја стартува апликацијата со посебни frontend и API контејнери. Nginx го изложува frontend-от на портата 3000 и ги препраќа `/api/*` повиците до FastAPI во Compose мрежата. Работните видео-датотеки се чуваат во локалната папка `data/`, која не се додава во Git.

За локално да ја изградите и стартувате апликацијата:

```powershell
docker compose -f docker-compose.yml -f docker-compose.local.yml up --build
```

Отворете `http://localhost:3000`.

## Azure deployment

Push to `main` automatically builds the frontend, packages it with the Python API from `backend/`, and deploys both to the Azure App Service `cattle-api-6f3f62e7-se`. GitHub Actions authenticates with Azure using OpenID Connect (OIDC), so no publish profile or long-lived password is needed. Configure a federated identity credential for this repository and grant it the `Website Contributor` role scoped to the App Service. Store the resulting `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, and `AZURE_SUBSCRIPTION_ID` as GitHub Actions repository secrets. Until these values are set, the workflow skips deployment with a warning.

The health-check demo video and analyzer are packaged under `backend/cattle_health/`, so the existing deployment workflow includes them automatically. On Azure App Service, analysis output and downloaded model weights are stored under `/home/data/health`; local runs use `backend/data/health`. No Blob Storage or additional Azure app settings are required for the bundled demo clip.
