"""Type sniffing and safe decoding of images and videos (limits on pixels, duration, CPU and time)."""

from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
import warnings
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageOps

from app.services import similarity

THUMB_SIDE = 640

# --- content sniffing --------------------------------------------------------------------------

_OFFICE = {"docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
           "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
           "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation"}
_TEXT = {"csv": "text/csv", "md": "text/markdown", "json": "application/json", "txt": "text/plain"}
_CODE = {"py", "js", "ts", "tsx", "jsx", "java", "c", "h", "cpp", "go", "rs", "rb", "php", "sh", "sql", "css", "yml",
         "yaml", "toml", "ini", "log", "xml", "html", "htm", "kt", "swift", "ipynb"}


def sniff(head: bytes, name: str) -> tuple[str, str]:
    """Return ``(mime, kind)`` from the leading bytes. The extension only refines containers and text."""
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "image"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "image"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif", "image"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp", "image"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio/wav", "audio"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "video/x-msvideo", "video"
    if head[:2] == b"BM" and ext == "bmp":
        return "image/bmp", "image"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "image/tiff", "image"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"heic", b"heix", b"mif1", b"hevc"):
            return "image/heic", "other"
        if brand == b"avif":
            return "image/avif", "image"
        if brand in (b"M4A ", b"M4B "):
            return "audio/mp4", "audio"
        return ("video/quicktime" if brand == b"qt  " else "video/mp4"), "video"
    if head[:4] == b"\x1aE\xdf\xa3":
        return ("video/webm" if b"webm" in head[:64] else "video/x-matroska"), "video"
    if head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE6 == 0xE2 and ext == "mp3"):
        return "audio/mpeg", "audio"
    if head[:4] == b"OggS":
        return "audio/ogg", "audio"
    if head[:4] == b"fLaC":
        return "audio/flac", "audio"
    if head[:5] == b"%PDF-":
        return "application/pdf", "document"
    if head[:4] == b"PK\x03\x04":
        return (_OFFICE[ext], "document") if ext in _OFFICE else ("application/zip", "archive")
    if head[:2] == b"\x1f\x8b" or head[:6] in (b"7z\xbc\xaf'\x1c", b"Rar!\x1a\x07"):
        return "application/x-compressed", "archive"
    if head[:2] == b"MZ" or head[:4] == b"\x7fELF":
        return "application/x-executable", "other"
    if b"\x00" not in head:
        try:
            text = head.decode("utf-8")
        except UnicodeDecodeError as exc:
            if exc.start < len(head) - 4:
                return "application/octet-stream", "other"
            text = head[: exc.start].decode("utf-8")
        if re.search(r"<svg[\s>]", text[:2000], re.I):
            return "image/svg+xml", "image"
        if ext in _TEXT:
            return _TEXT[ext], "document"
        return "text/plain", "code" if ext in _CODE else "document"
    return "application/octet-stream", "other"


#: Types a browser may render in place. Everything else is always sent as an attachment.
INLINE = {"image/jpeg", "image/png", "image/gif", "image/webp", "image/avif", "image/bmp", "image/svg+xml",
          "application/pdf", "audio/mpeg", "audio/wav", "audio/ogg", "audio/flac", "audio/mp4", "video/mp4",
          "video/webm", "video/quicktime"}


# --- images ------------------------------------------------------------------------------------

class MediaRejected(Exception):
    """The file is malformed or over a limit. Retrying cannot help."""


@dataclass
class MediaInfo:
    width: int
    height: int
    duration: float | None = None
    sharpness: float | None = None
    taken_at: str | None = None
    camera: str | None = None
    signature: bytes | None = None
    thumb: bytes | None = None


