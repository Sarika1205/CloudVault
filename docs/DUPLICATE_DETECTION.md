# Duplicate detection

CloudVault finds duplicates at two levels:

1. **Byte level (automatic, invisible).** Files are split into content-defined chunks and every chunk
   is stored once per user. Two copies of the same file, or two versions that share most of their
   bytes, cost the storage of their unique chunks only. Nothing has to be reviewed.
2. **File level (reviewed by the user).** The *Duplicates* page groups files that are the same or look
   the same - exact copies, re-encoded photos, rotated or cropped copies, shorter cuts of a video - and
   suggests which copy to keep. Nothing is ever deleted automatically.

This document covers level 2. Code: `app/services/similarity.py` (signatures and decisions),
`app/services/duplicates.py` (grouping), `app/jobs.py` (`analyse` and `scan` jobs). Evaluation:
`scripts/evaluate_duplicates.py`, results in [`duplicate-evaluation.json`](duplicate-evaluation.json).

## Categories

| Category | Meaning | Evidence |
| --- | --- | --- |
| `exact` | Identical bytes | Equal SHA-256 of the whole file. The only category that is proof. |
| `identical` | Same picture or video, different file | Re-encoded, resized, converted format, rotated or mirrored. |
| `near` | Same picture with an edit | Cropped, colour or brightness change, letterboxed screenshot; for video a shorter cut or edited copy. |
| `similar` | Looks alike, probably different | Same layout or scene. Shown for information, never suggested for removal. |

All visual categories are probability statements about appearance. The UI shows the category, a
score and the reason (for example "cropped copy, rotated or mirrored").

## Pipeline

1. **Fingerprint (once per file version).** After an upload is stored, the `analyse` job decrypts the
   file to a temporary file and, for images and videos, builds a signature that is stored in
   `media_prints` (thumbnails shown in the UI are encrypted with the owner's key and kept in object
   storage):
   * **Images** (EXIF orientation applied first): a 96x96 greyscale thumbnail, an 8x8 colour
     thumbnail, the aspect ratio, and a 192x192 "detail" image with 6 significant bits.
   * **Videos**: up to `VIDEO_FRAMES` (default 64) small frames sampled evenly along the timeline
     with ffmpeg, plus duration and sampling step.
2. **Shortlist (cheap).** A 64-bit perceptual hash (DCT), a blurred 16x16 luminance vector and
   centre crops are compared against every other image of the same owner, in all eight
   rotations/mirrorings, using matrix products in blocks so memory stays flat. Only pairs whose
   pHash distance is at most 18 bits or whose correlation is at least 0.72 go on.
3. **Verify (per pair).** The pair is aligned (one may be a crop of the other) and compared on the
   96x96 images with normalised cross-correlation (`corr`) plus a block-wise, SSIM-style local
   structure score (`local`). A colour gap (`chroma`) and the share of the frame covered by the
   alignment (`cover`) are measured too.
4. **Detail check.** Before a pair is called `identical`, the *worst* 8x8 blocks of the 192x192
   detail images must also agree. This separates "same photo, recompressed" (every region agrees)
   from "next photo of a burst" or "same app, other screenshot" (a few small regions differ).
5. **Group.** Exact (SHA-256) relations and the stored visual pairs form *star* clusters around the
   best copy, ranked by resolution, presence of camera metadata, file size, sharpness and age. Every
   member is related to the suggested keeper directly; chains (A~B, B~C, therefore A~C) are not
   followed, because that is how scanners end up suggesting deletion of unrelated photos.

New fingerprints are compared with everything else once (`compared` flag), and results are cached
in `dup_pairs`, so a rescan only does new work. Pairs the user dismissed are remembered in
`dup_dismissals`. Detection is strictly per owner.

### Decision rules (images)

Default thresholds (`Thresholds` in `similarity.py`):

| Result | Rule |
| --- | --- |
| no match | Either image is almost flat (contrast < 4): blank pages carry no evidence. |
| `identical` | `corr >= 0.985`, `local >= 0.80`, `detail >= 0.80`, `chroma <= 26`, `cover >= 0.94` |
| `near` | `corr >= 0.93` and `local >= 0.30`, and the pair is not a flat graphic (screenshot or document with >= 35 % flat area, where a few changed letters *are* the difference) |
| `similar` | `corr >= 0.80` and `local >= 0.10` |

