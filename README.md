# CloudVault

[![CI](https://github.com/Sarika1205/CloudVault/actions/workflows/ci.yml/badge.svg)](https://github.com/Sarika1205/CloudVault/actions/workflows/ci.yml)

**An encrypted cloud drive that stores every byte once.** Files are split into content-defined chunks
with a Rabin rolling fingerprint, deduplicated per user, encrypted with AES-256-GCM under per-user
keys, and kept in S3-compatible object storage. Around that storage engine sits a full drive:
resumable uploads, versions, trash, sharing links, teams, comments, realtime updates, MFA and a
visual duplicate finder.

**Live demo:** <https://cloudvault-sarika.vercel.app>

> The API runs on Render's free tier and sleeps when idle, so the first request after a quiet period
> can take about a minute. Later requests are fast.

## Features

**Storage engine**
- Content-defined chunking (Rabin fingerprint over a 48-byte window), implemented in C with a
  pure-Python fallback that produces identical boundaries
- Per-user chunk deduplication with reference counting, safe under concurrent uploads
- AES-256-GCM encryption with per-user keys derived by HKDF; master-key rotation
- Resumable, chunked uploads (4 MiB parts) and streamed downloads, including ZIP of many items
- Integrity check that re-reads a file from storage and verifies its SHA-256

**Drive**
- Folders, search, stars, recent files, move/copy, bulk actions
- File versions with restore, trash with automatic purge
- In-browser preview with thumbnails and extracted text
- Storage insights: logical vs stored bytes, savings from deduplication, usage over time

**Collaboration**
- Share with users and teams as viewer, downloader or editor
- Public links (view, download, edit) with optional password and expiry; file-request links that accept uploads
- Comments on files, activity log, presence, realtime updates over Server-Sent Events

**Duplicate review**
- Groups exact copies (SHA-256) and visually identical, near and similar images and videos
  (re-encoded, resized, rotated, cropped, trimmed) and suggests the best copy to keep; nothing is
  deleted automatically. Measured precision and recall: [docs/DUPLICATE_DETECTION.md](docs/DUPLICATE_DETECTION.md).

**Accounts and operations**
- Registration, e-mail verification, password reset, TOTP two-factor authentication, session
  management, account deletion
- Plans and quotas (counted on deduplicated bytes), optional Razorpay payments
- Admin console: users, audit log, abuse reports, job queue, storage reconciliation
- Optional assistant that answers questions from the user's own documents (retrieval runs on the
  server; an OpenAI-compatible model is used only if configured and enabled by the user)
- Optional ClamAV malware scanning

## Architecture

```mermaid
flowchart LR
    B["Browser<br/>React + TypeScript SPA"] -- "/api (JSON, upload parts, SSE)" --> V["Vercel<br/>static hosting + /api proxy"]
    V --> A["Flask API<br/>gunicorn, 1 process, N threads"]
    A --> P[("PostgreSQL<br/>metadata, chunk refcounts, job queue")]
    A --> S[("S3-compatible storage<br/>encrypted chunks + thumbnails")]
    A --- W["Background worker thread<br/>chunk + encrypt, analyse media,<br/>duplicate scans, housekeeping"]
    W --> P
    W --> S
```

- **One Flask process** serves the API (and, outside Vercel, the built web app) and runs a
  background worker thread. The realtime broker and rate limiter live in the same process, which
  fits a single free instance; `app/events.py` notes how to swap in a Redis or `LISTEN/NOTIFY` relay
  to scale out.
- **Jobs are a PostgreSQL table** claimed with `SELECT ... FOR UPDATE SKIP LOCKED`: no extra queue
  service, and a job exists exactly when the change that caused it was committed.
- **Metadata and data are separate.** PostgreSQL holds files, versions, chunk rows and reference
  counts; object storage holds only encrypted blobs, keyed `chunks/<owner>/<chunk id>`.

## How deduplication and encryption work

**Write path** (`app/services/upload.py`, `chunking.py`, `rabin.py`, `crypto.py`):

1. The browser uploads the file in 4 MiB parts to a temporary directory; parts can be retried and an
   interrupted upload resumed.
2. A background job streams the file through the chunker. A Rabin fingerprint of the last 48 bytes
   is updated per byte; after `CHUNK_MIN_SIZE` (256 KiB) a chunk ends where the low 20 bits of the
   fingerprint are zero, or at `CHUNK_MAX_SIZE` (10 MiB). The expected chunk size is about 1.25 MiB.
   Because boundaries depend on content, inserting bytes near the start of a file changes only the
   chunks around the edit (`tests/test_rabin.py` asserts this).
3. Each chunk is identified by its SHA-256. In one transaction, holding a per-owner advisory lock,
   the server upserts the chunk row (`INSERT ... ON CONFLICT DO UPDATE SET reference_count =
   reference_count + 1`). Only a newly created chunk is encrypted and written to object storage.
4. The quota is checked against unique stored bytes and the transaction commits. If anything fails,
   the transaction rolls back and new objects are removed; a crash can leave at worst an orphan
   object (found by `flask reconcile`), never a file that points to a missing object.

Deleting a file decrements reference counts; a chunk's object is removed when its count reaches zero.

**Encryption:**

- A 32-byte `MASTER_KEY` comes from the environment; each user has a random 32-byte secret in the
  database. The user's key is `HKDF-SHA256(master_key, salt=user_secret)`, so neither the database
  nor the environment alone is enough to decrypt anything.
- Every chunk is encrypted with AES-256-GCM and a fresh 12-byte nonce. The associated data binds the
  blob to its owner and plaintext hash, so a blob copied to another object key fails authentication.
- Thumbnails, extracted text, link tokens and TOTP seeds are sealed the same way with a key-version
  byte, which lets `flask rotate-keys` re-encrypt everything under a new master key.
- Because keys are per user, deduplication is deliberately limited to one user's files: identical
  content from two users produces unrelated ciphertext.

## Tech stack

| Layer | Technology |
| --- | --- |
| Web app | React 19, TypeScript, Vite, TanStack Query, React Router |
| API | Python 3.12, Flask 3, SQLAlchemy 2, Alembic, gunicorn (gthread) |
| Storage engine | C (Rabin chunker, loaded via `ctypes`), `cryptography` (AES-GCM, HKDF), MinIO SDK |
| Media | Pillow, NumPy, ffmpeg, pypdf |
| Data | PostgreSQL 16, S3-compatible object storage (MinIO, Backblaze B2) |
| Tooling | Docker, Docker Compose, pytest, GitHub Actions |
| Hosting | Vercel (web), Render (API), Neon (PostgreSQL), Backblaze B2 (objects) |

## Running locally

Requirements: Docker with Docker Compose, and Python 3 for the one-off secrets script.

```bash
git clone https://github.com/Sarika1205/CloudVault.git
cd CloudVault
python scripts/make_env.py      # writes .env from .env.example with fresh random secrets
docker compose up --build
```

| Service | URL |
| --- | --- |
| CloudVault (web app + API) | <http://localhost:8000> |
| Mailpit (catches all e-mail sent by the app) | <http://localhost:8025> |
| MinIO console | <http://localhost:9001> (`MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD` from `.env`) |

The container runs `alembic upgrade head` on start. An administrator account is created from
`ADMIN_EMAIL` / `ADMIN_PASSWORD` in `.env`.

**Web app with hot reload:** keep the stack running, then

```bash
cd web
npm ci
npm run dev                     # http://localhost:5173, proxies /api to localhost:8000
```

## Configuration

All settings are environment variables, loaded from `.env` if present. The full reference is
[docs/CONFIGURATION.md](docs/CONFIGURATION.md); the most important ones:

| Variable | Default | Purpose |
| --- | --- | --- |
| `SECRET_KEY` | required | Flask signing key. |
| `MASTER_KEY` | required | Base64 of 32 bytes; root of all encryption keys. Losing it loses every file. |
| `DATABASE_URL` | required | SQLAlchemy URL, e.g. `postgresql+psycopg://user:pass@host:5432/db`. |
| `PUBLIC_URL` | `http://localhost:8000` | Public address of the web app; also the allowed request `Origin`. |
| `EXTRA_ORIGINS` | empty | Further allowed origins, comma-separated. |
| `COOKIE_SECURE` | `false` | Set `true` behind HTTPS. |
| `MINIO_ENDPOINT` | `localhost:9000` | S3 endpoint `host:port` (MinIO, Backblaze B2, ...). |
| `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY` | empty | Object storage credentials. |
| `MINIO_BUCKET` | `storage-chunks` | Bucket for encrypted chunks. |
| `MINIO_SECURE` | `false` | Use HTTPS for object storage. |
| `MAX_UPLOAD_BYTES` | 1 GiB | Largest single file. |
| `CHUNK_MIN_SIZE` / `CHUNK_MAX_SIZE` / `CHUNK_BOUNDARY_BITS` | 256 KiB / 10 MiB / 20 | Chunking parameters. |
| `ADMIN_EMAIL` / `ADMIN_PASSWORD` | empty | First administrator, created on start. |
| `MAIL_PROVIDER` | `none` | `smtp`, `brevo` or `none`. |
| `AI_BASE_URL` | empty | OpenAI-compatible endpoint for the optional assistant. |

`.env.example` contains placeholders only; real `.env` files are git-ignored.

## Tests

90 tests cover the chunker (the C and Python implementations must agree), encryption, the
upload/download engine including concurrency and failure handling, access control, accounts and
MFA, sharing, and duplicate detection.

```bash
# Full suite on real PostgreSQL + MinIO, as in CI
docker compose run --rm test

# Quick run without Docker: SQLite and an in-memory object store
pip install -r requirements-dev.txt
pytest
```

Without `TEST_DATABASE_URL`, the PostgreSQL-specific tests (advisory locks, concurrent uploads) and
the real-object-storage test are skipped. `python scripts/e2e_dedup.py --fake` uploads two 10 MiB
files that share 8 MiB through the HTTP API and prints how much space deduplication saved.

CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) type-checks and builds the web app,
compiles the C chunker, runs the full suite against PostgreSQL 16 and MinIO, and runs the dedup
script on every push and pull request.

