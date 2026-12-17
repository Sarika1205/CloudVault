"""Duplicate review, the file assistant, storage insights and activity."""

from __future__ import annotations

import re
from collections import Counter
from datetime import timedelta

from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy import Date, cast, func, or_, select
from sqlalchemy.orm import aliased

from app import jobs
from app.access import ancestors, descendants, need_file, need_folder, visible_files
from app.api.drive import changed
from app.models import (
    Activity, Chunk, DupDismissal, DupGroup, DupMember, File, FileVersion, Job, Link, MediaPrint, Passage, Share, UsageDay,
    User, get_session, utcnow,
)
from app.security import ApiError, body, limit, login_required, record
from app.services import drive, external, textindex
from app.services.upload import reclaimable_bytes, stored_bytes

bp = Blueprint("intelligence", __name__, url_prefix="/api")
SAFE = ("exact", "identical")  # only these count as "reclaimable"; similar photos are never suggested


# --- duplicates -------------------------------------------------------------------------------

@bp.get("/duplicates")
@login_required
def duplicates():
    db, user = get_session(), g.user
    rows = db.execute(select(DupGroup, DupMember, File).join(DupMember, DupMember.group_id == DupGroup.id)
                      .join(File, File.id == DupMember.file_id)
                      .where(DupGroup.owner_id == user.id, File.trashed_at.is_(None))
                      .order_by(DupGroup.id, DupMember.suggested.desc(), DupMember.score.desc())).all()
    files = {f.id: f for _, _, f in rows}
    present = {f["id"]: f for f in drive.present(db, list(files.values()), [], user)[0]}
    prints = {p.file_id: p for p in db.execute(
        select(MediaPrint).where(MediaPrint.file_id.in_(list(files)))).scalars()}
    names: dict[int | None, str] = {None: "My Drive"}

    def location(folder_id: int | None) -> str:
        if folder_id not in names:
            names[folder_id] = "My Drive / " + " / ".join(f.name for f in reversed(ancestors(db, folder_id)))
        return names[folder_id]

    groups: dict[int, dict] = {}
    for group, member, file in rows:
        out = groups.setdefault(group.id, {"id": group.id, "media": group.media, "category": group.category,
                                           "score": group.score, "members": []})
        info = prints.get(file.id)
        out["members"].append({
            **present[file.id], "suggested": member.suggested, "relation": member.relation, "score": member.score,
            "method": member.method, "location": location(file.folder_id), "camera": info.camera if info else None,
            "taken_at": info.taken_at if info else None, "sharpness": info.sharpness if info else None})
    ready = [group for group in groups.values() if len(group["members"]) > 1]
    extra: set[int] = set()
    for group in ready:
        ids = [m["id"] for m in group["members"] if not m["suggested"]]
        group["reclaimable"] = reclaimable_bytes(db, ids)
        if group["category"] in SAFE:
            extra.update(ids)
    ready.sort(key=lambda group: -group["reclaimable"])
    pending = db.execute(select(func.count()).select_from(File).where(
        File.owner_id == user.id, File.analysis == "pending", File.trashed_at.is_(None))).scalar_one()
    last = db.execute(select(func.max(Job.finished_at)).where(Job.kind == "scan", Job.user_id == user.id)).scalar_one()
    failed = db.execute(select(func.count()).select_from(MediaPrint).where(
        MediaPrint.owner_id == user.id, MediaPrint.status == "failed")).scalar_one()
    return jsonify(groups=ready, reclaimable=reclaimable_bytes(db, extra), pending=pending,
                   last_scan=drive.iso(last), failed=failed)


@bp.post("/duplicates/scan")
@login_required
def scan_now():
    limit("scan", 20, 600)
    jobs.enqueue("scan", g.user.id, unique=True)
    get_session().commit()
    jobs.wake()
    return jsonify(ok=True), 202


def _group(group_id: int) -> tuple[DupGroup, dict[int, File]]:
    db = get_session()
    group = db.get(DupGroup, group_id)
    if group is None or group.owner_id != g.user.id:
        raise ApiError(404, "stale", "This group changed after a new scan. Refresh the page.")
    files = db.execute(select(File).join(DupMember, DupMember.file_id == File.id)
                       .where(DupMember.group_id == group_id, File.trashed_at.is_(None))).scalars()
    return group, {f.id: f for f in files}


