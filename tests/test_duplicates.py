"""Visual duplicates through the real API: upload, background analysis, grouping, review, cleanup, restore."""

import io
import random
import shutil
import subprocess

import pytest
from PIL import Image, ImageDraw, ImageEnhance, ImageOps

from app.models import DupPair, File, MediaPrint, get_session
from tests.conftest import Person, make_app, random_bytes, work


def scene(seed: int, size=(900, 600), shift: int = 0) -> Image.Image:
    """A detailed synthetic "photo": smooth sky, textured ground, random objects. ``shift`` moves one object."""
    rng = random.Random(seed)
    low = Image.frombytes("RGB", (12, 8), bytes(rng.randrange(40, 220) for _ in range(288)))
    image = low.resize(size, Image.Resampling.BICUBIC)
    grain = Image.frombytes("L", (90, 60), rng.randbytes(5400)).resize(size, Image.Resampling.BILINEAR)
    image = Image.blend(image, ImageOps.colorize(grain, "black", "white"), 0.25)
    draw = ImageDraw.Draw(image)
    for i in range(14):
        x, y, r = rng.randrange(size[0]), rng.randrange(size[1]), rng.randrange(20, 110)
        if i == 13:
            x, y, r = 300 + shift, 300, 70
        draw.ellipse((x - r, y - r, x + r, y + r), fill=tuple(rng.randrange(256) for _ in range(3)))
    return image


def encode(image: Image.Image, fmt="JPEG", **options) -> bytes:
    out = io.BytesIO()
    image.save(out, fmt, **options)
    return out.getvalue()


def with_exif(image: Image.Image, orientation: int = 1, **options) -> bytes:
    exif = Image.Exif()
    exif[0x0112], exif[0x010F], exif[0x0110] = orientation, "Canon", "EOS R6"
    return encode(image, exif=exif, quality=92, **options)


def groups(person) -> list[dict]:
    return person.get("/duplicates").json["groups"]


def test_exact_and_visual_copies_are_grouped_and_told_apart(alice):
    photo = scene(1)
    camera = with_exif(photo)
    ids = {
        "DSC_1023.JPG": alice.upload(camera, "DSC_1023.JPG"),
        "copy of DSC.jpg": alice.upload(camera, "copy of DSC.jpg"),
        "IMG-WA0012.jpg": alice.upload(encode(photo.resize((640, 427)), quality=55), "IMG-WA0012.jpg"),
        "Snap_45867.png": alice.upload(encode(photo, "PNG"), "Snap_45867.png"),
        "cropped.jpg": alice.upload(encode(photo.crop((60, 40, 880, 590)), quality=85), "cropped.jpg"),
        "other.jpg": alice.upload(encode(scene(2)), "other.jpg"),
    }
    found = groups(alice)
    main = next(g for g in found if g["category"] == "identical")
    by_name = {m["name"]: m for m in main["members"]}
    assert set(by_name) == {"DSC_1023.JPG", "copy of DSC.jpg", "IMG-WA0012.jpg", "Snap_45867.png"}
    keeper = next(m for m in main["members"] if m["suggested"])
    assert keeper["camera"] == "Canon EOS R6" and keeper["width"] == 900  # best quality with camera metadata
    other_copy = by_name["copy of DSC.jpg" if keeper["name"] == "DSC_1023.JPG" else "DSC_1023.JPG"]
    assert other_copy["relation"] == "exact" and by_name["IMG-WA0012.jpg"]["relation"] == "identical"
    assert "SHA-256" in other_copy["method"]
    near = next(g for g in found if g["category"] == "near")
    assert "cropped.jpg" in {m["name"] for m in near["members"]}
    assert ids["other.jpg"] not in {m["id"] for g in found for m in g["members"]}


