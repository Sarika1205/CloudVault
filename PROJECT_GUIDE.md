# smart-cloud-storage: Project Guide (A to Z)

Interview-ready documentation. Every number in the "Measured results" section was produced by the
commands shown there; nothing is estimated.

---

## 1. Problem statement

Users store many files that are almost the same: a report saved as v1, v2, v3; a VM image with one
patched package; a log file that only grows at the end. Storing each file independently wastes space.

**Goal:** a web app where users register, log in, upload, download and delete files, and where bytes
that appear in more than one file are stored **only once**, encrypted, in object storage.

### Why whole-file deduplication fails

Whole-file dedup hashes the entire file and stores it once if the hash matches. It only helps when two
files are *byte-identical*. Change one byte of a 1 GB file and the hash is completely different, so you
store another 1 GB although 99.9999% of it is shared.

Fixed-size chunking (split every 4 MB) is better but breaks on *insertion*: put 1 byte at the start of a
file and every later chunk boundary moves by one byte, so **every** chunk hash changes. Nothing dedups.

**Content-defined chunking** (this project) puts boundaries where the *content* says so (a rolling hash
of the last 48 bytes hits a special value). Insert bytes at the start and the boundaries after the
insertion fall on the same content as before, so only the chunk around the edit changes. Test
`test_inserting_bytes_at_start_changes_only_nearby_chunks` proves this.

---

## 2. Architecture

```
                 Browser (Bootstrap 5 + app.js: 1 GB / empty-file check, UX only)
                                   |  HTTPS (multipart upload, streamed download)
                                   v
        +----------------------------------------------------------+
        |  web: Flask app (gunicorn, 1 worker x 8 threads)         |
        |                                                          |
        |  auth.py / routes.py   (Flask-Login, CSRF, ownership)    |
        |        |                                                 |
        |  services/upload.py ---> chunking.py -> rabin.py         |
        |  services/download.py    (48-byte rolling hash)          |
        |  services/crypto.py      (HKDF key per user, AES-GCM)    |
        |  services/stats.py       (SQL aggregates)                |
        |  services/storage.py     (ObjectStore interface)         |
        +--------+-------------------------------+-----------------+
                 | SQLAlchemy 2 / psycopg 3      | minio SDK (S3 API)
                 v                               v
        +-----------------+             +---------------------------+
        |  PostgreSQL 16  |             |  MinIO bucket             |
        |  METADATA       |             |  storage-chunks           |
        |  users, files,  |             |  DATA: one encrypted      |
        |  chunks (refcnt)|             |  object per unique chunk  |
        |  file_chunks    |             |  key = chunks/<user>/<id> |
        +-----------------+             +---------------------------+
   volumes: postgres_data              volumes: minio_data      upload_temp (web: spooled uploads)
```

### Why metadata and data are separate

* **Different workloads.** Metadata is small, relational, needs transactions, joins and atomic
  counters (`ON CONFLICT ... reference_count + 1`). Data is large, immutable, written once and read
  sequentially. PostgreSQL is excellent at the first and poor at the second; object storage is the
  reverse.
* **Scaling.** Object stores scale to petabytes cheaply; the database stays small (about 100 bytes per
  chunk row instead of megabytes).
* **Correctness through ordering.** Because the two systems cannot share one transaction, the code
  orders operations so that failures leave only harmless orphan objects (section 6).

---

## 3. Tech stack

Versions are the ones the project was built and tested with (see "Measured results").

| Tool | Version used | What it does here | Why chosen |
|---|---|---|---|
| Python | 3.12.3 (tests run in a 3.12 venv) | Language | Required; good crypto/DB libraries |
| Flask | 3.1.3 | Web framework, app factory, blueprints | Small, explicit, required |
| Flask-Login | 0.6.3 | Session login, `@login_required` | Standard Flask auth session handling |
| Werkzeug | 3.1.9 | `generate_password_hash` (scrypt + salt), `secure_filename`, request parsing | Ships with Flask; salted hashing built in |
| PostgreSQL | 16 (tested on 16.15) | Metadata, reference counts, atomic upsert | ACID, `INSERT ... ON CONFLICT ... RETURNING`, row locks |
| SQLAlchemy | 2.1.9 (2.x ORM) | Models and queries; dialect-specific upsert | Typed 2.0 style; same code runs on SQLite for tests |
| psycopg | 3.3.9 | PostgreSQL driver | Required; modern async-capable driver |
| MinIO + `minio` SDK | SDK 7.2.20; server `minio/minio:latest` in compose | S3-compatible object storage | Self-hostable, same API as AWS S3 |
| cryptography | 51.0.0 | AES-256-GCM, HKDF-SHA256 | Audited library; authenticated encryption |
| python-dotenv | 1.2.4 | Loads `.env` | Required; keeps secrets out of code |
| pytest | 9.2.0 | Tests | Fixtures, simple asserts |
| gunicorn | 27.0.1 | WSGI server in Docker | *Added choice*: Flask's dev server is not for deployment |
| Jinja2 / Bootstrap 5 | 5.3.3 via CDN | Templates and styling | No build step |
| Plain JavaScript | n/a | 1 GB and empty-file check before upload | UX only; server enforces the real limit |
| Docker / Compose | Compose file validated with Compose v5.7.1 | web + postgres + minio | One command to run everything |
| moto (dev only) | 5.2.7 | S3-compatible fake server used once to exercise `MinioStore` over HTTP when real MinIO was unavailable | Optional, see `requirements-dev.txt` |