@bp.post("/duplicates/<int:group_id>/preview")
@login_required
def preview_cleanup(group_id: int):
    """What exactly would happen: real bytes freed, and which files are shared with someone."""
    _, files = _group(group_id)
    remove = [i for i in body(remove=list)["remove"] if type(i) is int and i in files]
    db = get_session()
    shared = set(db.execute(select(Share.file_id).where(Share.file_id.in_(remove))).scalars())
    shared |= set(db.execute(select(Link.file_id).where(Link.file_id.in_(remove), Link.revoked_at.is_(None))).scalars())
    return jsonify(reclaimable=reclaimable_bytes(db, remove), shared=[files[i].name for i in shared])


@bp.post("/duplicates/<int:group_id>/resolve")
@login_required
def resolve(group_id: int):
    """Move the copies the user selected to the trash. At least one copy must stay; nothing is purged."""
    group, files = _group(group_id)
    category = group.category
    data = body(keep=list, remove=list)
    if not all(type(i) is int for i in (*data["keep"], *data["remove"])):
        raise ApiError(400, "invalid", "Invalid selection.")
    keep, remove = set(data["keep"]), set(data["remove"])
    if not remove or not keep or keep & remove or not (keep | remove) <= set(files):
        raise ApiError(400, "invalid", "Choose at least one copy to keep and one to remove.")
    chosen = [files[i] for i in sorted(remove)]
    places = {(f.owner_id, f.folder_id) for f in chosen}
    drive.trash(get_session(), chosen, [])
    record("duplicates.cleaned", f"{len(chosen)} copies", category=category, kept=len(keep))
    jobs.enqueue("scan", g.user.id, unique=True)
    changed(*places)
    return jsonify(trashed=sorted(remove), days=current_app.config["TRASH_DAYS"])


@bp.post("/duplicates/<int:group_id>/dismiss")
@login_required
def dismiss(group_id: int):
    """Remember that these files are not duplicates of each other."""
    group, files = _group(group_id)
    db, ids = get_session(), sorted(files)
    known = {(d.file_a, d.file_b) for d in db.execute(
        select(DupDismissal).where(DupDismissal.owner_id == g.user.id)).scalars()}
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if (a, b) not in known:
                db.add(DupDismissal(owner_id=g.user.id, file_a=a, file_b=b))
    db.delete(group)
    jobs.enqueue("scan", g.user.id, unique=True)
    db.commit()
    jobs.wake()
    return jsonify(ok=True)


# --- assistant --------------------------------------------------------------------------------

_SUMMARY = re.compile(r"\b(summar\w*|tl;?dr|overview|key points|gist)\b", re.I)
_STORAGE = re.compile(r"\b(storage|space|quota|full|biggest|largest|free up|dedup\w*|duplicates?)\b", re.I)
_FIND = re.compile(r"^\s*(please\s+)?(find|show|list|where|which|open|get|search)\b", re.I)
_WHEN = {"today": 1, "yesterday": 2, "this week": 7, "last week": 14, "this month": 31, "last month": 62, "this year": 366}
_KINDS = {"photo": "image", "image": "image", "picture": "image", "screenshot": "image", "video": "video", "clip": "video",
          "song": "audio", "audio": "audio", "music": "audio", "pdf": "document", "zip": "archive", "archive": "archive"}
_FILLER = {textindex.stem(w) for w in (*_KINDS, "today", "yesterday", "this", "week", "month", "year", "last", "related")}


def _allowed_files(data: dict) -> list[File]:
    """Files in scope that the user may read right now. Every retrieval starts from this list."""
    db = get_session()
    query = select(File).where(visible_files(db, g.user))
    if data["files"]:
        query = query.where(File.id.in_([need_file(i, g.user).id for i in data["files"][:50] if type(i) is int]))
    elif data["folder_id"]:
        need_folder(data["folder_id"], g.user)
        query = query.where(File.folder_id.in_(descendants(db, [data["folder_id"]])))
    return list(db.execute(query.order_by(File.modified_at.desc()).limit(5000)).scalars())