### Decision rules (videos)

Frame sequences are compared over time, trying offsets in 0.25 s steps so a shorter cut can be found
inside a longer video. Fades and black frames are ignored, and one or two look-alike frames are never
enough: at least 60 % of the shorter video's useful frames must line up. A motion score - the
correlation of what changes between frames, with the static background removed - keeps two
recordings from the same fixed camera apart.

| Result | Rule (median / 10th-percentile frame similarity, motion) |
| --- | --- |
| `identical` | Same length, median >= 0.97, low >= 0.90, motion >= 0.85 |
| `near` | median >= 0.93, low >= 0.75, motion >= 0.60 |
| `similar` | median >= 0.80 |

## Evaluation

`scripts/evaluate_duplicates.py` downloads 90 photographs (picsum.photos) and five short clips
(Intel's public sample-videos repository), derives labelled copies, and measures the detector:

```bash
pip install -r requirements.txt      # ffmpeg must be on PATH for the video part
python scripts/evaluate_duplicates.py /tmp/dup-data --json docs/duplicate-evaluation.json
```

Photos are split by index: **even photos were used to choose the thresholds, odd photos are the
held-out test set.** The numbers below are from the test set (45 photos) of the committed run,
`algorithm` version 1.

### Copies that should be found

| Variant | Expected | identical | near | similar | missed |
| --- | --- | ---: | ---: | ---: | ---: |
| JPEG quality 60 | identical | 45 | | | |
| JPEG quality 25 | identical | 45 | | | |
| Half size | identical | 45 | | | |
| Quarter size | identical | 32 | 13 | | |
| Chat app (960 px, q70, twice) | identical | 45 | | | |
| Converted to PNG | identical | 45 | | | |
| Converted to WebP | identical | 45 | | | |
| Brightness +15 % | duplicate | 32 | 13 | | |
| Colour filter | duplicate | 28 | 17 | | |
| Black and white | duplicate | 20 | 25 | | |
| Crop 5 % | duplicate | | 43 | 2 | |
| Crop 15 % | duplicate | | 37 | 2 | 6 |
| Rotated 90 degrees | duplicate | 45 | | | |
| Mirrored | duplicate | 45 | | | |
| Screenshot with bars | duplicate | | 43 | 2 | |

### Pairs that must not be called duplicates

| Trap | none | similar | near | identical |
| --- | ---: | ---: | ---: | ---: |
| Different photos (990 pairs among the 45 test photos) | 983 | 7 | 0 | 0 |
| Pages of different text (60 pairs) | 5 | 55 | 0 | 0 |
| Screenshots of the same app (60 pairs) | 0 | 60 | 0 | 0 |
| Burst shots 0.5 s apart | 4 | 11 | 15 | 0 |
| Burst shots 2.0 s apart | 12 | 18 | 8 | 0 |

Trap pairs are split between the tuning and test halves; the table shows the test half. Burst
neighbours may be offered for review as `near`, but must never be called `identical`.

### Summary (held-out test set)

| Metric | Value |
| --- | ---: |
| Identical recall | 95.9 % |
| Duplicate recall (identical or near) | 98.2 % |
| Identical precision | 100 % |
| Duplicate precision | 100 % |
| False "identical" | 0 |
| False "duplicate" | 0 |
| Missed copies | 12 |

The tuning half scored 96.5 % / 96.2 % recall with the same 100 % precision.

### Videos

| Copy of a 20 s clip (5 clips) | Result |
| --- | --- |
| Low bitrate, 360p, MKV remux, WebM/VP9 re-encode | identical (5/5 each) |
| Trimmed to 5-17 s | near (5/5) |
| Other 20 s of the same recording | similar 4, none 1 |
| Unrelated recordings (40 pairs) | none (40/40) |

## Limitations

* The evaluation set is small (90 photos, 5 clips) and synthetic in its edits; real libraries
  contain harder cases (heavy filters, collages, memes with captions).
* Heavy crops (15 % per side and more) are sometimes missed by design: precision is preferred over
  recall, since a false "duplicate" may lead a user to delete a photo they wanted.
* Comparison is all-pairs within a user's shortlist; very large libraries (hundreds of thousands of
  images) would need an approximate nearest-neighbour index.
* When signatures or thresholds change, bump `ALGO_VERSION`; stored fingerprints are then
  recomputed.
