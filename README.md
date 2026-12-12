# CattleDetection

HerdWatch is a mobile friendly monitoring app for cattle detection. This repository keeps the web app, Firebase services, and model integration in separate folders.

## Repository layout

```text
app/                         Vue 3 + TypeScript + Vite PWA
backend/functions/           Firebase Cloud Functions and emulator seed script
backend/integration/python/  Python client for detection events
backend/models/best.pt       YOLO model checkpoint
backend/docs/                VEZILKA gateway guide
firebase.json                Firebase deployment and emulator configuration
firestore.rules              Firestore access rules
storage.rules                Firebase Storage access rules
```

The repository currently contains the model checkpoint and Firebase integration/client. The model inference service can be added under `backend/` when its implementation is ready.

## Run the app

Requires Node.js 20.19+ (or 22.12+) and npm.

```sh
cd app
npm install
npm run dev
```

The app uses a clearly labeled demo mode until Firebase values are configured. Copy `app/.env.example` to `app/.env.local` and fill in the Firebase web app values to enable Firebase features. Do not put Admin SDK credentials, ingestion secrets, or model gateway keys in the app environment; server secrets belong in Secret Manager or a private backend environment.

Build from the repository root with:

```sh
npm --prefix app run build
```

## Firebase setup and deployment

Copy `.firebaserc.example` to `.firebaserc` and set your Firebase project ID. Install the Cloud Functions dependencies:

```sh
npm --prefix backend/functions install
```

Configure `AI_INGESTION_SECRET` with Firebase Secret Manager. Firebase Hosting serves `app/dist`, and Cloud Functions source is `backend/functions`. Run commands from the repository root:

```sh
firebase emulators:start
npm --prefix app run build
firebase deploy
```

The emulator seed script is guarded against production use unless `ALLOW_PRODUCTION_SEED=true` is deliberately set:

```powershell
$env:FIRESTORE_EMULATOR_HOST = "127.0.0.1:8080"
$env:GCLOUD_PROJECT = "herdwatch-demo"
node backend/functions/seed-demo.mjs
```

The Python client and its environment example are in `backend/integration/python/`. Never commit populated `.env` files, Firebase Admin credentials, ingestion secrets, or gateway keys.
