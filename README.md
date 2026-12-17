# smart-cloud-storage

A Flask app where users register, log in, upload files, and download or delete them.
Files are split into **content-defined chunks** (Rabin rolling hash, 48-byte window), each chunk is
identified by **SHA-256**, encrypted with **AES-256-GCM**, and stored **once** in MinIO. PostgreSQL
holds the metadata and **reference counts** that decide when a chunk may be removed.

Full A-to-Z documentation (architecture, data model, failure modes, measured results, 40 viva
questions): see [PROJECT_GUIDE.md](PROJECT_GUIDE.md).

## Quick start with Docker

```bash
python scripts/make_env.py        # writes .env with fresh random secrets (or: cp .env.example .env and edit)
docker compose up --build
```

* App: http://localhost:8000 (register, then log in)
* MinIO console: http://localhost:9001 (login with `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD` from `.env`)
* Services: `web`, `postgres` (health check `pg_isready`), `minio` (ports 9000, 9001);
  named volumes `postgres_data`, `minio_data`, `upload_temp`.

## Run locally without Docker for the app

```bash
python3.12 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
python scripts/make_env.py            # then edit DATABASE_URL / MINIO_ENDPOINT to point at your servers
docker compose up -d postgres minio   # or use your own PostgreSQL 16 and MinIO
flask --app app run                   # http://127.0.0.1:5000
```

## Tests

```bash
pip install -r requirements.txt
pytest                      # 31 tests run anywhere (SQLite + in-memory object store), 1 integration test
```

The integration test runs only when `DATABASE_URL` (PostgreSQL) and `MINIO_ENDPOINT` are set and
reachable, for example after `docker compose up -d postgres minio` with the values from `.env`.

## Scripts

| Script | Purpose |
|---|---|
| `scripts/make_env.py` | Create `.env` from `.env.example` with random secrets |
| `scripts/e2e_dedup.py [--fake]` | Upload two 10 MiB files sharing 8 MiB; print logical/stored bytes and dedup % |
| `scripts/measure_chunk_sizes.py [MiB] [seed]` | Measure the real average chunk size on random data |

## Settings (all in `.env`)

`SECRET_KEY`, `MASTER_KEY` (32 bytes, base64), `DATABASE_URL`, `MINIO_*`, `MAX_UPLOAD_BYTES`
(default 1 GiB), `UPLOAD_TEMP_DIR`, `CHUNK_MIN_SIZE`, `CHUNK_MAX_SIZE`, `CHUNK_BOUNDARY_BITS`.
Keep `MASTER_KEY` safe and backed up: without it, stored files cannot be decrypted.