---

## 4. Every file in the repository

| Path | Contents | Why it exists |
|---|---|---|
| `app/__init__.py` | `create_app()`, `load_settings()`, `UploadRequest`, CSRF check, error handlers, `filesize` filter | App factory: lets tests inject a fake store and config |
| `app/models.py` | `User`, `File`, `Chunk`, `FileChunk`, session/engine helpers | Data model and the scoped DB session |
| `app/auth.py` | `/register`, `/login`, `/logout` | Accounts; salted hashes; open-redirect guard |
| `app/routes.py` | `/`, `/dashboard`, `/upload`, `/files/<id>/download`, `/files/<id>/delete` | HTTP layer; ownership checks; calls services |
| `app/services/rabin.py` | Polynomial tables, `fingerprint()`, `find_boundary()` | The rolling hash, isolated and testable |
| `app/services/chunking.py` | `ChunkerParams`, `Chunk`, `iter_chunks()`, `split_bytes()`, `sha256_hex()` | Streams a file into bounded-memory chunks with SHA-256 identity |
| `app/services/crypto.py` | `derive_user_key`, `encrypt_chunk`, `decrypt_chunk`, `load_master_key` | Per-user AES-256-GCM |
| `app/services/storage.py` | `ObjectStore` protocol, `MinioStore`, `chunk_key()` | Only module that knows MinIO; swappable (tests use a fake) |
| `app/services/upload.py` | `upsert_chunk()`, `store_file()`, `delete_file()` | The write path: dedup, refcounts, delete ordering |
| `app/services/download.py` | `stream_file()` | Streaming decrypting read path |
| `app/services/stats.py` | `get_stats()`, `list_files()` | Dashboard numbers via SQL aggregates |
| `app/templates/base.html` | Layout, navbar, flash messages, CDN link | Shared page shell |
| `app/templates/login.html`, `register.html` | Forms | Auth pages |
| `app/templates/dashboard.html` | Stats cards, upload form, file table | Main page |
| `app/templates/error.html` | Error box | Shown for 413 |
| `app/static/app.js` | File-size / empty check | UX convenience |
| `tests/conftest.py` | `make_app()`, helpers, small chunk params | Shared fixtures |
| `tests/fake_store.py` | `FakeObjectStore` | In-memory object store (can simulate outages) |
| `tests/test_rabin.py`, `test_crypto.py`, `test_auth.py`, `test_upload.py`, `test_dedup.py`, `test_refcount.py`, `test_download.py`, `test_integration.py` | 32 tests | See section 10 |
| `scripts/e2e_dedup.py` | End-to-end measurement | Produces the numbers in section 11 |
| `scripts/measure_chunk_sizes.py` | Chunk-size measurement | Verifies the expected average empirically |
| `scripts/make_env.py` | Writes `.env` with random secrets | Easy, safe first run |
| `Dockerfile` | python:3.12-slim, non-root user, gunicorn | Builds the `web` image |
| `docker-compose.yml` | `web`, `postgres` (health check), `minio`; volumes `postgres_data`, `minio_data`, `upload_temp` | One-command stack |
| `requirements.txt`, `requirements-dev.txt` | Dependencies | Reproducible install |
| `.env.example` | Template with placeholders | Committed documentation of all settings |
| `.gitignore`, `.dockerignore`, `pytest.ini` | Housekeeping | Keep `.env` out of git and images |
| `README.md` | Quick start | Short entry point |
| `PROJECT_GUIDE.md` | This file | Interview documentation |

---

## 5. Data model

**users**

| Column | Meaning |
|---|---|
| `id` | Primary key |
| `username`, `email` | Unique login identifiers |
| `password_hash` | Werkzeug scrypt hash with random salt (never the password) |
| `enc_secret` | 32 random bytes; the *user's secret* mixed into key derivation |
| `created_at` | Timestamp |

**files** (metadata only, no bytes)