## Deployment

The live demo runs entirely on free tiers:

| Component | Service | Configuration |
| --- | --- | --- |
| Web app | Vercel | Root directory `web/`. `web/vercel.json` builds with `npm run build`, serves `dist/`, proxies `/api/*` and `/healthz` to Render, and falls back to `index.html` for client routes. |
| API | Render (Docker, free plan) | `render.yaml` Blueprint builds the `Dockerfile`; migrations run on start; health check `/healthz`. Secrets are entered in the dashboard. |
| Database | Neon PostgreSQL | `DATABASE_URL=postgresql+psycopg://...?sslmode=require` |
| Object storage | Backblaze B2 (S3 API) | `MINIO_ENDPOINT=s3.<region>.backblazeb2.com`, `MINIO_REGION=<region>`, `MINIO_SECURE=true` |

The browser talks to Vercel, which proxies to Render, so set `PUBLIC_URL` (or `EXTRA_ORIGINS`) to the
Vercel URL for write requests to pass the origin check. `render.yaml` already sets
`COOKIE_SECURE=true` and `TRUSTED_PROXIES=1`.

## Project structure

```
app/
  __init__.py        application factory, CLI commands (work, reconcile, rotate-keys, make-admin)
  config.py          settings from the environment
  models.py          SQLAlchemy models
  security.py        sessions, CSRF/origin checks, rate limits, TOTP
  access.py          permission checks for shares and teams
  events.py          realtime broker (Server-Sent Events) and presence
  jobs.py            PostgreSQL-backed job queue and worker
  api/               HTTP endpoints: auth, drive, sharing, intelligence (duplicates, assistant), admin
  services/          chunking, rabin, crypto, upload, download, storage, duplicates, similarity, media, ...
  native/rabin.c     C implementation of the chunk boundary search
web/                 React + TypeScript + Vite single-page app
migrations/          Alembic migrations
tests/               pytest suite (SQLite by default, PostgreSQL + MinIO in CI)
scripts/             make_env, e2e_dedup, evaluate_duplicates, measure_chunk_sizes
docs/                configuration reference, duplicate detection and its evaluation data
Dockerfile           multi-stage build: web app, native library, test and production images
docker-compose.yml   app, PostgreSQL, MinIO, Mailpit, test runner
render.yaml          Render Blueprint for the API
```

