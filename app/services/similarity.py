"""Visual similarity of images and videos. Pure NumPy/Pillow, no I/O, no external service.

Three stages:

1. **Shortlist.** A 64-bit pHash, a 64-bit dHash and a blurred 16x16 luminance vector are compared
   in all eight rotations/mirrorings, and against centre crops. This is cheap (matrix products).
2. **Verification.** Each shortlisted pair is aligned (is one a crop of the other?) and compared as
   96x96 luminance images with normalised correlation plus *local* structural similarity.
3. **Detail check.** Before anything is called "identical", the worst few blocks of a 192x192 image
   must agree too. This separates "same photo, recompressed" (every region agrees) from "next photo
   of the burst" or "same app, other screenshot" (a few small regions differ).

Thresholds were calibrated with ``scripts/evaluate_duplicates.py``; see docs/DUPLICATE_DETECTION.md.
The result is a probability statement about appearance, never proof: only SHA-256 proves equality.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field

import numpy as np
from PIL import Image

#: Increase whenever signatures or thresholds change: stored fingerprints are then recomputed.
ALGO_VERSION = 1

SIDE = 96
DETAIL = 192
COLOR = 8
FRAME = 32
BLOCK = 8

ORDER = {"exact": 3, "identical": 2, "near": 1, "similar": 0}


@dataclass(frozen=True)
class Thresholds:
    """Decision limits, see docs/DUPLICATE_DETECTION.md for how each was chosen."""

    shortlist_phash: int = 18
    shortlist_corr: float = 0.72
    identical_corr: float = 0.985
    identical_local: float = 0.80
    identical_chroma: float = 26.0
    identical_detail: float = 0.80
    graphic_flat: float = 0.35
    near_corr: float = 0.93
    near_local: float = 0.30
    similar_corr: float = 0.80
    similar_local: float = 0.10
    min_contrast: float = 4.0
    video_identical: float = 0.97
    video_identical_low: float = 0.90
    video_near: float = 0.93
    video_near_low: float = 0.75
    video_similar: float = 0.80
    video_identical_motion: float = 0.85
    video_near_motion: float = 0.60


DEFAULT = Thresholds()


@dataclass(frozen=True)
class Match:
    category: str  # identical | near | similar
    score: float  # 0..1, shown to people as a percentage
    method: str


# --- signatures -------------------------------------------------------------------------------

@dataclass
class ImageSignature:
    gray: np.ndarray  # SIDE x SIDE uint8
    color: np.ndarray  # COLOR x COLOR x 3 uint8
    aspect: float  # width / height
    detail_z: bytes  # zlib(DETAIL x DETAIL uint8, 6 significant bits); unpacked only when needed
    vec16: np.ndarray = field(init=False)
    phash: np.ndarray = field(init=False)  # 8 orientations of 64-bit hashes
    crops16: np.ndarray = field(init=False)  # centre regions, so that crops and framed copies are shortlisted

    def __post_init__(self) -> None:
        views = orientations(self.gray)
        self.vec16 = np.stack([_unit(_shrink(v, 16)) for v in views])
        self.phash = np.array([phash(v) for v in views], dtype=np.uint64)
        image = Image.fromarray(np.ascontiguousarray(self.gray))
        self.crops16 = np.stack([_unit(_box(image, (1 - w) / 2, (1 - h) / 2, w, h, 16)) for w, h in _CENTRES])

    @property
    def detail(self) -> np.ndarray:
        return np.frombuffer(zlib.decompress(self.detail_z), dtype=np.uint8).reshape(DETAIL, DETAIL)

    def pack(self) -> bytes:
        small = zlib.compress(self.gray.tobytes() + self.color.tobytes(), 6)
        return b"I" + struct.pack("<fI", self.aspect, len(small)) + small + self.detail_z

    @classmethod
    def unpack(cls, blob: bytes) -> "ImageSignature":
        aspect, length = struct.unpack("<fI", blob[1:9])
        raw = np.frombuffer(zlib.decompress(blob[9:9 + length]), dtype=np.uint8)
        cut = SIDE * SIDE
        return cls(raw[:cut].reshape(SIDE, SIDE), raw[cut:].reshape(COLOR, COLOR, 3), aspect, blob[9 + length:])


@dataclass
class VideoSignature:
    duration: float
    step: float  # seconds between sampled frames
    frames: np.ndarray  # N x FRAME x FRAME uint8

    def pack(self) -> bytes:
        return b"V" + struct.pack("<ffH", self.duration, self.step, len(self.frames)) + zlib.compress(
            self.frames.tobytes(), 6)

    @classmethod
    def unpack(cls, blob: bytes) -> "VideoSignature":
        duration, step, count = struct.unpack("<ffH", blob[1:11])
        frames = np.frombuffer(zlib.decompress(blob[11:]), dtype=np.uint8).reshape(count, FRAME, FRAME)
        return cls(duration, step, frames)


def image_signature(image: Image.Image) -> ImageSignature:
    """``image`` must already be upright (EXIF orientation applied) and RGB."""
    def resized(side: int) -> Image.Image:
        return image.resize((side, side), Image.Resampling.BOX if min(image.size) >= side else Image.Resampling.BILINEAR)

    small = resized(SIDE)
    return ImageSignature(
        np.asarray(small.convert("L")),
        np.asarray(small.resize((COLOR, COLOR), Image.Resampling.BOX)),
        image.width / image.height,
        zlib.compress((np.asarray(resized(DETAIL).convert("L")) & 0xFC).tobytes(), 6),
    )


#: Centre regions (width, height) that stand in for "the other picture is a crop of this one".
_CENTRES = ((0.86, 0.86), (0.77, 1.0), (1.0, 0.77))


def orientations(gray: np.ndarray) -> list[np.ndarray]:
    """The four rotations, then the four rotations of the mirror image."""
    flipped = np.fliplr(gray)
    return [np.rot90(gray, k) for k in range(4)] + [np.rot90(flipped, k) for k in range(4)]


_DCT = np.cos(np.pi * (2 * np.arange(32)[None, :] + 1) * np.arange(9)[:, None] / 64)


def phash(gray: np.ndarray) -> int:
    """Classic 64-bit perceptual hash: sign of the low DCT frequencies (without DC row/column)."""
    coeffs = (_DCT @ _shrink(gray, 32) @ _DCT.T)[1:9, 1:9]
    bits = (coeffs > np.median(coeffs)).ravel()
    return int.from_bytes(np.packbits(bits).tobytes(), "big")


def _shrink(gray: np.ndarray, side: int) -> np.ndarray:
    image = Image.fromarray(np.ascontiguousarray(gray))
    return np.asarray(image.resize((side, side), Image.Resampling.BOX), dtype=np.float32)


def _unit(values: np.ndarray) -> np.ndarray:
    flat = values.astype(np.float32).ravel()
    flat = flat - flat.mean()
    norm = float(np.linalg.norm(flat))
    return flat / norm if norm > 1e-3 else flat * 0


# --- images -----------------------------------------------------------------------------------

def shortlist(signatures: list[ImageSignature], limits: Thresholds = DEFAULT,
              fresh: set[int] | None = None) -> list[tuple[int, int, int]]:
    """Candidate pairs ``(i, j, orientation of i)``, computed in blocks so memory stays flat.

    With ``fresh`` only pairs that involve at least one of those indexes are considered.
    """
    n = len(signatures)
    if n < 2 or (fresh is not None and not fresh):
        return []
    rows = list(range(n)) if fresh is None else sorted(fresh)
    upright = np.stack([s.vec16[0] for s in signatures])
    centres = np.stack([s.crops16 for s in signatures])
    hashes = np.array([s.phash[0] for s in signatures], dtype=np.uint64)
    is_fresh = np.zeros(n, dtype=bool)
    is_fresh[rows] = True
    out: list[tuple[int, int, int]] = []
    for lo in range(0, len(rows), 128):
        block = rows[lo:lo + 128]
        vecs = np.stack([signatures[r].vec16 for r in block])
        corr = np.einsum("iov,jv->ioj", vecs, upright, optimize=True)
        crop = np.maximum(np.einsum("icv,jv->icj", centres[block], upright, optimize=True).max(axis=1),
                          np.einsum("iv,jcv->icj", upright[block], centres, optimize=True).max(axis=1))
        corr[:, 0] = np.maximum(corr[:, 0], crop)
        dist = np.bitwise_count(np.stack([signatures[r].phash for r in block])[:, :, None] ^ hashes[None, None, :])
        # Strong hash agreement may rescue weak correlation; rank orientations by both signals.
        best = (corr + (32 - dist.astype(np.float32)) / 64).argmax(axis=1)
        a, b = np.indices(best.shape)
        good = (corr[a, best, b] >= limits.shortlist_corr) | (dist[a, best, b] <= limits.shortlist_phash)
        for r, c in zip(*np.nonzero(good)):
            i, j = block[r], int(c)
            if i < j or (i > j and not is_fresh[j]):  # report every pair once
                out.append((i, j, int(best[r, c])))
    return out


def _ncc(a: np.ndarray, b: np.ndarray) -> float:
    return float(_unit(a) @ _unit(b))


def _box(image: Image.Image, x: float, y: float, w: float, h: float, side: int) -> np.ndarray:
    """Resample the relative region (x, y, w, h) of ``image`` to ``side`` x ``side``."""
    iw, ih = image.size
    x, y = min(max(x, 0), 1 - w), min(max(y, 0), 1 - h)
    box = (x * iw, y * ih, min((x + w) * iw, iw), min((y + h) * ih, ih))
    return np.asarray(image.resize((side, side), Image.Resampling.BILINEAR, box=box), dtype=np.float32)


def _align(big: np.ndarray, small: np.ndarray, ratio: float) -> tuple[float, tuple[float, float, float, float]]:
    """Find the region of ``big`` that looks most like ``small``.

    ``ratio`` is aspect(small)/aspect(big), so only scale and position are free.
    Returns ``(correlation, (x, y, width, height))`` in relative coordinates.
    """
    image = Image.fromarray(np.ascontiguousarray(big))
    target24 = _unit(_shrink(small, 24))
    wide, tall = min(1.0, ratio), min(1.0, 1 / ratio)
    best = (-1.0, 0.0, 0.0, 1.0)
    for scale in (1.0, 0.95, 0.9, 0.85, 0.8, 0.72):
        w, h = wide * scale, tall * scale
        xs = np.linspace(0, 1 - w, 1 if w > 0.995 else 5)
        ys = np.linspace(0, 1 - h, 1 if h > 0.995 else 5)
        for x in xs:
            for y in ys:
                value = float(_unit(_box(image, x, y, w, h, 24)) @ target24)
                if value > best[0]:
                    best = (value, float(x), float(y), scale)
    target = _unit(small)

    def full(x: float, y: float, scale: float) -> float:
        return float(_unit(_box(image, x, y, wide * scale, tall * scale, SIDE)) @ target)

    coarse, x, y, scale = best
    value = full(x, y, scale)
    if coarse < 0.75:  # hopeless: do not spend time on fine tuning
        return value, (x, y, wide * scale, tall * scale)
    step = 0.04
    while step > 0.002:
        moved = False
        for dx, dy, ds in ((step, 0, 0), (-step, 0, 0), (0, step, 0), (0, -step, 0), (0, 0, step), (0, 0, -step),
                           (-step / 2, -step / 2, step), (step / 2, step / 2, -step)):
            ns = min(max(scale + ds, 0.6), 1.0)
            nx = min(max(x + dx, 0.0), 1 - wide * ns)
            ny = min(max(y + dy, 0.0), 1 - tall * ns)
            candidate = full(nx, ny, ns)
            if candidate > value + 1e-5:
                value, x, y, scale, moved = candidate, nx, ny, ns, True
        if not moved:
            step /= 2
    return value, (x, y, wide * scale, tall * scale)


def block_similarity(a: np.ndarray, b: np.ndarray, damping: float = 20.0) -> np.ndarray:
    """SSIM-style structure agreement of every 8x8 block, sorted ascending.

    Global brightness/contrast changes are removed first; ``damping`` hides compression noise in flat areas.
    """
    a, b = a.astype(np.float32), b.astype(np.float32)
    b = (b - b.mean()) * ((a.std() + 1e-3) / (b.std() + 1e-3)) + a.mean()
    n = len(a) // BLOCK

    def blocks(m: np.ndarray) -> np.ndarray:
        return m.reshape(n, BLOCK, n, BLOCK).swapaxes(1, 2).reshape(n * n, -1)

    ba, bb = blocks(a), blocks(b)
    ma, mb = ba.mean(1), bb.mean(1)
    cov = ((ba - ma[:, None]) * (bb - mb[:, None])).mean(1)
    return np.sort(((2 * ma * mb + 6.5) * (2 * cov + damping))
                   / ((ma**2 + mb**2 + 6.5) * (ba.var(1) + bb.var(1) + damping)))


def local_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """10th percentile over blocks: a burst photo agrees almost everywhere, except where something moved."""
    return float(np.percentile(block_similarity(a, b), 10))


def detail_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """Mean of the worst 1% of blocks at the finer resolution."""
    scores = block_similarity(a, b, damping=60.0)
    return float(scores[:max(len(scores) // 100, 1)].mean())


def flat_share(detail: np.ndarray) -> float:
    """Share of perfectly flat blocks: high for screenshots, scans and graphics, low for photographs."""
    n = DETAIL // BLOCK
    blocks = detail.reshape(n, BLOCK, n, BLOCK).swapaxes(1, 2).reshape(n * n, -1)
    return float((np.ptp(blocks, axis=1) <= 4).mean())


def _chroma_gap(a: ImageSignature, b: ImageSignature, orientation: int) -> float:
    """Largest colour difference (brightness removed) over an 8x8 grid, ignoring the worst 5% of cells."""
    def chroma(rgb: np.ndarray) -> np.ndarray:
        rgb = rgb.astype(np.float32)
        return rgb - rgb.mean(axis=2, keepdims=True)

    turned = np.rot90(np.fliplr(a.color) if orientation >= 4 else a.color, orientation % 4)
    return float(np.percentile(np.abs(chroma(turned) - chroma(b.color)).max(axis=2), 95))


def measure(a: ImageSignature, b: ImageSignature, orientation: int) -> dict:
    """All verification signals of one pair (``orientation`` brings ``a`` into the frame of ``b``)."""
    turned = orientations(a.gray)[orientation]
    aspect_a = 1 / a.aspect if orientation % 2 else a.aspect
    ratio = b.aspect / aspect_a
    corr, box, swap = _ncc(turned, b.gray), (0.0, 0.0, 1.0, 1.0), False
    if corr < 0.985 or abs(ratio - 1) > 0.03:
        for big, small, rel, swapped in ((turned, b.gray, ratio, False), (b.gray, turned, 1 / ratio, True)):
            value, found = _align(big, small, rel)
            if value > corr + 0.002:
                corr, box, swap = value, found, swapped

    def region(view_a: np.ndarray, view_b: np.ndarray, side: int) -> tuple[np.ndarray, np.ndarray]:
        big, small = (view_b, view_a) if swap else (view_a, view_b)
        return _box(Image.fromarray(np.ascontiguousarray(big)), *box, side), small

    cover = box[2] * box[3]
    out = {"corr": corr, "local": local_similarity(*region(turned, b.gray, SIDE)), "cover": cover, "detail": 0.0,
           "chroma": _chroma_gap(a, b, orientation), "contrast": min(float(a.gray.std()), float(b.gray.std()))}
    if corr >= 0.95 and cover >= 0.94:
        out["detail"] = detail_similarity(*region(orientations(a.detail)[orientation], b.detail, DETAIL))
    return out


def compare_images(a: ImageSignature, b: ImageSignature, orientation: int = 0,
                   limits: Thresholds = DEFAULT) -> Match | None:
    m = measure(a, b, orientation)
    if m["contrast"] < limits.min_contrast:
        return None  # blank pages and flat colours carry no evidence
    turned = ", rotated or mirrored" if orientation else ""
    if (m["corr"] >= limits.identical_corr and m["local"] >= limits.identical_local
            and m["detail"] >= limits.identical_detail and m["chroma"] <= limits.identical_chroma and m["cover"] >= 0.94):
        return Match("identical", _scale(m["corr"] * 0.5 + m["local"] * 0.5, 0.88, 1.0, 0.95, 1.0),
                     f"structure match{turned}")
    # In screenshots and documents a few changed letters ARE the difference, so "almost equal" means little.
    graphic = min(flat_share(a.detail), flat_share(b.detail)) >= limits.graphic_flat
    if m["corr"] >= limits.near_corr and m["local"] >= limits.near_local and not graphic:
        reason = "cropped copy" if m["cover"] < 0.94 else (
            "colour edit" if m["chroma"] > limits.identical_chroma else "same scene, small differences")
        return Match("near", _scale(m["corr"], limits.near_corr, 1.0, 0.80, 0.94), reason + turned)
    if m["corr"] >= limits.similar_corr and m["local"] >= limits.similar_local:
        return Match("similar", _scale(m["corr"], limits.similar_corr, 1.0, 0.55, 0.79), f"similar layout{turned}")
    return None


def _scale(value: float, lo: float, hi: float, out_lo: float, out_hi: float) -> float:
    share = min(max((value - lo) / (hi - lo), 0.0), 1.0)
    return round(out_lo + share * (out_hi - out_lo), 4)


# --- videos -----------------------------------------------------------------------------------

def _frame_vectors(sig: VideoSignature) -> tuple[np.ndarray, np.ndarray]:
    flat = sig.frames.reshape(len(sig.frames), -1).astype(np.float32)
    useful = flat.std(axis=1) >= 8  # fades and black frames match everything: ignore them
    flat -= flat.mean(axis=1, keepdims=True)
    norms = np.linalg.norm(flat, axis=1, keepdims=True)
    return flat / np.maximum(norms, 1e-3), useful


def compare_videos(a: VideoSignature, b: VideoSignature, limits: Thresholds = DEFAULT) -> Match | None:
    """Compare frame sequences over time; one or two look-alike frames are never enough."""
    if a.duration < b.duration:
        a, b = b, a
    va, ua = _frame_vectors(a)
    vb, ub = _frame_vectors(b)
    if ua.sum() < 3 or ub.sum() < 3:
        return None
    sim = vb @ va.T  # frames of b x frames of a
    raw_a, raw_b = (x.frames.reshape(len(x.frames), -1).astype(np.float32) for x in (a, b))
    times_b = np.arange(len(vb)) * b.step

    def pairs(offset: float) -> tuple[np.ndarray, np.ndarray]:
        index = np.rint((times_b + offset) / a.step).astype(int)
        ok = (index >= 0) & (index < len(va))
        ok[ok] &= ua[index[ok]]
        ok &= ub
        return np.nonzero(ok)[0], index[ok]

    def at(offset: float) -> np.ndarray:
        return sim[pairs(offset)]

    def motion(offset: float) -> float:
        """Correlation of what *changes* over time, with the static background removed."""
        rows, cols = pairs(offset)
        da, db = raw_a[cols], raw_b[rows]
        da, db = da - da.mean(axis=0), db - db.mean(axis=0)
        norm = float(np.linalg.norm(da) * np.linalg.norm(db))
        return float((da * db).sum()) / norm if norm > 1e-3 else 0.0

    same_length = abs(a.duration - b.duration) <= max(0.6, 0.02 * a.duration)
    slack = a.duration - b.duration
    offsets = np.arange(0.0, slack + 0.26, 0.25) if not same_length else np.arange(-0.5, 0.51, 0.25)
    need = max(3, int(0.6 * ub.sum()))
    tries = [(float(np.median(v)), v, float(o)) for o in offsets if len(v := at(float(o))) >= need]
    if not tries:
        return None
    median, values, offset = max(tries, key=lambda t: t[0])
    low, moving = float(np.percentile(values, 10)), motion(offset)
    if (same_length and median >= limits.video_identical and low >= limits.video_identical_low
            and moving >= limits.video_identical_motion):
        return Match("identical", _scale(median, limits.video_identical, 1.0, 0.95, 1.0),
                     f"{len(values)} frames match in order")
    if median >= limits.video_near and low >= limits.video_near_low and moving >= limits.video_near_motion:
        share = b.duration / max(a.duration, 1e-6)
        what = "edited copy" if same_length else f"shorter cut, {share:.0%} of the full video"
        return Match("near", _scale(median, limits.video_near, 1.0, 0.80, 0.94), what)
    if median >= limits.video_similar:
        return Match("similar", _scale(median, limits.video_similar, 1.0, 0.55, 0.79), "similar scenes")
    return None