| Column | Meaning |
|---|---|
| `id`, `owner_id` | Key; FK to users (indexed) |
| `original_name` | Name exactly as uploaded (display and download name) |
| `stored_name` | `secure_filename()` result (safe form) |
| `size` | Original (logical) size in bytes; check `size > 0` |
| `created_at` | Timestamp |

**chunks** (one row per unique chunk per user)

| Column | Meaning |
|---|---|
| `id` | Primary key; also part of the object key (`chunks/<owner>/<id>`) |
| `owner_id` | Whose key encrypted it; dedup scope |
| `hash` | Hex SHA-256 of the *plaintext* chunk: its identity |
| `size` | Plaintext length in bytes |
| `reference_count` | Number of `file_chunks` rows that use it; check `>= 0` |
| `created_at` | Timestamp |
| constraint | `UNIQUE (owner_id, hash)`: the conflict target of the atomic upsert |

**file_chunks** (ordered recipe of a file)

| Column | Meaning |
|---|---|
| `id` | Primary key |
| `file_id` | FK to files, `ON DELETE CASCADE` |
| `chunk_id` | FK to chunks (indexed) |
| `chunk_order` | 0, 1, 2... position in the file; `UNIQUE (file_id, chunk_order)` |

A chunk that occurs three times in one file has one `chunks` row, `reference_count = 3`, and three
`file_chunks` rows. Invariant (tested): `reference_count` equals the number of `file_chunks` rows pointing at the chunk.

---

## 6. Upload, download, delete: step by step

### Upload (`routes.upload` -> `upload.store_file`)

1. `login_required`; CSRF token checked.
2. Flask `MAX_CONTENT_LENGTH` (1 GiB from `.env`): a larger request fails with **413** before any work.
3. The multipart body is spooled by `UploadRequest` into a real temp file in `UPLOAD_TEMP_DIR` (the
   `upload_temp` volume), not RAM.
4. Size is read from the temp file; **0 bytes -> rejected** with a message.
5. `secure_filename()` makes `stored_name`; the original name is kept as metadata.
6. One DB transaction begins. A `files` row is inserted (flushed to get its id).
7. `iter_chunks` reads the temp file; each chunk gets its SHA-256.
8. For every chunk, atomically:
   `INSERT INTO chunks (owner_id, hash, size, reference_count) VALUES (..., 1) ON CONFLICT (owner_id, hash) DO UPDATE SET reference_count = chunks.reference_count + 1 RETURNING id, reference_count`.
9. If the returned `reference_count == 1` the row is **new**: encrypt with AES-256-GCM (random nonce)
   and `PUT` the object. Otherwise **do nothing** (no upload).
10. Insert a `file_chunks` row with `chunk_order`.
11. After the last chunk, check total bytes equal the file size, then **COMMIT**.

**Failure modes**

| Failure | What happens |
|---|---|
| MinIO down mid-upload | Exception -> `ROLLBACK` (counts and rows vanish); objects PUT by this attempt are removed best-effort; user sees an error. Test: `test_failed_upload_leaves_no_rows_or_objects` |
| Web process crashes before COMMIT | PostgreSQL rolls back the open transaction. Objects already PUT remain as **orphans** (wasted space, not corruption) |
| Web process crashes after COMMIT | Everything is consistent: all objects were PUT before the commit |
| Two uploads of the same new chunk at once | The second `INSERT ... ON CONFLICT` blocks on the first's row lock until it commits or rolls back, so a visible row always has its object |
| Overlapping chunks uploaded in opposite orders | Possible deadlock; PostgreSQL aborts one transaction, the user retries (known limitation) |

### Download (`routes.download` -> `download.stream_file`)