def _by_name(question: str, files: list[File]) -> list[File]:
    """Rank files by filename overlap, narrowed by kinds and dates mentioned in the question."""
    low = question.lower()
    kinds = {kind for word, kind in _KINDS.items() if re.search(rf"\b{word}s?\b", low)}
    days = next((d for phrase, d in _WHEN.items() if phrase in low), None)
    words = set(textindex.terms(question)) - _FILLER
    out = []
    for file in files:
        if (kinds and file.kind not in kinds) or (days and file.modified_at < utcnow() - timedelta(days=days)):
            continue
        name = set(textindex.terms(re.sub(r"[_\-.]+", " ", file.name)))
        overlap = len(words & name) / len(words) if words else 0
        category = 0.3 if file.category and textindex.stem(file.category.lower()) in words else 0
        if overlap or category or ((kinds or days) and not words):
            out.append((overlap + category, file))
    out.sort(key=lambda pair: (-pair[0], -pair[1].modified_at.timestamp()))
    return [f for _, f in out[:12]]


def _size(count: float) -> str:
    value = float(count)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def _storage_answer() -> str:
    data = storage_numbers(g.user)
    top = sorted(data["by_kind"], key=lambda k: -k["bytes"])[:2]
    saved = max(data["logical"] - data["stored"], 0)
    lines = [f"You are using {_size(data['stored'])} of {_size(data['quota'])}. All versions of your files add up to "
             f"{_size(data['logical'])}, so deduplication is saving {_size(saved)}."]
    if top:
        lines.append("Most of it is " + " and ".join(f"{k['kind']} files ({_size(k['bytes'])})" for k in top) + ".")
    if data["largest"]:
        lines.append(f"Your largest file is “{data['largest'][0]['name']}” ({_size(data['largest'][0]['size'])}).")
    if data["reclaimable"]:
        lines.append(f"Reviewing duplicate copies could free {_size(data['reclaimable'])}.")
    if data["trash"]:
        lines.append(f"Emptying the trash would free {_size(data['trash'])}.")
    return " ".join(lines)


@bp.post("/assistant")
@login_required
def assistant():
    """Answer from the user's own files.

    Retrieval and quoting always run on this server. Excerpts go to the configured AI provider only
    when the user switched that on; whatever it returns is shown next to the excerpts it was given.
    """
    limit("assistant", 60, 600)
    data = body(question=str, files=(list, []), folder_id=(int, None))
    question = data["question"].strip()[:1000]
    if not question:
        raise ApiError(400, "empty", "Ask a question first.")
    db, config, keyring = get_session(), current_app.config, current_app.extensions["keyring"]
    scoped = bool(data["files"] or data["folder_id"])
    summary = bool(_SUMMARY.search(question))
    wants_files = bool(_FIND.match(question)) and not summary
    if not scoped and not summary and not wants_files and _STORAGE.search(question):
        return jsonify(answer=_storage_answer(), mode="local", provider=None, note=None, sources=[], files=[],
                       links=["/insights"])
    files = _allowed_files(data)
    by_id = {f.id: f for f in files}
    named = _by_name(question, files)
    if summary and not scoped:
        topic = [f for f in named if f.kind in ("document", "code")]
        files = topic[:1] or [f for f in files if f.kind == "document"][:1]
    hits = textindex.load_passages(db, keyring, [f.id for f in files])
    if summary:
        chosen, context = textindex.summarise(hits), hits[:14]
    else:
        chosen = context = textindex.rank(question, hits)
    # Permissions may have changed while we were reading: check again before anything leaves the server.
    allowed = set(db.execute(select(File.id).where(visible_files(db, g.user), File.id.in_(list(by_id)))).scalars())
    chosen = [h for h in chosen if h.file_id in allowed]
    context = [h for h in context if h.file_id in allowed]

    answer, mode, note = None, "local", None
    if external.ai_enabled(config) and g.user.settings.get("ai_external") and context and not wants_files:
        try:
            answer = external.ask_model(
                config, question, [f"({by_id[h.file_id].name}, {h.locator}) {h.text}" for h in context])
            mode, chosen = "ai", context
        except external.ExternalError as exc:
            current_app.logger.warning("AI provider failed: %s", exc)
            note = "The AI provider is not available right now, so this is quoted directly from your files."
    sources = [{"n": i, "file_id": h.file_id, "name": by_id[h.file_id].name, "locator": h.locator,
                "quote": h.text if summary and mode == "local" else textindex.best_sentences(question, h.text)}
               for i, h in enumerate(chosen, 1)]
    if wants_files:  # files that talk about the topic count as results too
        matches = list({f.id: f for f in (*named, *(by_id[h.file_id] for h in chosen))}.values())[:12]
    else:
        matches = [] if summary else named[:4]
    if answer is None and wants_files and matches:
        answer = f"I found {len(matches)} matching file{'s' if len(matches) != 1 else ''}."
    elif answer is None and sources:
        answer = (f"These sentences carry most of “{sources[0]['name']}”:" if summary else
                  f"The closest passages come from {len({s['file_id'] for s in sources})} of your files:")
    elif answer is None and matches:
        answer = "I found no matching text, but these files have a related name."
    elif answer is None:
        unread = sum(f.analysis == "pending" for f in by_id.values())
        answer = "I could not find anything about that in the files you can access." + (
            f" {unread} files are still being read, so try again shortly." if unread else "")
    return jsonify(answer=answer, mode=mode, provider=external.ai_label(config) if mode == "ai" else None, note=note,
                   sources=sources, files=drive.present(db, matches, [], g.user)[0], links=[])


