# Configuration reference

CloudVault reads all settings from environment variables. On start-up `app/config.py` loads a `.env`
file from the working directory first (via `python-dotenv`), then the process environment; tests and
scripts can pass overrides to `create_app()`.

* Start from [`.env.example`](../.env.example): `python scripts/make_env.py` copies it to `.env` and
  replaces every `CHANGE_ME` placeholder with a fresh random value.
* Never commit `.env` (it is ignored by `.gitignore`). In production, set variables in the hosting
  dashboard instead (see `render.yaml`, where every secret is `sync: false`).
* Booleans accept `1`, `true`, `yes`, `on` (case-insensitive); anything else is false. An empty value
  means "use the default".
* Sizes are in bytes.

## Required

The app refuses to start if any of these is missing.

| Variable | Purpose |
| --- | --- |
| `SECRET_KEY` | Long random string used by Flask for signing. |
| `MASTER_KEY` | Base64 of exactly 32 random bytes. Every per-user encryption key is derived from it with HKDF. **If this key is lost, every stored file is unrecoverable** - back it up outside the server. |
| `DATABASE_URL` | SQLAlchemy URL, e.g. `postgresql+psycopg://user:password@host:5432/db`. Production uses PostgreSQL; SQLite works only for the test suite. |

## Encryption keys

| Variable | Default | Purpose |
| --- | --- | --- |
| `MASTER_KEY_VERSION` | `1` | Version number (1-255) of the current `MASTER_KEY`. New data is always encrypted with the current version. |
| `MASTER_KEY_PREVIOUS` | empty | Older keys that must stay readable during a rotation, as `1:base64key,2:base64key`. Run `flask --app app rotate-keys` to re-encrypt everything with the current key, then remove the old entries. |

## Web address, cookies and proxies

| Variable | Default | Purpose |
| --- | --- | --- |
| `PUBLIC_URL` | `RENDER_EXTERNAL_URL`, else `http://localhost:8000` | Public address of the web app. Used in e-mail links and as the allowed `Origin` for write requests. |
| `EXTRA_ORIGINS` | empty | Comma-separated additional allowed origins (e.g. the Vercel domain when the API runs on another host). |
| `COOKIE_SECURE` | `false` | Mark session cookies `Secure`. Must be `true` behind HTTPS. |
| `TRUSTED_PROXIES` | `0` | Number of reverse proxies in front of the app whose `X-Forwarded-*` headers are trusted (Render: `1`). |
| `BRAND_NAME` | `CloudVault` | Product name shown in e-mails and the UI. |

## Object storage (S3-compatible)

The variable names say MinIO, but any S3-compatible service works (production uses Backblaze B2).

| Variable | Default | Purpose |
| --- | --- | --- |
| `MINIO_ENDPOINT` | `localhost:9000` | `host:port` of the S3 endpoint, without scheme. |
| `MINIO_ACCESS_KEY` | empty | Access key ID. |
| `MINIO_SECRET_KEY` | empty | Secret access key. |
| `MINIO_BUCKET` | `storage-chunks` | Bucket for encrypted chunks and thumbnails. Created on first use if it does not exist. |
| `MINIO_REGION` | empty | Region, required by some providers (e.g. B2 `us-west-004`). |
| `MINIO_SECURE` | `false` | Use HTTPS to reach the endpoint. |

## Uploads and chunking

| Variable | Default | Purpose |
| --- | --- | --- |
| `MAX_UPLOAD_BYTES` | 1 GiB | Largest single file. |
| `UPLOAD_PART_BYTES` | 4 MiB | Size of one part in the resumable upload protocol (also caps request bodies). |
| `UPLOAD_TEMP_DIR` | `<system temp>/cloudvault` | Where upload parts are spooled before they are chunked and encrypted. |
| `CHUNK_MIN_SIZE` | 256 KiB | Smallest content-defined chunk (except the last one of a file). |
| `CHUNK_MAX_SIZE` | 10 MiB | A chunk is forced to end here if no content boundary was found. |
| `CHUNK_BOUNDARY_BITS` | `20` | A boundary is cut when the low N bits of the Rabin fingerprint are zero; average chunk ~ `CHUNK_MIN_SIZE + 2^N`. |
| `TRASH_DAYS` | `30` | Days before trashed items are purged. |
| `MAX_VERSIONS` | `20` | Versions kept per file. |

Changing the chunking parameters on an existing installation is safe but reduces deduplication
between old and new uploads, because boundaries move.

## Plans and quotas

| Variable | Default | Purpose |
| --- | --- | --- |
| `QUOTA_FREE` | 2 GiB | Storage quota of the Free plan (counted on unique, deduplicated bytes). |
| `QUOTA_PRO` | 100 GiB | Pro plan quota. |
| `QUOTA_BUSINESS` | 1024 GiB | Business plan quota. |
| `PRICE_PRO` | `19900` | Pro price in paise per 30 days. |
| `PRICE_BUSINESS` | `79900` | Business price in paise per 30 days. |

