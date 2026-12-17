"""Turn fingerprints into reviewable duplicate groups. Strictly per owner; nothing is ever deleted here."""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from app.access import descendants
from app.models import DupDismissal, DupGroup, DupMember, DupPair, File, Folder, MediaPrint, User
from app.services import similarity
from app.services.similarity import ALGO_VERSION, ORDER, Match

EXACT = Match("exact", 1.0, "identical bytes (SHA-256)")


def scan_candidates(db: Session, owner: User) -> list[File]:
    """Live files of the owner, minus excluded folders and kinds."""
    excluded = db.execute(
        select(Folder.id).where(Folder.owner_id == owner.id, Folder.scan_excluded.is_(True))
    ).scalars().all()
    skip = set(descendants(db, list(excluded), include_trashed=True))
    skip_kinds = set(owner.settings.get("scan_skip_kinds", []))
    files = db.execute(select(File).where(File.owner_id == owner.id, File.trashed_at.is_(None))).scalars().all()
    return [f for f in files if f.folder_id not in skip and f.kind not in skip_kinds]


def quality(file: File, print_: MediaPrint | None) -> tuple:
    """Ranking for "suggested copy": resolution, camera metadata, bytes, sharpness, then the older file."""
    if print_ is None:
        return (0, 0, file.size, 0.0, -file.created_at.timestamp())
    original = bool(print_.camera) + bool(print_.taken_at)
    return (print_.width * print_.height, original, file.size, print_.sharpness or 0.0, -file.created_at.timestamp())


def exact_relations(files: list[File]) -> dict[tuple[int, int], Match]:
    """Pairs with equal SHA-256, keyed by ``(smaller id, larger id)``."""
    by_hash: dict[str, list[int]] = defaultdict(list)
    for file in files:
        if file.size > 0 and file.sha256:
            by_hash[file.sha256].append(file.id)
    return {(min(a, b), max(a, b)): EXACT for same in by_hash.values() for i, a in enumerate(same) for b in same[i + 1:]}


def compare_new_media(db: Session, owner: User, prints: dict[int, MediaPrint]) -> None:
    """Compare fingerprints that were never compared with everything else, and remember the results."""
    ready = [p for p in prints.values() if p.data and p.status == "ready"]
    new = {p.file_id for p in ready if not p.compared}
    if not new:
        return
    db.execute(delete(DupPair).where(DupPair.owner_id == owner.id, or_(DupPair.file_a.in_(new), DupPair.file_b.in_(new))))

    def save(a: int, b: int, match: Match | None) -> None:
        if match:
            db.add(DupPair(owner_id=owner.id, file_a=min(a, b), file_b=max(a, b), category=match.category,
                           score=match.score, method=match.method))

    images = [p for p in ready if p.media == "image"]
    if any(p.file_id in new for p in images):
        signatures = [similarity.ImageSignature.unpack(p.data) for p in images]
        fresh = {i for i, p in enumerate(images) if p.file_id in new}
        for i, j, orientation in similarity.shortlist(signatures, fresh=fresh):
            save(images[i].file_id, images[j].file_id, similarity.compare_images(signatures[i], signatures[j], orientation))
    videos = [(p.file_id, similarity.VideoSignature.unpack(p.data)) for p in ready if p.media == "video"]
    for i, (a, sig_a) in enumerate(videos):
        for b, sig_b in videos[i + 1:]:
            if a in new or b in new:
                save(a, b, similarity.compare_videos(sig_a, sig_b))
    for print_ in ready:
        print_.compared = True
    db.flush()


def cluster(files: list[File], prints: dict[int, MediaPrint],
            relations: dict[tuple[int, int], Match]) -> list[tuple[str, list[tuple[File, str, float, str]]]]:
    """Star clusters around the best copy.

    Every member is related to the suggested keeper *directly*. Chaining (A~B, B~C, so A~C) is
    avoided on purpose: that is how scanners end up suggesting deletion of unrelated photos.
    """
    neighbours: dict[int, dict[int, Match]] = defaultdict(dict)
    for (a, b), match in relations.items():
        neighbours[a][b] = match
        neighbours[b][a] = match
    ranked = sorted((f for f in files if f.id in neighbours), key=lambda f: quality(f, prints.get(f.id)), reverse=True)
    groups = []
    used: set[int] = set()
    for levels in (("exact", "identical"), ("near",), ("similar",)):
        pool = [f for f in ranked if f.id not in used]
        taken: set[int] = set()
        for keeper in pool:
            if keeper.id in taken:
                continue
            members = [(f, m) for f in pool
                       if f.id not in taken and (m := neighbours[keeper.id].get(f.id)) and m.category in levels]
            if not members:
                continue
            taken.add(keeper.id)
            taken.update(f.id for f, _ in members)
            worst = min((m for _, m in members), key=lambda m: ORDER[m.category]).category
            groups.append((worst, [(keeper, worst if len(members) == 1 else members[0][1].category, 1.0, "suggested copy")]
                           + [(f, m.category, m.score, m.method) for f, m in members]))
            used.update(f.id for f, _ in members)  # the keeper still represents its cluster in looser levels
    return groups


def rescan(db: Session, owner: User) -> int:
    """Recompute and store all groups of one owner; returns the number of groups."""
    prints = {p.file_id: p for p in db.execute(
        select(MediaPrint).where(MediaPrint.owner_id == owner.id, MediaPrint.algo == ALGO_VERSION)).scalars()}
    visual = owner.settings.get("scan_media", True)
    if visual:
        compare_new_media(db, owner, prints)
    files = scan_candidates(db, owner)
    ids = {f.id for f in files}
    dismissed = {(d.file_a, d.file_b) for d in db.execute(
        select(DupDismissal).where(DupDismissal.owner_id == owner.id)).scalars()}
    relations = {}
    if visual:
        for pair in db.execute(select(DupPair).where(DupPair.owner_id == owner.id)).scalars():
            if pair.file_a in ids and pair.file_b in ids:
                relations[pair.file_a, pair.file_b] = Match(pair.category, pair.score, pair.method)
    relations.update(exact_relations(files))
    groups = cluster(files, prints, {pair: match for pair, match in relations.items() if pair not in dismissed})
    old = select(DupGroup.id).where(DupGroup.owner_id == owner.id)
    db.execute(delete(DupMember).where(DupMember.group_id.in_(old)))
    db.execute(delete(DupGroup).where(DupGroup.owner_id == owner.id))
    for category, members in groups:
        kinds = {f.kind for f, *_ in members}
        media = kinds.pop() if len(kinds) == 1 and kinds <= {"image", "video"} else "file"
        group = DupGroup(owner_id=owner.id, media=media, category=category, algo=ALGO_VERSION,
                         score=min(score for _, _, score, _ in members))
        db.add(group)
        db.flush()
        for index, (file, relation, score, method) in enumerate(members):
            db.add(DupMember(group_id=group.id, file_id=file.id, suggested=index == 0, relation=relation,
                             score=score, method=method))
    db.commit()
    return len(groups)
