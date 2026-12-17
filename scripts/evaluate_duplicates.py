"""Measure the visual duplicate detector on real photos and videos.

    python scripts/evaluate_duplicates.py <cache dir> [--json out.json]

Downloads (once, into the cache dir) 90 photographs from picsum.photos and five short clips from Intel's
sample-videos repository, derives labelled copies from them and prints precision and recall.
Photos are split by index: even ones were used to choose the thresholds, odd ones are the held-out test
set that docs/DUPLICATE_DETECTION.md reports.
"""

from __future__ import annotations

import io
import itertools
import json
import random
import subprocess
import sys
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import numpy as np  # noqa: E402
from PIL import Image, ImageDraw, ImageEnhance, ImageOps  # noqa: E402

from app.services import media, similarity  # noqa: E402

CACHE = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/dup-data")
CLIPS = ["people-detection", "car-detection", "face-demographics-walking", "head-pose-face-detection-female", "store-aisle-detection"]
CLIP_URL = "https://github.com/intel-iot-devkit/sample-videos/raw/master/{}.mp4"


def fetch(url: str, path: Path) -> Path | None:
    if not path.exists():
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            path.write_bytes(urllib.request.urlopen(request, timeout=90).read())
        except OSError as exc:
            print("skip", url, exc)
            return None
    return path


def photos() -> list[Image.Image]:
    out = []
    for i in range(10, 200, 2):
        path = fetch(f"https://picsum.photos/id/{i}/1500/1000.jpg", CACHE / f"p{i}.jpg")
        if path:
            out.append(Image.open(path).convert("RGB"))
        if len(out) == 90:
            break
    return out


def coded(image: Image.Image, fmt: str = "JPEG", **options) -> Image.Image:
    buffer = io.BytesIO()
    image.save(buffer, fmt, **options)
    return Image.open(io.BytesIO(buffer.getvalue())).convert("RGB")


def scaled(image: Image.Image, factor: float) -> Image.Image:
    return image.resize((round(image.width * factor), round(image.height * factor)), Image.Resampling.LANCZOS)


def cropped(image: Image.Image, share: float, rng: random.Random) -> Image.Image:
    w, h = image.size
    left, top = rng.uniform(0, share) * w, rng.uniform(0, share) * h
    return image.crop((round(left), round(top), round(left + (1 - share) * w), round(top + (1 - share) * h)))


def framed(image: Image.Image) -> Image.Image:
    canvas = Image.new("RGB", (image.width, round(image.height * 1.3)), "black")
    canvas.paste(image, (0, round(image.height * 0.15)))
    return canvas


#: name -> (expected class, transformation)
VARIANTS = {
    "jpeg quality 60": ("identical", lambda im, r: coded(im, quality=60)),
    "jpeg quality 25": ("identical", lambda im, r: coded(im, quality=25)),
    "half size": ("identical", lambda im, r: coded(scaled(im, 0.5), quality=85)),
    "quarter size": ("identical", lambda im, r: coded(scaled(im, 0.25), quality=80)),
    "chat app (960 px, q70, twice)": ("identical", lambda im, r: coded(coded(scaled(im, 0.64), quality=70), quality=70)),
    "converted to PNG": ("identical", lambda im, r: coded(im, "PNG")),
    "converted to WebP": ("identical", lambda im, r: coded(im, "WEBP", quality=70)),
    "brightness +15%": ("same", lambda im, r: coded(ImageEnhance.Brightness(im).enhance(1.15), quality=85)),
    "colour filter": ("same", lambda im, r: coded(ImageEnhance.Color(im).enhance(0.3), quality=85)),
    "black and white": ("same", lambda im, r: coded(ImageOps.grayscale(im).convert("RGB"), quality=85)),
    "crop 5%": ("same", lambda im, r: coded(cropped(im, 0.05, r), quality=85)),
    "crop 15%": ("same", lambda im, r: coded(cropped(im, 0.15, r), quality=85)),
    "rotated 90 degrees": ("same", lambda im, r: coded(im.transpose(Image.Transpose.ROTATE_90), quality=85)),
    "mirrored": ("same", lambda im, r: coded(ImageOps.mirror(im), quality=85)),
    "screenshot with bars": ("same", lambda im, r: coded(framed(scaled(im, 0.6)), "PNG")),
}