@bp.get("/files/<int:file_id>/insight")
@login_required
def file_insight(file_id: int):
    """Summary, entities, category, better name and related documents for one file."""
    file = need_file(file_id, g.user)
    db, keyring = get_session(), current_app.extensions["keyring"]
    hits = textindex.load_passages(db, keyring, [file.id])
    if not hits:
        return jsonify(summary=[], entities={}, category=file.category, suggested_name=None, related=[])
    text = "\n".join(h.text for h in hits)
    keywords = {t for t, _ in Counter(textindex.terms(text)).most_common(25) if not t.isdigit()}
    others = db.execute(select(File).where(visible_files(db, g.user), File.id != file.id,
                                           File.id.in_(select(Passage.file_id))).limit(400)).scalars().all()
    bags: dict[int, set] = {}
    for hit in textindex.load_passages(db, keyring, [f.id for f in others], 3000):
        bags.setdefault(hit.file_id, set()).update(textindex.terms(hit.text))
    scored = sorted(((len(keywords & bags.get(f.id, set())) / max(len(keywords), 1), f) for f in others),
                    key=lambda pair: -pair[0])
    return jsonify(
        summary=[{"text": h.text, "locator": h.locator} for h in textindex.summarise(hits, 4)],
        entities=textindex.entities(text[:200_000]), category=file.category,
        suggested_name=textindex.suggest_name(text[:2000], file.name) if file.owner_id == g.user.id else None,
        related=[{"id": f.id, "name": f.name, "kind": f.kind} for score, f in scored[:4] if score >= 0.3])


# --- insights ---------------------------------------------------------------------------------

def storage_numbers(user: User) -> dict:
    """All numbers come from metadata rows; nothing here is an estimate."""
    db, own = get_session(), File.owner_id == user.id
    live = File.trashed_at.is_(None)
    logical = int(db.execute(select(func.coalesce(func.sum(FileVersion.size), 0))
                             .join(File, File.id == FileVersion.file_id).where(own)).scalar_one())
    trash_ids = list(db.execute(select(File.id).where(own, File.trashed_at.is_not(None))).scalars())
    copies = set(db.execute(
        select(DupMember.file_id).join(DupGroup, DupGroup.id == DupMember.group_id).join(File, File.id == DupMember.file_id)
        .where(DupGroup.owner_id == user.id, DupGroup.category.in_(SAFE), DupMember.suggested.is_(False), live)).scalars())
    kinds = db.execute(select(File.kind, func.sum(File.size), func.count()).where(own, live).group_by(File.kind)).all()
    largest = list(db.execute(select(File).where(own, live).order_by(File.size.desc()).limit(8)).scalars())
    return {
        "stored": stored_bytes(db, user.id), "logical": logical, "quota": drive.quota_of(user),
        "files": sum(n for _, _, n in kinds),
        "chunks": db.execute(select(func.count()).select_from(Chunk).where(Chunk.owner_id == user.id)).scalar_one(),
        "by_kind": [{"kind": k, "bytes": int(b), "count": n} for k, b, n in kinds],
        "largest": drive.present(db, largest, [], user)[0], "trash": reclaimable_bytes(db, trash_ids),
        "trash_files": len(trash_ids), "reclaimable": reclaimable_bytes(db, copies), "duplicate_files": len(copies),
        "old_versions": db.execute(select(func.count()).select_from(FileVersion).join(File, File.id == FileVersion.file_id)
                                   .where(own, FileVersion.id != File.version_id)).scalar_one(),
    }


