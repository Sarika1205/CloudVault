# --- web app ---
FROM node:22-slim AS web
WORKDIR /web
COPY web/package*.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# --- native chunker ---
FROM python:3.12-slim AS native
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev
COPY app/native/rabin.c /src/rabin.c
RUN gcc -O3 -shared -fPIC -o /src/librabin.so /src/rabin.c

# --- shared Python runtime ---
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 RABIN_LIB=/opt/librabin.so \
    OPENBLAS_NUM_THREADS=1 MALLOC_ARENA_MAX=2 UPLOAD_TEMP_DIR=/var/lib/cloudvault
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /srv/app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --from=native /src/librabin.so /opt/librabin.so
RUN useradd --create-home appuser && mkdir -p /var/lib/cloudvault && chown -R appuser /var/lib/cloudvault

# --- test image: docker compose run --rm test ---
FROM base AS test
COPY requirements-dev.txt .
RUN pip install --no-cache-dir -r requirements-dev.txt
USER appuser

# --- production image (last stage = default target) ---
FROM base AS production
COPY app ./app
COPY migrations ./migrations
COPY alembic.ini gunicorn.conf.py ./
COPY --from=web /web/dist ./web/dist
USER appuser
EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && exec gunicorn 'app:create_server()'"]
