# Backend and model assets

- `functions/` contains the earlier AI ingestion endpoint source; it is not part of the Spark deployment.
- `integration/python/` contains the Python client used by a detection process to send heartbeat and incident events.
- `models/best.pt` is the YOLO checkpoint already present in the source repository. The inference service that loads it is not included yet.
- `docs/VEZILKA_Gateway_Guide.md` contains gateway setup notes.

Never commit populated environment files, Firebase Admin credentials, or ingestion and gateway secrets.