def test_review_cleanup_is_explicit_safe_and_reversible(alice, bob):
    data = encode(scene(3), quality=92)
    a, b = alice.upload(data, "a.jpg"), alice.upload(data, "b.jpg")
    c = alice.upload(encode(scene(3).resize((600, 400)), quality=60), "c.jpg")
    group = groups(alice)[0]
    keeper = next(m["id"] for m in group["members"] if m["suggested"])
    rest = [m["id"] for m in group["members"] if not m["suggested"]]
    small = alice.get(f"/files/{c}").json["size"]
    assert group["reclaimable"] == small  # a and b share chunks: deleting one of them frees nothing
    url = f"/duplicates/{group['id']}"
    for keep, remove in (([], [a, b, c]), ([a], []), ([a], [a, b]), ([a], [999])):
        assert alice.post(f"{url}/resolve", keep=keep, remove=remove).status_code == 400
    assert bob.post(f"{url}/resolve", keep=[keeper], remove=rest).status_code == 404 and groups(bob) == []
    alice.post("/shares", file_id=c, who="@bob", role="viewer")
    preview = alice.post(f"{url}/preview", remove=rest).json
    assert preview == {"reclaimable": small, "shared": ["c.jpg"]}
    assert alice.post(f"{url}/resolve", keep=[keeper], remove=rest).status_code == 200
    work(alice.app)
    assert {f["id"] for f in alice.get("/items?view=trash").json["files"]} == set(rest) and groups(alice) == []
    alice.post("/items/restore", files=rest)
    work(alice.app)
    assert len(groups(alice)[0]["members"]) == 3
    assert alice.download(b).data == data


def test_burst_photos_are_never_called_identical(alice):
    for i, shift in enumerate((0, 45, 90)):
        alice.upload(encode(scene(4, shift=shift), quality=92), f"burst{i}.jpg")
    assert all(g["category"] in ("near", "similar") for g in groups(alice))
    assert alice.get("/duplicates").json["reclaimable"] == 0


def test_rotation_by_exif_brightness_and_grey(alice):
    photo = scene(5)
    alice.upload(encode(photo, quality=92), "up.jpg")
    alice.upload(with_exif(photo.transpose(Image.Transpose.ROTATE_90), orientation=6), "phone.jpg")
    alice.upload(encode(ImageEnhance.Brightness(photo).enhance(1.1)), "brighter.jpg")
    alice.upload(encode(ImageOps.grayscale(photo)), "grey.jpg")
    relation = {m["name"]: g["category"] for g in groups(alice) for m in g["members"] if not m["suggested"]}
    assert relation.get("phone.jpg") == "identical" or relation.get("up.jpg") == "identical"
    assert "brighter.jpg" in relation and relation["grey.jpg"] == "near"


def test_dismiss_exclude_and_opt_out(alice, app):
    photo = encode(scene(6))
    folder = alice.post("/folders", name="Raw").json["id"]
    alice.upload(photo, "a.jpg")
    inside = alice.upload(photo, "b.jpg", folder_id=folder)
    alice.patch(f"/folders/{folder}", scan_excluded=True)
    work(app)
    assert groups(alice) == []
    alice.patch(f"/folders/{folder}", scan_excluded=False)
    work(app)
    assert alice.post(f"/duplicates/{groups(alice)[0]['id']}/dismiss").status_code == 200
    alice.post("/duplicates/scan")
    work(app)
    assert groups(alice) == []
    alice.patch("/me", settings={"scan_media": False})
    with app.app_context():
        assert all(p.data is None for p in get_session().query(MediaPrint))  # fingerprints are erased
    assert alice.get(f"/files/{inside}/thumb").status_code == 200  # the thumbnail is not analysis data


def test_fingerprints_die_with_the_file_and_new_version_is_reanalysed(alice, app):
    a = alice.upload(encode(scene(7)), "a.jpg")
    alice.upload(encode(scene(7), quality=50), "b.jpg")
    assert groups(alice)
    alice.upload(encode(scene(8)), "x.jpg", file_id=a)
    assert groups(alice) == []
    alice.post("/items/trash", files=[a])
    alice.post("/items/purge", files=[a])
    with app.app_context():
        assert get_session().query(MediaPrint).count() == 1 and get_session().query(DupPair).count() == 0


