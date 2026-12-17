"""Create .env from .env.example with fresh random secrets (run once)."""
import base64
import os
import re
import secrets
from pathlib import Path

root = Path(__file__).resolve().parent.parent
target = root / ".env"
if target.exists():
    raise SystemExit(".env already exists; not overwriting")
db_password = secrets.token_urlsafe(18)
minio_password = secrets.token_urlsafe(18)
text = (root / ".env.example").read_text()
text = text.replace("CHANGE_ME_long_random_string", secrets.token_urlsafe(48))
text = text.replace("CHANGE_ME_base64_of_32_bytes", base64.b64encode(os.urandom(32)).decode())
text = text.replace("CHANGE_ME_db_password", db_password)
text = text.replace("CHANGE_ME_minio_password", minio_password)
text = text.replace("CHANGE_ME_admin_password", secrets.token_urlsafe(12))
assert not re.search(r"CHANGE_ME", text)
target.write_text(text, newline="\n")
print("wrote", target)