def classify(a: similarity.ImageSignature, b: similarity.ImageSignature) -> tuple[str, dict]:
    pairs = similarity.shortlist([a, b])
    if not pairs:
        return "none", {}
    match = similarity.compare_images(a, b, pairs[0][2])
    return (match.category if match else "none"), similarity.measure(a, b, pairs[0][2])


def document(seed: int) -> Image.Image:
    """A page of text: same layout, different words. Classic false-positive trap."""
    rng = random.Random(seed)
    page = Image.new("RGB", (900, 1200), "white")
    draw = ImageDraw.Draw(page)
    draw.text((80, 60), f"Report {seed}", fill="black", font_size=40)
    for line in range(34):
        words = " ".join("".join(rng.choices("abcdefghijklmnopqrstuvwxyz", k=rng.randint(2, 10))) for _ in range(9))
        draw.text((80, 140 + line * 29), words[:68], fill="black", font_size=20)
    return page


def interface(seed: int) -> Image.Image:
    """Two screenshots of the same app showing different content."""
    rng = random.Random(seed)
    page = Image.new("RGB", (1280, 800), (245, 246, 250))
    draw = ImageDraw.Draw(page)
    draw.rectangle((0, 0, 220, 800), fill=(22, 24, 48))
    for row in range(9):
        draw.rounded_rectangle((250, 90 + row * 76, 1250, 150 + row * 76), 10, fill="white")
        draw.ellipse((265, 100 + row * 76, 305, 140 + row * 76), fill=tuple(rng.randrange(256) for _ in range(3)))
        draw.text((330, 105 + row * 76), f"Message {rng.randrange(10**9)}", fill=(30, 30, 60), font_size=24)
    return page


def video_frames(path: Path, gap: float, count: int) -> list[Image.Image]:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"fps={1 / gap},scale=640:360", "-frames:v",
                          str(count), "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"], capture_output=True, check=True).stdout
    size = 640 * 360 * 3
    return [Image.frombytes("RGB", (640, 360), raw[i:i + size]) for i in range(0, len(raw) - size + 1, size)]


def moved(a: Image.Image, b: Image.Image) -> bool:
    """Static-camera frames where nothing moved ARE the same picture, so they are no trap."""
    diff = np.abs(np.asarray(a.convert("L"), dtype=int) - np.asarray(b.convert("L"), dtype=int))
    return float((diff > 25).mean()) > 0.005


def evaluate_images() -> dict:
    originals = photos()
    sign = similarity.image_signature
    base = [sign(im) for im in originals]
    report: dict = {"photos": len(originals), "variants": {}, "traps": {}}
    totals = {half: Counter() for half in ("tuning", "test")}
    for name, (expected, change) in VARIANTS.items():
        seen: dict[str, Counter] = defaultdict(Counter)
        stats = []
        for i, image in enumerate(originals):
            category, signals = classify(base[i], sign(change(image, random.Random(i))))
            half = "test" if i % 2 else "tuning"
            seen[half][category] += 1
            hit = category in ("identical", "near") if expected == "same" else category == "identical"
            totals[half]["dup_found" if category in ("identical", "near") else "dup_missed"] += 1
            if expected == "identical":
                totals[half]["identical_found" if hit else "identical_missed"] += 1
            if signals:
                stats.append((signals["corr"], signals["local"], signals["detail"], -signals["chroma"]))
        report["variants"][name] = dict(seen["test"])
        worst = [round(min(s[k] for s in stats), 3) for k in range(4)] if stats else None
        print(f"{name:32} tuning {dict(seen['tuning'])}  test {dict(seen['test'])}  worst corr/local/detail/-chroma {worst}")

    def trap(name: str, pairs, half_of=None, burst: bool = False) -> None:
        seen: dict[str, Counter] = defaultdict(Counter)
        top = (0.0, 0.0, 0.0)
        for k, (a, b) in enumerate(pairs):
            category, signals = classify(a, b)
            half = half_of(k) if half_of else ("test" if k % 2 else "tuning")
            seen[half][category] += 1
            if category == "identical":
                totals[half]["false_identical"] += 1
            # A burst neighbour may be offered for review ("near") but must never be called the same image.
            if category == "identical" or (category == "near" and not burst):
                totals[half]["false_dup"] += 1
            if signals:
                top = max(top, (round(signals["detail"], 3), round(signals["corr"], 3), round(signals["local"], 3)))
        report["traps"][name] = dict(seen["test"])
        print(f"{name:32} tuning {dict(seen['tuning'])}  test {dict(seen['test'])}  highest detail/corr/local {top}")

    print("--- different pictures that must not be called duplicates")
    for half in (0, 1):
        trap(f"different photos ({'test' if half else 'tuning'} set)", itertools.combinations(base[half::2], 2),
             lambda _k, h=half: "test" if h else "tuning")
    trap("pages of different text", itertools.combinations([sign(document(i)) for i in range(16)], 2))
    trap("screenshots of the same app", itertools.combinations([sign(interface(i)) for i in range(16)], 2))
    for gap in (0.5, 2.0):
        pairs = []
        for clip in CLIPS:
            path = fetch(CLIP_URL.format(clip), CACHE / f"{clip}.mp4")
            if path:
                frames = video_frames(path, gap, 24)
                pairs += [(sign(a), sign(b)) for a, b in zip(frames, frames[1:]) if moved(a, b)]
        trap(f"burst shots, {gap} s apart", pairs, burst=True)
    for half, c in totals.items():
        found, missed = c["dup_found"], c["dup_missed"]
        report[half] = {
            "identical_recall": round(c["identical_found"] / (c["identical_found"] + c["identical_missed"]), 4),
            "duplicate_recall": round(found / (found + missed), 4),
            "identical_precision": round(c["identical_found"] / (c["identical_found"] + c["false_identical"]), 4),
            "duplicate_precision": round(found / (found + c["false_dup"]), 4),
            "false_identical": c["false_identical"], "false_duplicate": c["false_dup"], "missed": missed}
        print(half, report[half])
    return report


