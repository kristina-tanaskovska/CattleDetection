# Backend and model assets

- `functions/` contains Firebase Cloud Functions. Install its dependencies with `npm install` from this folder, or `npm --prefix backend/functions install` from the repository root.
- `functions/seed-demo.mjs` seeds only a Firebase emulator unless production seeding is explicitly enabled.
- `integration/python/` contains the Python client used by a detection process to send heartbeat and incident events.
- `models/best.pt` is the YOLO checkpoint already present in the source repository. The inference service that loads it is not included yet.
- `docs/VEZILKA_Gateway_Guide.md` contains gateway setup notes.

Never commit populated environment files, Firebase Admin credentials, or ingestion and gateway secrets.
