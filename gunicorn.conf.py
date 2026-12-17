"""One process with many threads: the realtime broker, rate limiter and worker thread live in it."""
import os

bind = f"0.0.0.0:{os.environ.get('PORT', '8000')}"
workers = 1
worker_class = "gthread"
threads = int(os.environ.get("WEB_THREADS", "32"))  # each open browser tab holds one for realtime events
timeout = 120
graceful_timeout = 25
keepalive = 65
accesslog = None  # the app writes its own structured request log without tokens