def encode_thumb(image: Image.Image) -> bytes:
    thumb = image.copy()
    thumb.thumbnail((THUMB_SIDE, THUMB_SIDE), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    thumb.save(out, "WEBP", quality=78, method=4)
    return out.getvalue()


def analyse_image(path: str, max_pixels: int) -> MediaInfo:
    """Decode defensively, honour EXIF orientation, build thumbnail and signature. Never changes the file."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            Image.MAX_IMAGE_PIXELS = max_pixels
            with Image.open(path, formats=["JPEG", "PNG", "GIF", "WEBP", "BMP", "TIFF", "AVIF", "MPO"]) as image:
                width, height = image.size
                if width * height > max_pixels:
                    raise MediaRejected(f"image has more than {max_pixels} pixels")
                exif = image.getexif()
                image.draft("RGB", (1600, 1600))  # JPEG only: decode at reduced size, saves most memory
                upright = ImageOps.exif_transpose(image)
                if upright.mode in ("RGBA", "LA", "PA") or "transparency" in upright.info:
                    upright = upright.convert("RGBA")
                    flat = Image.new("RGBA", upright.size, "white")
                    flat.alpha_composite(upright)
                    upright = flat
                upright = upright.convert("RGB")
    except MediaRejected:
        raise
    except Exception as exc:  # Pillow raises many types for hostile input
        raise MediaRejected(f"cannot decode image ({type(exc).__name__})") from exc
    if exif.get(0x0112, 1) in (5, 6, 7, 8):
        width, height = height, width
    camera = " ".join(str(exif.get(tag, "")).strip("\x00 ") for tag in (0x010F, 0x0110)).strip()[:120] or None
    taken = str(exif.get_ifd(0x8769).get(0x9003, "") or "").strip("\x00 ")[:32] or None
    return MediaInfo(width, height, None, _sharpness(upright), taken, camera,
                     similarity.image_signature(upright).pack(), encode_thumb(upright))


def _sharpness(image: Image.Image) -> float:
    """Variance of the Laplacian at a fixed size: a hint for "which copy is best", not proof."""
    sample = image.convert("L")
    sample.thumbnail((512, 512))
    g = np.asarray(sample, dtype=np.float32)
    if min(g.shape) < 3:
        return 0.0
    lap = g[:-2, 1:-1] + g[2:, 1:-1] + g[1:-1, :-2] + g[1:-1, 2:] - 4 * g[1:-1, 1:-1]
    return round(float(lap.var()), 2)


# --- videos ------------------------------------------------------------------------------------

def ffmpeg_available() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _run(args: list[str], timeout: int) -> bytes:
    try:
        done = subprocess.run(args, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        raise MediaRejected("video analysis took too long") from exc
    if done.returncode != 0:
        raise MediaRejected("cannot decode video")
    return done.stdout


# "file," only: a crafted playlist must not make ffmpeg open network URLs.
_SAFE = ["-protocol_whitelist", "file,pipe"]


def analyse_video(path: str, max_seconds: int, max_frames: int, max_pixels: int) -> MediaInfo:
    """Sample frames along the timeline with ffmpeg and build the temporal signature."""
    if not ffmpeg_available():
        raise RuntimeError("ffmpeg is not installed")
    raw = _run(["ffprobe", "-v", "error", *_SAFE, "-show_entries",
                "format=duration:format_tags=creation_time:stream=codec_type,width,height,duration:stream_side_data=rotation",
                "-of", "json", path], 30)
    info = json.loads(raw or b"{}")
    stream = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    if stream is None:
        raise MediaRejected("no video track")
    duration = float(info.get("format", {}).get("duration") or stream.get("duration") or 0)
    width, height = int(stream.get("width") or 0), int(stream.get("height") or 0)
    if not width or not height or duration <= 0:
        raise MediaRejected("video metadata is incomplete")
    if duration > max_seconds:
        raise MediaRejected("video is longer than the analysis limit")
    if width * height > max_pixels:
        raise MediaRejected("video resolution is over the analysis limit")
    turn = next((abs(int(d.get("rotation", 0))) for d in stream.get("side_data_list", []) if "rotation" in d), 0)
    if turn in (90, 270):
        width, height = height, width

    side = similarity.FRAME
    if duration <= 600:
        step = max(duration / max_frames, 0.25)
        raw = _run(["ffmpeg", "-v", "error", "-threads", "1", *_SAFE, "-i", path, "-an", "-sn", "-vf",
                    f"fps={1 / step:.6f},scale={side}:{side}:flags=area,format=gray", "-frames:v", str(max_frames + 8),
                    "-f", "rawvideo", "pipe:1"], 600)
    else:  # long videos: seek to fewer positions instead of decoding everything
        count = 24
        step = duration / count
        raw = b"".join(
            _run(["ffmpeg", "-v", "error", "-threads", "1", *_SAFE, "-ss", f"{i * step:.3f}", "-i", path, "-an", "-sn",
                  "-vf", f"scale={side}:{side}:flags=area,format=gray", "-frames:v", "1", "-f", "rawvideo", "pipe:1"], 60)
            for i in range(count)
        )
    frames = np.frombuffer(raw, dtype=np.uint8)
    frames = frames[: len(frames) // (side * side) * side * side].reshape(-1, side, side)
    if not len(frames):
        raise MediaRejected("no decodable frames")
    poster = _run(["ffmpeg", "-v", "error", "-threads", "1", *_SAFE, "-ss", f"{duration * 0.1:.3f}", "-i", path, "-an",
                   "-vf", f"scale='min({THUMB_SIDE},iw)':-2", "-frames:v", "1", "-f", "image2pipe", "-c:v", "png",
                   "pipe:1"], 60)
    thumb = None
    if poster:
        with Image.open(io.BytesIO(poster), formats=["PNG"]) as image:
            thumb = encode_thumb(image.convert("RGB"))
    created = str(info.get("format", {}).get("tags", {}).get("creation_time", ""))[:19] or None
    return MediaInfo(width, height, round(duration, 2), None, created, None,
                     similarity.VideoSignature(duration, step, frames).pack(), thumb)