## Accounts

| Variable | Default | Purpose |
| --- | --- | --- |
| `ALLOW_REGISTRATION` | `true` | Allow self-service sign-up. |
| `REQUIRE_EMAIL_VERIFICATION` | `false` | Require a verified e-mail address before an account can be used. |
| `REQUIRE_ADMIN_MFA` | `false` | Administrators must enable TOTP before using admin endpoints. |
| `ADMIN_EMAIL` | empty | E-mail of the first administrator, created on first start of the server. |
| `ADMIN_PASSWORD` | empty | Initial password for that administrator. Change it after the first login. |

## E-mail

| Variable | Default | Purpose |
| --- | --- | --- |
| `MAIL_PROVIDER` | `none` | `smtp`, `brevo` (HTTP API) or `none` (mail is disabled and reported as such). |
| `MAIL_FROM` | empty | Sender address. |
| `BREVO_API_KEY` | empty | API key when `MAIL_PROVIDER=brevo`. |
| `SMTP_HOST` | empty | SMTP server (the compose file ships Mailpit as `mailpit:1025`). |
| `SMTP_PORT` | `587` | SMTP port. |
| `SMTP_USER` / `SMTP_PASSWORD` | empty | SMTP credentials, if the server needs them. |
| `SMTP_TLS` | `true` | Use STARTTLS. |

## Optional integrations

Each integration stays off until it is configured.

| Variable | Default | Purpose |
| --- | --- | --- |
| `AI_BASE_URL` | empty | Base URL of any OpenAI-compatible chat API (Groq, Gemini, Ollama, ...). Empty disables the assistant. |
| `AI_API_KEY` | empty | API key for that endpoint. |
| `AI_MODEL` | empty | Model name to request. |
| `AI_NAME` | empty | Display name of the assistant. |
| `CLAMAV_HOST` | empty | ClamAV daemon host for malware scanning of uploads. |
| `CLAMAV_PORT` | `3310` | ClamAV port. |
| `RAZORPAY_KEY_ID` / `RAZORPAY_KEY_SECRET` | empty | Razorpay credentials for paid plans. |
| `RAZORPAY_WEBHOOK_SECRET` | empty | Secret used to verify Razorpay webhooks. |
| `SENTRY_DSN` | empty | Error reporting. |

## Media analysis limits

Used by the background analysis job (thumbnails, visual fingerprints, text extraction).

| Variable | Default | Purpose |
| --- | --- | --- |
| `MEDIA_MAX_PIXELS` | `50000000` | Images larger than this are not decoded. |
| `MEDIA_MAX_BYTES` | 512 MiB | Larger files are not analysed (no visual fingerprint, thumbnail or text index). |
| `VIDEO_MAX_SECONDS` | `10800` | Longer videos are not analysed. |
| `VIDEO_FRAMES` | `64` | Frames sampled per video. |
| `SCAN_INTERVAL_HOURS` | `24` | The hourly housekeeping job queues a duplicate rescan for each user not scanned within this many hours. |

## Process

| Variable | Default | Purpose |
| --- | --- | --- |
| `RUN_WORKER` | `true` | Run the background job worker thread inside the web process. Set to `false` and run `flask --app app work` separately to split them. |
| `RATE_LIMITS` | `true` | Enable per-IP / per-user rate limits. |
| `WEB_DIST` | `web/dist` | Directory with the built web app that Flask serves. |
| `RABIN_LIB` | `app/native/librabin.so` | Path of the compiled C chunker. If it cannot be loaded, the pure-Python implementation is used (same results, slower). |
| `PORT` | `8000` | Port gunicorn binds to (`gunicorn.conf.py`). |
| `WEB_THREADS` | `32` | gunicorn threads; each open browser tab holds one for realtime events. |

## Docker Compose only

`docker-compose.yml` builds the container settings from these, and overrides `DATABASE_URL` and
`MINIO_ENDPOINT` to point at the `postgres` and `minio` services.

| Variable | Purpose |
| --- | --- |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | Credentials and database of the PostgreSQL container. |
| `MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD` | Root credentials of the MinIO container (use the same values for `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY`). |

## Tests only

| Variable | Purpose |
| --- | --- |
| `TEST_DATABASE_URL` | Run the test suite on this PostgreSQL database (dropped and re-created, then migrated). Without it, tests use SQLite. |
| `TEST_ADMIN_URL` | A connection to the same server's `postgres` database, used to drop and create `TEST_DATABASE_URL`. |
| `MINIO_ENDPOINT`, `MINIO_ACCESS_KEY`, `MINIO_SECRET_KEY` | When set together with `TEST_DATABASE_URL`, one test also runs against real S3-compatible storage. |