def evaluate_videos() -> dict:
    def ff(source: Path, target: str, *options: str) -> Path:
        path = CACHE / target
        if not path.exists():
            subprocess.run(["ffmpeg", "-v", "error", "-y", *options[:0], "-i", str(source), *options, str(path)], check=True)
        return path

    def sign(path: Path) -> similarity.VideoSignature:
        return similarity.VideoSignature.unpack(media.analyse_video(str(path), 10_800, 64, 50_000_000).signature)

    x264 = ("-an", "-c:v", "libx264", "-preset", "veryfast")
    out: dict = {"same": {}, "different": {}}
    clips = {}
    for clip in CLIPS:
        source = fetch(CLIP_URL.format(clip), CACHE / f"{clip}.mp4")
        if not source:
            continue
        clips[f"{clip} 0-20s"] = ff(source, f"{clip}-a.mp4", "-t", "20", *x264, "-crf", "20")
        clips[f"{clip} 20-40s"] = ff(source, f"{clip}-b.mp4", "-ss", "20", "-t", "20", *x264, "-crf", "20")
    signed = {}
    for name, path in clips.items():
        try:
            signed[name] = sign(path)
        except media.MediaRejected:
            pass  # clip is shorter than 20 s
    for name in [n for n in signed if n.endswith("0-20s")]:
        path = clips[name]
        stem = path.stem
        copies = {"low bitrate": ff(path, f"{stem}-low.mp4", *x264, "-crf", "36"),
                  "360p": ff(path, f"{stem}-small.mp4", "-vf", "scale=-2:360", *x264),
                  "MKV container": ff(path, f"{stem}.mkv", "-c", "copy"),
                  "WebM / VP9": ff(path, f"{stem}.webm", "-an", "-c:v", "libvpx-vp9", "-crf", "40", "-b:v", "0", "-deadline", "realtime", "-cpu-used", "8"),
                  "trimmed 5-17 s": ff(path, f"{stem}-cut.mp4", "-ss", "5", "-t", "12", *x264)}
        for label, copy in copies.items():
            match = similarity.compare_videos(signed[name], sign(copy))
            out["same"].setdefault(label, Counter())[match.category if match else "none"] += 1
    for a, b in itertools.combinations(signed, 2):
        match = similarity.compare_videos(signed[a], signed[b])
        label = "other part of the same recording" if a.split()[0] == b.split()[0] else "unrelated recordings"
        out["different"].setdefault(label, Counter())[match.category if match else "none"] += 1
    for kind, rows in out.items():
        for label, counts in rows.items():
            print(f"video {kind:10} {label:34} {dict(counts)}")
    return out


if __name__ == "__main__":
    CACHE.mkdir(parents=True, exist_ok=True)
    result = {"algorithm": similarity.ALGO_VERSION, "images": evaluate_images(), "videos": evaluate_videos()}
    if "--json" in sys.argv:
        Path(sys.argv[sys.argv.index("--json") + 1]).write_text(json.dumps(result, indent=2) + "\n")