## Security notes

- Chunks, thumbnails, extracted text, link tokens and TOTP secrets are encrypted at rest with
  AES-256-GCM under per-user keys. The server holds the master key, so this protects against a
  leaked database or bucket, **not** against a compromised server: it is not end-to-end encryption.
- Passwords are hashed with Werkzeug; login performs a dummy hash for unknown users so response
  time does not reveal which accounts exist.
- Sessions are HttpOnly cookies. Every write must send an `X-CloudVault: 1` header and an allowed
  `Origin`, which blocks cross-site request forgery.
- Rate limits on authentication, uploads and other sensitive endpoints; optional mandatory MFA for
  administrators.
- The Flask server sets a strict Content-Security-Policy (scripts only from its own origin),
  `nosniff`, frame and referrer policies, and HSTS when `COOKIE_SECURE` is on. Request logs record
  route patterns, not URLs, so link tokens never reach the logs.
- No secrets are committed: `.env` files are git-ignored and `.env.example` holds placeholders.

## Limitations

- Single-process design: realtime events, rate limits and the worker live in one process. Running
  several instances needs a shared broker (Redis or `LISTEN/NOTIFY`) and a shared rate limiter.
- Deduplication is per user by design (per-user keys), so identical files from different users are
  stored separately.
- On Render's free tier the instance sleeps when idle, which pauses background jobs and causes the
  cold start noted above; temporary upload parts live on ephemeral disk.
- Visual duplicate detection compares all pairs on a shortlist, which suits personal libraries but
  would need an approximate nearest-neighbour index for very large ones.
- Mail, the AI assistant, ClamAV and payments are optional integrations; the demo runs with mail
  disabled.

## Background

CloudVault grew out of an earlier project, *smart-cloud-storage* (the first commit in this
repository), which implemented the chunking, deduplication and encryption engine behind a simple
upload/download page. The engine was kept and extended; the API, web app and other features were
built on top of it.

## License

No license file is included, so all rights are reserved by the author. Open an issue if you would
like to use the code.