1. Ownership check (another user's file -> 404).
2. Load the ordered list `(chunk id, owner, hash)` by `chunk_order` (under a thousand small rows for 1 GB).
3. A generator, for each chunk: `GET` the object, AES-GCM decrypt (AAD = `owner:hash`), `yield`.
4. Flask streams the generator (`stream_with_context`) with `Content-Length` and `Content-Disposition`.

Memory is flat: one chunk (at most about 10 MB) at a time (`test_download_memory_stays_flat`).
If an object is missing or tampered with, `StorageError` / `CryptoError` stops the stream; corrupt data
is never delivered as if it were valid.

### Delete (`routes.delete` -> `upload.delete_file`)

1. Ownership check (404 otherwise).
2. In **one transaction**: count occurrences per chunk, subtract them from `reference_count` (chunk ids
   in sorted order to avoid deadlocks), delete `file_chunks`, delete the `files` row, then
   `DELETE FROM chunks WHERE id IN (...) AND reference_count <= 0 RETURNING id`. **COMMIT.**
3. Only **after** the commit, remove the MinIO objects of the deleted chunk rows.

**Why this order:** if the process dies between 2 and 3 you have orphan objects (invisible, harmless,
collectable). The opposite order could delete an object while the database still promises a file
(a *broken file*). `test_crash_after_db_commit_leaves_orphans_not_broken_files` simulates this.

**Why the object key uses the row id and not the hash:** suppose user A deletes the last file using
chunk X (row deleted, object about to be removed) while A uploads another file containing X. The
upload creates a *new* row with a *new* id, therefore a *new* object key, so the pending removal cannot
delete the new upload's object.

---

## 7. Rabin chunking

**Fingerprint.** The 48-byte window is a polynomial over GF(2) (bits are coefficients, addition is XOR):

```
F(x) = w0*x^(8*47) + w1*x^(8*46) + ... + w47          fp = F(x) mod P(x)
```

`P` is a fixed irreducible polynomial of degree 53 (`0x3DA3358B4DC173`), so `fp` is a 53-bit number.

**Rolling update** (drop oldest byte `w0`, add new byte `b`):

```
F'(x) = (F(x) - w0*x^(8*47)) * x^8 + b          (mod P)
      = ((fp XOR OUT[w0]) << 8 | b)  reduced mod P
```

* `OUT[w0] = (w0 * x^(8*47)) mod P` removes the departing byte (table of 256 values).
* Shifting left 8 bits can exceed degree 52; the top byte `hi` is reduced with `MOD[hi] = (hi * x^53) mod P` (second 256-entry table).
* Code: `t = fp ^ OUT[old]; fp = (((t & LOW45) << 8) | new) ^ MOD[t >> 45]`. Constant time per byte.
* `test_rolling_fingerprint_equals_direct_fingerprint` checks that this equals hashing the 48 bytes from scratch at every position.

**Boundary rule and parameters**

| Parameter | Value |
|---|---|
| Window | 48 bytes |
| Cut when | low 20 bits of `fp` are zero (probability 2^-20 per byte) |
| Minimum chunk | 256 KiB (scan starts there; the 48 bytes before are used to prime the window) |
| Maximum chunk | 10 MiB (forced cut) |

**Expected chunk size.** Because no cut is allowed in the first 256 KiB, the length is 256 KiB plus a
geometric wait with mean 2^20 bytes: **mean = 262,144 + 1,048,576 = 1,310,720 B = 1.25 MiB**
(about 1.3 MB). The task statement says "about 1 MB"; this is the same order of magnitude, and the
exact figure is derived above and checked empirically in section 11. The 10 MiB cap is reached with
probability about e^-9.75 (about 6e-5), so it barely changes the mean.

**Why only boundaries move locally:** `fp` depends only on the last 48 bytes, so the same content
gives the same decision wherever it is in the file.

---

## 8. Encryption and deduplication

**Scheme.** `user_key = HKDF-SHA256(master_key, salt = user.enc_secret, info = "smart-cloud-storage/chunk-key/v1")`.
`master_key` is 32 bytes from `MASTER_KEY` (base64, `.env`); `enc_secret` is 32 random bytes in the database.
Each chunk: random 12-byte nonce, AES-256-GCM, stored as `nonce || ciphertext || 16-byte tag`
(28 bytes overhead per chunk). AAD = `"<owner_id>:<sha256>"` so a blob cannot be swapped between chunks.

**Interaction with dedup.** Encryption with a random nonce makes the same plaintext produce different
ciphertext every time, so you **cannot dedup on ciphertext**. The system dedups on the **plaintext
SHA-256**, decided *before* encrypting, and encrypts only new chunks. With a different key per user, a
chunk uploaded by user B could not be decrypted with user A's key, therefore identity is scoped:
`UNIQUE (owner_id, hash)` and dedup works **within one user only**. (This is why the conflict target is
`(owner_id, hash)` and not `(hash)` alone.)

**Trade-off**

| | Per-user key (this project) | Convergent encryption (alternative) |
|---|---|---|
| Key | Derived from user secret + master key | Derived from the chunk content, e.g. `key = SHA-256(chunk)` |
| Dedup scope | One user | All users (global) |
| Savings | Lower (no cross-user sharing) | Highest |
| Privacy | Strong: equal chunks of two users look unrelated | Weak: anyone who can guess a file can confirm it is stored ("confirmation-of-file" attack); leaks equality |
| Key management | Server holds master key | No per-user keys needed, but key must be stored per chunk |

Convergent encryption is what some consumer systems use for global dedup; this project chooses
confidentiality over cross-user savings, as the specification requires.

---

## 9. Dashboard statistics (SQL)

* Original bytes: `SELECT COALESCE(SUM(size),0) FROM files WHERE owner_id = ?`
* Stored unique bytes and chunk count: `SELECT COUNT(id), COALESCE(SUM(size),0) FROM chunks WHERE owner_id = ?`
* Dedup % = `100 * (1 - stored / logical)`, rounded to 2 places.
* Per-file chunk counts: `files LEFT JOIN file_chunks ... GROUP BY files.id`.

"Stored unique bytes" is the *plaintext* length of the unique chunks (apples-to-apples with original
bytes). Actual object bytes are larger by 28 bytes per chunk (nonce + tag); the e2e script prints that overhead separately.

---

## 10. Tests (32; 31 run anywhere, 1 integration)

| Test | What it proves |
|---|---|
| `test_rabin::test_rolling_fingerprint_equals_direct_fingerprint` | The O(1) update formula is mathematically right |
| `test_boundaries_are_deterministic_and_respect_limits` | Same input gives same cuts; sizes within [256 KiB, 10 MiB]; chunks sum to input |
| `test_streaming_and_in_memory_chunkers_agree` | The streaming chunker (what uploads use) equals the in-memory one, even with odd read sizes |
| `test_inserting_bytes_at_start_changes_only_nearby_chunks` | Content-defined chunking survives insertions (at most 2 changed chunks) |
| `test_average_chunk_size_on_20mb_of_random_data` | Average is within 0.4x to 2.5x of the expected 1.25 MiB on 20 MiB |
| `test_crypto::test_round_trip` | Decrypt(encrypt(x)) = x; overhead is 28 bytes |
| `test_tampered_ciphertext_raises` | GCM detects modification |
| `test_wrong_key_or_aad_fails` | Wrong key or wrong identity cannot decrypt |
| `test_same_chunk_encrypted_twice_uses_different_nonces` | Nonce is random per encryption |
| `test_user_keys_differ_and_master_key_is_validated` | Per-user keys differ; bad master keys rejected |
| `test_auth::test_unauthenticated_access_redirects_to_login` | All file pages and POST actions need login |
| `test_wrong_password_is_rejected` | Bad password cannot log in |
| `test_passwords_are_stored_hashed_and_salted` | No plaintext; two equal passwords give different hashes |
| `test_duplicate_registration_rejected` | Unique username/email |
| `test_csrf_blocks_posts_without_token` | CSRF protection works (this test found a real bug: empty token matched empty session) |
| `test_upload::test_empty_file_is_rejected` | 0-byte upload refused; nothing stored |
| `test_oversized_request_returns_413` | Server-side limit works |
| `test_filename_is_sanitised_but_original_kept` | `secure_filename` plus original name metadata |
| `test_failed_upload_leaves_no_rows_or_objects` | Rollback and cleanup on storage failure |
| `test_dedup::test_shared_prefix_chunks_are_stored_once` | Two files with an 8 MiB shared prefix: shared chunks have one row, refcount 2, one object, one PUT |
| `test_dashboard_stats_report_the_right_numbers` | Stats equal numbers computed independently from the chunker |
| `test_dedup_is_limited_to_a_single_user` | Same file by two users is stored twice (per-user key rule) |
| `test_repeated_content_inside_one_file_counts_each_reference` | Intra-file repeats increment the count per occurrence |
| `test_refcount::test_deleting_one_file_keeps_shared_chunks` | Shared chunks survive; other file still downloads |
| `test_deleting_the_last_file_removes_chunks_and_objects` | Zero chunk rows and zero objects afterwards |
| `test_reference_counts_always_match_file_chunk_rows` | Core invariant |
| `test_cannot_delete_or_download_another_users_file` | Ownership enforced (404) |
| `test_crash_after_db_commit_leaves_orphans_not_broken_files` | Delete ordering gives orphans, not broken files |
| `test_download::test_chunks_come_back_in_order_and_match_original` | Order and bytes exact; headers right |
| `test_stored_objects_are_ciphertext` | Plaintext never reaches the store |
| `test_download_memory_stays_flat` | Peak traced memory under 1 MiB while streaming 3 MiB |
| `test_integration::test_full_stack_upload_download_delete` | Real PostgreSQL + S3 endpoint end to end (skipped unless reachable) |

Unit tests use SQLite plus `FakeObjectStore` so they need no Docker. The upsert is dialect-aware
(`postgresql.insert` or `sqlite.insert`), which is why "newly created" is detected with
`reference_count == 1` instead of the PostgreSQL-only `xmax = 0` trick.

---

## 11. Measured results

Environment: Linux sandbox, Python 3.12.3 venv, PostgreSQL 16.15 (local, real), S3 API served by
moto 5.2.7 (**not** real MinIO), 2 CPU cores.

### Test suite

```
$ pytest -v         (no DATABASE_URL / MINIO_ENDPOINT set)
...
======================== 31 passed, 1 skipped in 18.12s ========================

$ DATABASE_URL=postgresql+psycopg://scs@localhost:5432/smartstorage \
  MINIO_ENDPOINT=localhost:5000 MINIO_ACCESS_KEY=testing MINIO_SECRET_KEY=testing pytest -q
................................                                         [100%]
32 passed in 18.39s
```

The skipped test is the integration test; it passed (32 of 32) when PostgreSQL and the S3 endpoint were reachable.

### End-to-end dedup: two 10 MiB files sharing their first 8 MiB

```
$ python scripts/e2e_dedup.py            # real PostgreSQL + S3 API (moto), configured through env
$ python scripts/e2e_dedup.py --fake     # SQLite + in-memory store (identical results)

files               : 2 x 10485760 bytes (10 MiB each), shared prefix 8388608 bytes (8 MiB)
logical bytes       : 20971520
stored unique bytes : 12617706   (plaintext length of unique chunks)
chunks stored       : 13
shared chunks (ref>1): 8 holding 8353814 bytes
bytes saved         : 8353814
dedup percentage    : 39.83%
ciphertext overhead : 364 bytes (28 B per chunk: 12 nonce + 16 tag)
download a.bin identical: True; download b.bin identical: True
```

Reading it: 8 of the chunks fully inside the shared 8 MiB are stored once. The chunk straddling byte
8 MiB differs in each file (its tail differs), so it is stored twice, which is why saved bytes
(8,353,814) are slightly below 8 MiB (8,388,608). The theoretical maximum for this input is 40%.

### Average chunk size on random data

```
$ python scripts/measure_chunk_sizes.py 128 1   # also seeds 2 and 3
seed 1: 80 chunks, mean 1,642,827 B = 1.567 MiB
seed 2: 105 chunks, mean 1,272,898 B = 1.214 MiB
seed 3: 100 chunks, mean 1,313,711 B = 1.253 MiB
pooled (285 chunks): about 1,391,000 B = 1.33 MiB     expected: 1,310,720 B = 1.250 MiB
min seen 270,716 B, max seen 5,564,874 B, no forced cuts at 10 MiB; chunking speed about 7 MiB/s
```

The pooled mean is within sampling error of the prediction (standard error is about 0.06 MiB for
285 samples of an exponential distribution). Single runs vary (seed 1 was 1.57 MiB); this is why the
unit test uses a wide range.

### HTTP smoke test

`gunicorn --workers 1 --threads 8 "app:create_app()"` against real PostgreSQL and the S3 API, driven by
`curl` with CSRF tokens: `/` -> 302 to dashboard; anonymous dashboard -> 302 to login; POST without
CSRF -> 400; register -> 302; login -> 302; upload 3 MB -> 302; dashboard showed 2.86 MiB, 4 chunks, 0.00% dedup;
download returned 200 and `cmp` showed the bytes identical; delete -> 302 and the list was empty again.

### Docker

* The Docker daemon could be started in the sandbox, but pulling images failed
  (`registry-1.docker.io ... Forbidden`, network allow-list), so **`docker compose up` was NOT run and the
  `Dockerfile` was NOT built**.
* What *was* verified: `docker compose config` on the compose file (with a `.env` produced by
  `scripts/make_env.py`) exited 0 and resolved the three services, the `pg_isready` health check, ports
  9000/9001, and the three named volumes. The same app code was run under gunicorn natively (above).
* To verify on your machine: `python scripts/make_env.py && docker compose up --build`, then open
  http://localhost:8000.

---

## 12. Choices made where the specification was open (and deviations)

| Topic | Decision | Reason |
|---|---|---|
| Conflict target | `ON CONFLICT (owner_id, hash)` instead of `(hash)` | Required by the per-user-key rule: the same plaintext of two users must be two chunks |
| "Newly created?" | `RETURNING reference_count`, new if `== 1` | Portable to SQLite for tests; simpler than `xmax` |
| Object key | `chunks/<owner_id>/<chunk row id>` | Avoids a delete/upload race (section 6) |
| Expected average size | 1.25 MiB, not 1 MiB | The 256 KiB minimum adds to the 2^20 mean; measured in section 11 |
| User secret | Random per-user secret in DB, mixed with master key via HKDF | Works without storing passwords; both DB and env are needed to decrypt |
| Upload transaction | One transaction for the whole file | Simplest way to guarantee no committed file lacks objects |
| Schema creation | `create_all()` at start-up, no Alembic | Simplest; one gunicorn worker avoids a create race |
| gunicorn, CSRF | Added although not listed | Deployment server; state-changing POSTs need CSRF protection |
| "1 GB" | 1 GiB = 1,073,741,824 bytes | Binary gigabyte; configurable |
| "10 MB test files" | 10 MiB | Same convention |
| Stored bytes metric | Plaintext size of unique chunks | Comparable to logical bytes; overhead shown separately |
| MinIO credentials | App uses the root user | Simplest; production should use a scoped service account |
| Non-owner access | 404, not 403 | Does not reveal that a file id exists |
| Logout | POST with CSRF | Prevents forced logout by image tags |
| Unit-test DB | SQLite (plus PostgreSQL in the integration test) | Tests run without Docker |

---

## 13. Known limitations and next steps

* **Orphan clean-up job.** Crashes leave orphan objects. A periodic job should list bucket keys, compare with `chunks` ids, and delete objects with no row older than a grace period (`ObjectStore.list_keys()` already exists). Also detect chunk rows whose `reference_count` differs from the real `file_chunks` count.
* **Concurrency edge cases.** The whole upload is one long transaction holding row locks; two uploads that share chunks in different orders can deadlock (PostgreSQL aborts one; the user retries). Better: per-chunk commits plus a file `status` column (`uploading`/`ready`) and a recovery job. A failed delete leaves orphans only, by design.
* **Real AWS S3.** The `minio` SDK speaks S3: set `MINIO_ENDPOINT=s3.amazonaws.com`, `MINIO_SECURE=true`, IAM access keys, create the bucket in advance. Not tested against real AWS here. Add retries/backoff, multi-part upload for large chunks and lifecycle rules.
* **Compression.** Add compression (for example zstd) per chunk **before** encryption (encrypted data is incompressible), recording the algorithm in the chunk row.
* **Performance.** The Rabin loop is pure Python (about 7 MiB/s measured, so a 1 GB upload spends minutes in chunking). A C/Rust extension or a vectorised implementation would be the first optimisation. Uploads are also copied once by Werkzeug into a temp file; a streaming multipart parser would avoid the extra pass.
* **Security.** Rotating `MASTER_KEY` needs re-wrapping design (it currently encrypts nothing but derives every user key, so rotation means re-encrypting all chunks); a lost master key means lost data. No rate limiting on login, no quotas, no email verification.
* **Verification gaps.** Real MinIO and the Docker build were not run (section 11); the S3 path was exercised with moto.

---

## 14. Viva questions and model answers

**1. What problem does the project solve?**
It stores user files so that repeated content is stored once. Files are split into content-defined chunks, each chunk is identified by SHA-256, and a reference count says how many files use it.

**2. Why does whole-file deduplication fail?**
A one-byte change gives a different file hash, so nearly identical files are stored in full. It only dedups byte-identical files.

**3. Why not fixed-size chunking?**
Inserting one byte at the start shifts every later boundary, so all chunk hashes change. Content-defined boundaries move with the content.

**4. What is a Rabin fingerprint?**
The remainder of a polynomial (the window's bits as coefficients over GF(2)) divided by a fixed irreducible polynomial. Here the window is 48 bytes and the polynomial has degree 53.

**5. How is it updated in constant time?**
`fp' = ((fp XOR OUT[old]) << 8 | new) reduced mod P`. `OUT` removes the oldest byte's contribution; a second table `MOD` reduces the overflow of the shift.

**6. Why XOR instead of subtraction?**
In GF(2) addition and subtraction are both XOR.

**7. When is a chunk boundary declared?**
When the chunk is at least 256 KiB and the low 20 bits of the fingerprint are zero; at 10 MiB a cut is forced.

**8. Why a minimum and a maximum size?**
Minimum prevents tiny chunks (metadata overhead); maximum bounds memory and the worst case when the content never triggers a cut.

**9. What is the expected chunk size and why?**
256 KiB + 2^20 = 1.25 MiB for random data. The probability of a cut per byte is 2^-20, so the wait after the minimum is geometric with mean 2^20. Measured pooled mean over 285 chunks: about 1.33 MiB.

**10. Why do you skip hashing the first 256 KiB of each chunk?**
Cuts are not allowed there, so evaluating them is wasted work. The window is primed with the 48 bytes just before the minimum position, which gives the same fingerprint a full rolling pass would.

**11. Does inserting data at the start destroy dedup?**
No. After the insertion point the 48-byte windows are identical, so boundaries recur at the same content; only the chunk(s) around the edit change. A test verifies at most 2 changed chunks.

**12. What identifies a chunk?**
The hex SHA-256 of its plaintext, scoped by `owner_id`.

**13. Why SHA-256 and not the Rabin fingerprint for identity?**
The 53-bit fingerprint is for finding boundaries and has many collisions; SHA-256 is collision-resistant, so equal hash means equal content.

**14. Show the atomic dedup statement.**
`INSERT INTO chunks (owner_id, hash, size, reference_count) VALUES (...,1) ON CONFLICT (owner_id, hash) DO UPDATE SET reference_count = chunks.reference_count + 1 RETURNING id, reference_count`.

**15. Why is it atomic, and why not SELECT then INSERT?**
The unique index decides the winner inside the database; concurrent requests are serialised on the row. SELECT-then-INSERT has a race where both see "absent" and both insert (or one fails).

**16. How do you know whether to upload the bytes?**
The returned `reference_count`: 1 means this statement inserted the row (new chunk); 2 or more means it existed.

**17. What are `file_chunks` and `chunk_order` for?**
They record which chunks, in which order, rebuild each file. Download orders by `chunk_order`.

**18. What if the same chunk appears twice in one file?**
Each occurrence increments the count and gets its own `file_chunks` row; delete subtracts the number of occurrences.

**19. Why does upload use one transaction?**
So a file row and its chunk references become visible only together, after every object is stored. Rollback undoes counts on any failure.

**20. What happens if MinIO fails mid-upload?**
The exception triggers a rollback, objects created in this attempt are removed best-effort, and the user gets an error. Anything not removed is an orphan.

**21. What if the server crashes after PUT but before COMMIT?**
The transaction rolls back; the objects remain as orphans. No file points to them.

**22. How does download keep memory flat?**
It loads only the list of chunk references, then a generator fetches, decrypts and yields one chunk at a time (at most about 10 MB). Flask streams the generator.

**23. Why load the chunk list before streaming?**
So the DB session is not held open during a slow client download and the generator only needs the object store.

**24. Walk through delete.**
Check ownership; in one transaction decrement counts, delete `file_chunks` and `files`, delete chunk rows whose count reached 0 (RETURNING their ids); commit; then delete those objects from MinIO.

**25. Why database first, objects second?**
A crash between them leaves orphan objects (waste). The reverse could leave a file whose chunks are gone (data loss).

**26. Why is the object key based on the row id, not the hash?**
To avoid a race: a re-upload of just-deleted content gets a new row id and key, so the pending removal cannot delete the new object.

**27. How is encryption done?**
AES-256-GCM per chunk, random 12-byte nonce, stored as nonce + ciphertext + tag, with AAD `owner:hash`.

**28. Why GCM?**
It is authenticated encryption: tampering is detected on decrypt (`InvalidTag` becomes `CryptoError`), not just hidden.

**29. Why a random nonce, and what if it repeated?**
GCM breaks badly if a (key, nonce) pair repeats. With 96-bit random nonces the collision probability is negligible for a per-user volume of chunks.

**30. How is the key derived?**
`HKDF-SHA256(master_key from .env, salt = per-user random secret from the DB)`. Both are needed.

**31. How does encryption interact with dedup?**
Random-nonce ciphertexts never match, so dedup uses the plaintext hash before encrypting. Keys differ per user, so identity is per user and dedup is limited to one user.

**32. What is convergent encryption and why not use it?**
Key = hash of the content, so identical plaintext gives identical ciphertext and cross-user dedup works. But it lets an attacker confirm whether a known file is stored and leaks equality. The project prefers confidentiality, as specified.

**33. What does the AAD protect against?**
Swapping: a valid blob moved to another chunk's key fails authentication because the AAD (owner and hash) differs.

**34. How are passwords stored?**
Werkzeug `generate_password_hash` (scrypt with a random salt); the test shows two equal passwords have different hashes and no plaintext is stored.

**35. How do you enforce the 1 GB limit?**
Flask `MAX_CONTENT_LENGTH` rejects larger requests with 413 on the server; the JavaScript check is only convenience because a client can bypass it.

**36. How is the upload streamed and an empty file rejected?**
The request class spools the multipart file into a temp file on disk (the `upload_temp` volume); the route measures its size, and size 0 is rejected before any chunking.

**37. What does `secure_filename` do and why keep the original name?**
It strips path tricks (`../`) and odd characters, giving a safe name; the original name is kept as metadata for display and the download header.

**38. How are dashboard numbers computed?**
With SQL aggregates: `SUM(files.size)` for original bytes, `COUNT`/`SUM` over `chunks` for unique bytes and chunk count, and dedup % = `100 * (1 - stored/logical)`.

**39. How do tests run without Docker, and what do they miss?**
SQLite plus an in-memory `ObjectStore` fake. They miss PostgreSQL row-lock behaviour and real network storage, so one integration test runs against PostgreSQL and S3 when reachable.

**40. What would you improve next?**
An orphan clean-up job, per-chunk commits with a file status for better concurrency, a faster chunker (C/Rust), compression before encryption, real S3 and a master-key rotation plan.
