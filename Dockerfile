FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv/app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app

# Uploads are spooled here (a named volume in docker-compose.yml).
RUN useradd --create-home appuser && mkdir -p /var/lib/smart-cloud/upload_temp \
    && chown -R appuser /var/lib/smart-cloud
USER appuser
EXPOSE 8000
# One worker + threads: tables are created at start-up and the chunker is CPU-bound pure Python,
# so scale with more containers rather than more workers sharing create_all().
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "1", "--threads", "8", "--timeout", "900", "app:create_app()"]