def test_exact_duplicates_of_any_type(alice):
    data = random_bytes(30_000, 1)
    alice.upload(data, "report.bin")
    alice.upload(data, "report final.bin")
    group = groups(alice)[0]
    assert group["category"] == "exact" and group["media"] == "file"


def test_hostile_media_is_contained(tmp_path):
    app, _ = make_app(tmp_path, MEDIA_MAX_PIXELS=1_000_000)
    alice = Person(app, "alice")
    bomb = alice.upload(encode(Image.new("L", (6000, 6000)), "PNG"), "bomb.png")
    broken = alice.upload(encode(scene(9))[:4000], "broken.jpg")
    playlist = alice.upload(b"\x00\x00\x00\x18ftypisom" + b"file:///etc/passwd\nhttp://169.254.169.254/" * 20, "evil.mp4")
    for file_id in (bomb, broken, playlist):
        info = alice.get(f"/files/{file_id}").json
        assert info["analysis"] == "failed" and info["analysis_error"], info["name"]
        assert alice.download(file_id).status_code == 200  # the file itself is untouched
    assert alice.get("/duplicates").json["failed"] == 3


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_videos(alice, tmp_path):
    def ff(name: str, *args: str) -> bytes:
        path = tmp_path / name
        subprocess.run(["ffmpeg", "-v", "error", "-y", *args, str(path)], check=True)
        return path.read_bytes()

    source = ("-f", "lavfi", "-i", "mandelbrot=size=640x360:rate=24:end_scale=0.01", "-t", "8")
    original = ff("a.mp4", *source, "-c:v", "libx264", "-pix_fmt", "yuv420p")
    path = str(tmp_path / "a.mp4")
    alice.upload(original, "holiday.mp4")
    alice.upload(original, "renamed.mp4")
    alice.upload(ff("small.webm", "-i", path, "-vf", "scale=320:180", "-c:v", "libvpx-vp9", "-b:v", "200k", "-cpu-used", "8",
                    "-deadline", "realtime"), "from chat.webm")
    alice.upload(ff("cut.mp4", "-ss", "2", "-i", path, "-t", "5", "-c:v", "libx264", "-pix_fmt", "yuv420p"), "cut.mp4")
    other = alice.upload(ff("b.mp4", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24", "-t", "8", "-pix_fmt", "yuv420p"), "other.mp4")
    found = {g["category"]: {m["name"]: m for m in g["members"]} for g in groups(alice)}
    assert set(found["identical"]) == {"holiday.mp4", "renamed.mp4", "from chat.webm"}
    assert found["identical"]["from chat.webm"]["duration"] == pytest.approx(8, abs=0.3)
    assert "cut.mp4" in found["near"] and "shorter cut" in found["near"]["cut.mp4"]["method"]
    assert other not in {m["id"] for g in groups(alice) for m in g["members"]}
    r = alice.get(f"/files/{other}/content?inline=1", headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and r.mimetype == "video/mp4"


def test_storage_numbers_follow_cleanup(alice, app):
    a = alice.upload(encode(scene(10), quality=92), "a.jpg")
    alice.upload(encode(scene(10).resize((500, 333)), quality=60), "b.jpg")
    before = alice.get("/insights").json
    assert before["reclaimable"] > 0 and before["duplicate_files"] == 1
    group = groups(alice)[0]
    alice.post(f"/duplicates/{group['id']}/resolve", keep=[a], remove=[m["id"] for m in group["members"] if m["id"] != a])
    freed = alice.post("/trash/empty").json["freed"]
    assert freed == before["reclaimable"] and alice.get("/insights").json["stored"] == before["stored"] - freed
    with app.app_context():
        assert get_session().query(File).count() == 1