@bp.get("/insights")
@login_required
def insights():
    db, user, now = get_session(), g.user, utcnow()
    out = storage_numbers(user)
    own, live = File.owner_id == user.id, File.trashed_at.is_(None)
    folders: dict[str, int] = {}
    for folder_id, size in db.execute(
            select(File.folder_id, func.sum(File.size)).where(own, live).group_by(File.folder_id)).all():
        name = ancestors(db, folder_id)[-1].name if folder_id else "Not in a folder"
        folders[name] = folders.get(name, 0) + int(size)
    out["by_folder"] = [{"name": n, "bytes": b} for n, b in sorted(folders.items(), key=lambda kv: -kv[1])[:8]]
    idle = now - timedelta(days=180)
    inactive = list(db.execute(select(File).where(own, live, File.modified_at < idle,
                                                  or_(File.opened_at.is_(None), File.opened_at < idle))
                               .order_by(File.size.desc()).limit(8)).scalars())
    out["inactive"] = drive.present(db, inactive, [], user)[0]
    days = list(db.execute(select(UsageDay).where(UsageDay.user_id == user.id,
                                                  UsageDay.day > now.date() - timedelta(days=90))
                           .order_by(UsageDay.day)).scalars())
    out["growth"] = [{"day": d.day.isoformat(), "logical": d.logical, "stored": d.stored} for d in days]
    postgres = db.get_bind().dialect.name == "postgresql"
    day = cast(Activity.created_at, Date) if postgres else func.date(Activity.created_at)
    rows = db.execute(select(day, Activity.action, func.count()).where(
        Activity.owner_id == user.id, Activity.created_at > now - timedelta(days=30),
        Activity.action.in_(("file.uploaded", "file.received", "version.added", "file.downloaded", "link.downloaded")))
        .group_by(day, Activity.action)).all()
    traffic: dict[str, dict] = {}
    for when, action, count in rows:
        slot = traffic.setdefault(str(when), {"day": str(when), "up": 0, "down": 0})
        slot["down" if "downloaded" in action else "up"] += count
    out["traffic"] = [traffic[k] for k in sorted(traffic)]
    out["forecast"] = None
    span = (days[-1].day - days[0].day).days if days else 0
    if span >= 7 and days[-1].stored > days[0].stored:
        rate = (days[-1].stored - days[0].stored) / span
        out["forecast"] = {"per_day": int(rate), "based_on_days": span,
                           "days_left": int(max(out["quota"] - out["stored"], 0) / rate)}
    return jsonify(out)


# --- activity ---------------------------------------------------------------------------------

@bp.get("/activity")
@login_required
def activity():
    """Own space, plus what this user did elsewhere. ``file_id`` narrows it to one file."""
    db, before = get_session(), request.args.get("before", None, int)
    actor = aliased(User)
    query = select(Activity, actor).outerjoin(actor, actor.id == Activity.actor_id).where(Activity.scope == "drive")
    if file_id := request.args.get("file_id", None, int):
        need_file(file_id, g.user)
        query = query.where(Activity.file_id == file_id)
    elif request.args.get("others") == "1":
        query = query.where(Activity.owner_id == g.user.id, or_(Activity.actor_id != g.user.id, Activity.actor_id.is_(None)))
    else:
        query = query.where(or_(Activity.owner_id == g.user.id, Activity.actor_id == g.user.id))
    if before:
        query = query.where(Activity.id < before)
    rows = db.execute(query.order_by(Activity.id.desc()).limit(50)).all()
    return jsonify(
        events=[{"id": a.id, "action": a.action, "target": a.target, "file_id": a.file_id, "folder_id": a.folder_id,
                 "meta": {k.rstrip("_"): v for k, v in a.meta.items()}, "at": drive.iso(a.created_at),
                 "actor": {"id": u.id, "name": u.label, "me": u.id == g.user.id} if u else None} for a, u in rows],
        next=rows[-1][0].id if len(rows) == 50 else None)
