"""Files and folders: listing, search, organising, versions, trash, content, resumable uploads, realtime."""

from __future__ import annotations

import io
import os
import re
import uuid
import zipfile
from datetime import timedelta
from urllib.parse import quote

from flask import Blueprint, Response, current_app, g, jsonify, request, stream_with_context
from sqlalchemy import delete, func, or_, select

from app import jobs
from app.access import (
    RANK, ancestors, audience, descendants, need_file, need_folder, role_of, shared_roots, visible_files,
)
from app.models import (
    Chunk, Comment, File, FileChunk, FileVersion, Folder, Link, MediaPrint, Share, Star, Upload, User, get_session, utcnow,
)
from app.security import ApiError, body, limit, login_required, not_found, record
from app.services import drive, maintenance
from app.services.crypto import CryptoError
from app.services.download import stream_version, verify_version
from app.services.media import INLINE
from app.services.storage import StorageError, thumb_key
from app.services.upload import delete_files, reclaimable_bytes, stored_bytes

bp = Blueprint("drive", __name__, url_prefix="/api")
PAGE = 120
SORTS = {"name": func.lower(File.name), "size": File.size, "kind": File.kind, "created": File.created_at,
         "modified": File.modified_at}


def services():
    ext = current_app.extensions
    return ext["object_store"], ext["keyring"]


def changed(*places: tuple[int, int | None], file_id: int | None = None) -> None:
    """Commit, then tell everyone who can see these places."""
    db = get_session()
    db.commit()
    jobs.wake()
    for owner_id, folder_id in set(places):
        current_app.extensions["events"].publish(
            audience(db, owner_id, folder_id, file_id), "drive", folder_id=folder_id, file_id=file_id)


# --- listing ----------------------------------------------------------------------------------

@bp.get("/items")
@login_required
def items():
    """One endpoint for every view: drive, recent, starred, shared, by-me, trash and search."""
    db, user, args = get_session(), g.user, request.args
    view = args.get("view", "drive")
    page = max(args.get("page", 0, int) or 0, 0)
    folder_id = args.get("folder", None, int)
    crumbs, role, folders = [], "owner", []
    files_q = select(File)
    folder_q = select(Folder)
    role_map: dict = {}

    if view == "drive" and folder_id:
        folder = need_folder(folder_id, user)
        role = role_of(user, folder)
        for step in ancestors(db, folder_id):
            if step.owner_id != user.id and role_of(user, step) is None:
                break  # never reveal names above the shared folder
            crumbs.insert(0, {"id": step.id, "name": step.name})
        trashed = folder.trashed_at is not None
        files_q = files_q.where(File.folder_id == folder_id, File.trashed_at.is_not(None) if trashed else File.trashed_at.is_(None))
        folder_q = folder_q.where(Folder.parent_id == folder_id,
                                  Folder.trashed_at.is_not(None) if trashed else Folder.trashed_at.is_(None))
    elif view == "drive":
        files_q = files_q.where(File.owner_id == user.id, File.folder_id.is_(None), File.trashed_at.is_(None))
        folder_q = folder_q.where(Folder.owner_id == user.id, Folder.parent_id.is_(None), Folder.trashed_at.is_(None))
    elif view == "recent":
        files_q = files_q.where(visible_files(db, user))
        folder_q = None
    elif view == "starred":
        mine = select(Star).where(Star.user_id == user.id).subquery()
        files_q = files_q.join(mine, mine.c.file_id == File.id).where(visible_files(db, user))
        folder_q = folder_q.join(mine, mine.c.folder_id == Folder.id).where(Folder.trashed_at.is_(None))
    elif view == "shared":
        shared_folders, shared_files = shared_roots(db, user)
        role_map = {**{("d", k): v for k, v in shared_folders.items()}, **{("f", k): v for k, v in shared_files.items()}}
        files_q = files_q.where(File.id.in_(list(shared_files)), File.trashed_at.is_(None))
        folder_q = folder_q.where(Folder.id.in_(list(shared_folders)), Folder.trashed_at.is_(None))
    elif view == "by-me":
        live = or_(Link.expires_at.is_(None), Link.expires_at > utcnow()) & Link.revoked_at.is_(None)
        for_files = select(Share.file_id).where(Share.file_id.is_not(None)).union(
            select(Link.file_id).where(Link.file_id.is_not(None), live))
        for_folders = select(Share.folder_id).where(Share.folder_id.is_not(None)).union(
            select(Link.folder_id).where(Link.folder_id.is_not(None), live))
        files_q = files_q.where(File.owner_id == user.id, File.id.in_(for_files), File.trashed_at.is_(None))
        folder_q = folder_q.where(Folder.owner_id == user.id, Folder.id.in_(for_folders), Folder.trashed_at.is_(None))
    elif view == "trash":
        files_q = files_q.where(File.owner_id == user.id, File.trashed_at.is_not(None), File.trash_root_id.is_(None))
        folder_q = folder_q.where(Folder.owner_id == user.id, Folder.trashed_at.is_not(None), Folder.trash_root_id.is_(None))
    elif view == "search":
        files_q = files_q.where(visible_files(db, user))
        folder_q = folder_q.where(Folder.owner_id == user.id, Folder.trashed_at.is_(None))
        if folder_id:
            need_folder(folder_id, user)
            tree = descendants(db, [folder_id])
            files_q, folder_q = files_q.where(File.folder_id.in_(tree)), folder_q.where(Folder.parent_id.in_(tree))
    else:
        raise ApiError(400, "invalid", "Unknown view.")

    filtered = False
    if text := args.get("q", "").strip()[:200]:
        for word in text.lower().split():
            pattern = "%" + re.sub(r"([\\%_])", r"\\\1", word) + "%"
            files_q = files_q.where(func.lower(File.name).like(pattern, escape="\\"))
            folder_q = folder_q.where(func.lower(Folder.name).like(pattern, escape="\\")) if folder_q is not None else None
    if kinds := [k for k in args.get("kind", "").split(",") if k]:
        files_q, filtered = files_q.where(File.kind.in_(kinds)), True
    if owner := args.get("owner"):
        condition = File.owner_id == user.id if owner == "me" else File.owner_id != user.id
        files_q, filtered = files_q.where(condition), True
    if (days := args.get("days", None, int)) and 0 < days < 36500:
        files_q, filtered = files_q.where(File.modified_at > utcnow() - timedelta(days=days)), True
    if args.get("shared") == "1":
        files_q, filtered = files_q.where(or_(
            File.id.in_(select(Share.file_id).where(Share.file_id.is_not(None))),
            File.id.in_(select(Link.file_id).where(Link.file_id.is_not(None), Link.revoked_at.is_(None))))), True

    sort = args.get("sort") or ("modified" if view in ("recent", "search") else "name")
    if sort not in SORTS:
        raise ApiError(400, "invalid", "Unknown sort order.")
    down = args.get("dir", "desc" if sort == "modified" else "asc") == "desc"
    column = File.trashed_at if view == "trash" and not args.get("sort") else SORTS[sort]
    total = db.execute(select(func.count()).select_from(files_q.subquery())).scalar_one()
    files = list(db.execute(
        files_q.order_by(column.desc() if down else column, File.id).offset(page * PAGE).limit(PAGE)).scalars())
    if folder_q is not None and page == 0 and not filtered:
        by = Folder.modified_at if sort == "modified" else Folder.created_at if sort == "created" else func.lower(Folder.name)
        folders = list(db.execute(folder_q.order_by(by.desc() if down else by).limit(500)).scalars())
        if view == "starred":
            folders = [f for f in folders if role_of(user, f)]

    def item_role(item):
        if view == "drive":
            return role
        return role_map.get(("d" if isinstance(item, Folder) else "f", item.id)) or role_of(user, item) or "viewer"

    out_files, out_folders = drive.present(db, files, folders, user, item_role)
    return jsonify(files=out_files, folders=out_folders, total=total, next=page + 1 if (page + 1) * PAGE < total else None,
                   crumbs=crumbs, role=role)


@bp.get("/folders/tree")
@login_required
def folder_tree():
    """Every folder the user can move things into (flat list; the client nests it)."""
    db = get_session()
    own = db.execute(select(Folder).where(Folder.owner_id == g.user.id, Folder.trashed_at.is_(None))
                     .order_by(func.lower(Folder.name)).limit(5000)).scalars()
    return jsonify(folders=[{"id": f.id, "parent_id": f.parent_id, "name": f.name} for f in own])


@bp.get("/files/<int:file_id>")
@login_required
def file_details(file_id: int):
    """Everything the details panel shows, including the real chunk layout."""
    db, user = get_session(), g.user
    file = need_file(file_id, user)
    role = role_of(user, file)
    files, _ = drive.present(db, [file], [], user, lambda _: role)
    versions = db.execute(select(FileVersion, User).outerjoin(User, User.id == FileVersion.created_by)
                          .where(FileVersion.file_id == file.id).order_by(FileVersion.number.desc())).all()
    info = db.execute(select(MediaPrint).where(MediaPrint.file_id == file.id)).scalar_one_or_none()
    out = {
        **files[0], "sha256": file.sha256, "opened_at": drive.iso(file.opened_at),
        "versions": [{"id": v.id, "number": v.number, "size": v.size, "at": drive.iso(v.created_at), "sha256": v.sha256,
                      "by": u.label if u else None, "current": v.id == file.version_id} for v, u in versions],
        "camera": info.camera if info else None, "taken_at": info.taken_at if info else None,
        "analysis_error": info.error if info else None,
        "path": [{"id": f.id, "name": f.name} for f in reversed(ancestors(db, file.folder_id))] if role == "owner" else [],
    }
    if role == "owner":
        chunks = db.execute(
            select(Chunk.size, Chunk.reference_count, Chunk.hash).join(FileChunk, FileChunk.chunk_id == Chunk.id)
            .where(FileChunk.version_id == file.version_id).order_by(FileChunk.chunk_order).limit(400)).all()
        out["chunks"] = [{"size": s, "refs": r, "hash": h[:8]} for s, r, h in chunks]
        out["unique_bytes"] = reclaimable_bytes(db, [file.id])
    return jsonify(out)


# --- create and organise ------------------------------------------------------------------------

@bp.post("/folders")
@login_required
def create_folder():
    data = body(name=str, parent_id=(int, None))
    db = get_session()
    parent = need_folder(data["parent_id"], g.user, "editor") if data["parent_id"] else None
    owner_id = parent.owner_id if parent else g.user.id
    if parent is not None and len(ancestors(db, parent.id)) >= 50:
        raise ApiError(400, "too_deep", "Folders cannot be nested deeper than 50 levels.")
    parent_id = parent.id if parent else None
    folder = Folder(owner_id=owner_id, created_by=g.user.id, parent_id=parent_id,
                    name=drive.free_name(db, owner_id, parent_id, drive.clean_name(data["name"]), Folder))
    db.add(folder)
    db.flush()
    record("folder.created", folder.name, owner_id=owner_id, folder_id=folder.id)
    changed((owner_id, parent_id))
    return jsonify(id=folder.id, name=folder.name), 201


@bp.patch("/files/<int:file_id>")
@login_required
def rename_file(file_id: int):
    name = drive.clean_name(body(name=str)["name"])
    file = need_file(file_id, g.user, "editor")
    old, file.name = file.name, drive.free_name(get_session(), file.owner_id, file.folder_id, name, File, file.id)
    record("file.renamed", file.name, owner_id=file.owner_id, file_id=file.id, folder_id=file.folder_id, old=old)
    changed((file.owner_id, file.folder_id), file_id=file.id)
    return jsonify(name=file.name)


@bp.patch("/folders/<int:folder_id>")
@login_required
def update_folder(folder_id: int):
    data = body(name=(str, None), scan_excluded=(bool, None))
    folder = need_folder(folder_id, g.user, "editor")
    if data["name"] is not None:
        old = folder.name
        folder.name = drive.free_name(get_session(), folder.owner_id, folder.parent_id, drive.clean_name(data["name"]),
                                      Folder, folder.id)
        record("folder.renamed", folder.name, owner_id=folder.owner_id, folder_id=folder.id, old=old)
    if data["scan_excluded"] is not None:
        need_folder(folder_id, g.user, "owner")
        folder.scan_excluded = data["scan_excluded"]
        jobs.enqueue("scan", folder.owner_id, unique=True)
    changed((folder.owner_id, folder.parent_id), (folder.owner_id, folder.id))
    return jsonify(name=folder.name, scan_excluded=folder.scan_excluded)


def selection(role: str, trashed: bool = False) -> tuple[list[File], list[Folder], dict]:
    """Resolve and authorise ``{"files": [...], "folders": [...]}`` from the request body."""
    data = body(files=(list, []), folders=(list, []), folder_id=(int, None), starred=(bool, True))
    ids = data["files"], data["folders"]
    if not any(ids) or sum(map(len, ids)) > 1000 or not all(type(i) is int for part in ids for i in part):
        raise ApiError(400, "invalid", "Select between 1 and 1000 items.")
    files = [need_file(i, g.user, role) for i in dict.fromkeys(ids[0])]
    folders = [need_folder(i, g.user, role) for i in dict.fromkeys(ids[1])]
    if any((i.trashed_at is not None) != trashed for i in (*files, *folders)):
        raise ApiError(409, "state", "Some of these items were changed meanwhile. Refresh and try again.")
    return files, folders, data


@bp.post("/items/move")
@login_required
def move():
    """Move items. Only inside one owner's space: chunks are encrypted with the owner's key."""
    files, folders, data = selection("editor")
    db = get_session()
    target = need_folder(data["folder_id"], g.user, "editor") if data["folder_id"] else None
    owner_id = target.owner_id if target else g.user.id
    target_id = target.id if target else None
    if any(i.owner_id != owner_id for i in (*files, *folders)):
        raise ApiError(400, "other_owner", "Items cannot move between different owners. Save a copy instead.")
    blocked = {f.id for f in ancestors(db, target_id)}
    if any(f.id in blocked for f in folders):
        raise ApiError(400, "loop", "A folder cannot be moved into itself.")
    places = {(owner_id, target_id)}
    for item in (*files, *folders):
        is_file = isinstance(item, File)
        column = "folder_id" if is_file else "parent_id"
        # Moving an item out of a shared folder would take it away from the owner's chosen place: owners only.
        if item.owner_id != g.user.id and RANK[role_of(g.user, item)] < RANK["editor"]:
            raise not_found()
        places.add((owner_id, getattr(item, column)))
        if getattr(item, column) != target_id:
            item.name = drive.free_name(db, owner_id, target_id, item.name, type(item), item.id)
            setattr(item, column, target_id)
            record("file.moved" if is_file else "folder.moved", item.name, owner_id=owner_id,
                   file_id=item.id if is_file else None, folder_id=target_id, to=target.name if target else "My Drive")
        db.flush()
    changed(*places)
    return jsonify(ok=True)


@bp.post("/items/copy")
@login_required
def copy():
    """Copy files. Inside one space this stores no new bytes; from someone else's it re-encrypts."""
    files, folders, data = selection("downloader")
    if folders:
        raise ApiError(400, "invalid", "Folders cannot be copied yet. Copy the files inside instead.")
    db = get_session()
    target = need_folder(data["folder_id"], g.user, "editor") if data["folder_id"] else None
    target_id, owner_id = (target.id, target.owner_id) if target else (None, g.user.id)
    for file in files:
        if file.owner_id == owner_id:
            copied = drive.copy_file(db, file, target_id, g.user.id)
            record("file.copied", copied.name, owner_id=owner_id, file_id=copied.id, folder_id=target_id)
            db.flush()
        else:
            _copy_across(file, owner_id, target_id)
    changed((owner_id, target_id))
    return jsonify(ok=True)


class _IterStream:
    """Minimal readable wrapper around an iterator of bytes."""

    def __init__(self, blocks) -> None:
        self._blocks, self._buffer = blocks, b""

    def read(self, count: int) -> bytes:
        while len(self._buffer) < count:
            block = next(self._blocks, None)
            if block is None:
                break
            self._buffer += block
        out, self._buffer = self._buffer[:count], self._buffer[count:]
        return out


def _copy_across(file: File, owner_id: int, target_id: int | None) -> None:
    from app.services.upload import QuotaExceeded, store_file

    db, (store, keyring) = get_session(), services()
    owner, source = db.get(User, owner_id), db.get(User, file.owner_id)
    blocks = stream_version(db, store, keyring, source, file.version_id)

    def finalize(new: File) -> None:
        record("file.copied", new.name, owner_id=owner_id, file_id=new.id, folder_id=target_id)
        jobs.enqueue("analyse", owner_id, file=new.id, version=new.version_id)

    try:
        store_file(db, store, keyring, owner, drive.free_name(db, owner_id, target_id, file.name), _IterStream(blocks),
                   file.size, current_app.config["CHUNKER_PARAMS"], mime=file.mime, kind=file.kind, folder_id=target_id,
                   created_by=g.user.id, quota=drive.quota_of(owner), finalize=finalize)
    except QuotaExceeded:
        raise ApiError(413, "quota", "Not enough storage left for this copy.") from None


@bp.post("/items/star")
@login_required
def star():
    data = body(files=(list, []), folders=(list, []), starred=bool)
    db = get_session()
    for key, need, ids in (("file_id", need_file, data["files"]), ("folder_id", need_folder, data["folders"])):
        for item_id in ids[:1000]:
            if type(item_id) is not int:
                raise ApiError(400, "invalid", "Invalid selection.")
            need(item_id, g.user)
            column = getattr(Star, key)
            existing = db.execute(select(Star).where(Star.user_id == g.user.id, column == item_id)).scalar_one_or_none()
            if data["starred"] and existing is None:
                db.add(Star(user_id=g.user.id, **{key: item_id}))
            elif not data["starred"] and existing is not None:
                db.delete(existing)
    db.commit()
    current_app.extensions["events"].publish([g.user.id], "drive")
    return jsonify(ok=True)


# --- trash ------------------------------------------------------------------------------------

def _rescan(owner_ids) -> None:
    for owner_id in owner_ids:
        jobs.enqueue("scan", owner_id, unique=True)


@bp.post("/items/trash")
@login_required
def trash():
    files, folders, _ = selection("editor")
    owners = {i.owner_id for i in (*files, *folders)}
    places = {(f.owner_id, f.folder_id) for f in files} | {(f.owner_id, f.parent_id) for f in folders}
    drive.trash(get_session(), files, folders)
    _rescan(owners)
    changed(*places)
    return jsonify(ok=True)


@bp.post("/items/restore")
@login_required
def restore():
    files, folders, _ = selection("owner", trashed=True)
    drive.restore(get_session(), files, folders)
    _rescan({g.user.id})
    changed(*{(g.user.id, f.folder_id) for f in files}, *{(g.user.id, f.parent_id) for f in folders}, (g.user.id, None))
    return jsonify(ok=True)


@bp.post("/items/purge")
@login_required
def purge():
    """Permanently delete items that are already in the trash."""
    files, folders, _ = selection("owner", trashed=True)
    db, (store, _) = get_session(), services()
    before = stored_bytes(db, g.user.id)
    tree = descendants(db, [f.id for f in folders], include_trashed=True)
    ids = {f.id for f in files} | set(db.execute(select(File.id).where(File.folder_id.in_(tree))).scalars())
    for item in (*files, *folders):
        record("file.purged" if isinstance(item, File) else "folder.purged", item.name)
    delete_files(db, store, g.user.id, ids)
    db.execute(delete(Folder).where(Folder.id.in_(tree)))
    changed((g.user.id, None))
    return jsonify(freed=before - stored_bytes(db, g.user.id))


@bp.post("/trash/empty")
@login_required
def empty_trash():
    db, (store, _) = get_session(), services()
    before = stored_bytes(db, g.user.id)
    count = maintenance.purge_trash(db, store, utcnow(), g.user.id)
    record("trash.emptied", f"{count} files")
    changed((g.user.id, None))
    return jsonify(files=count, freed=before - stored_bytes(db, g.user.id))


# --- content ----------------------------------------------------------------------------------

def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """One ``bytes=a-b`` range, or ``None`` for the whole file. Raises 416 when unsatisfiable."""
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header or "")
    if not match or match.groups() == ("", "") or size == 0:
        return None
    first, last = match.groups()
    if first == "":
        start, end = max(size - int(last), 0), size - 1
    else:
        start, end = int(first), min(int(last), size - 1) if last else size - 1
    if start > end or start >= size:
        raise ApiError(416, "range", "Requested range is not available.")
    return start, end


def send_version(file: File, version: FileVersion, inline: bool) -> Response:
    """Stream a decrypted version with range support and headers that keep hostile content inert."""
    db, (store, keyring) = get_session(), services()
    owner = db.get(User, file.owner_id)
    inline = inline and version.mime in INLINE
    wanted = parse_range(request.headers.get("Range"), version.size)
    start, end = wanted or (0, version.size - 1)
    blocks = stream_version(db, store, keyring, owner, version.id, start, end) if version.size else iter(())
    try:  # fetch the first block now, so storage trouble becomes a clean error instead of a broken body
        first = next(blocks, b"")
    except (StorageError, CryptoError):
        current_app.logger.exception("cannot read file %s", file.id)
        raise ApiError(502, "storage", "The storage service did not return this file. Please try again.") from None
    db.commit()  # give the connection back before the long part

    def stream():
        yield first
        yield from blocks

    headers = {
        "Content-Length": str(end - start + 1 if version.size else 0),
        "Content-Disposition": f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(file.name)}",
        "Accept-Ranges": "bytes", "Cache-Control": "private, no-store", "X-Content-SHA256": version.sha256,
        # A viewer plug-in needs scripts, so PDFs only get an isolated origin policy; everything else is sandboxed.
        "Content-Security-Policy": "default-src 'self' 'unsafe-inline' blob: data:; frame-ancestors 'self'"
        if version.mime == "application/pdf" and inline else "default-src 'none'; style-src 'unsafe-inline'; sandbox",
    }
    if wanted:
        headers["Content-Range"] = f"bytes {start}-{end}/{version.size}"
    return Response(stream(), 206 if wanted else 200, headers,
                    mimetype=version.mime if inline else "application/octet-stream")


@bp.get("/files/<int:file_id>/content")
@login_required
def content(file_id: int):
    """``?inline=1`` previews (viewer role); otherwise downloads (downloader role)."""
    inline = request.args.get("inline") == "1"
    file = need_file(file_id, g.user, "viewer" if inline else "downloader")
    if inline and file.mime not in INLINE:
        need_file(file_id, g.user, "downloader")
    db = get_session()
    version = db.get(FileVersion, request.args.get("version", file.version_id, int))
    if version is None or version.file_id != file.id:
        raise not_found()
    if not request.headers.get("Range") or request.headers["Range"].startswith("bytes=0-"):
        if file.owner_id == g.user.id:
            file.opened_at = utcnow()
        if not inline:
            record("file.downloaded", file.name, owner_id=file.owner_id, file_id=file.id, folder_id=file.folder_id)
    return send_version(file, version, inline)


def thumb_response(file: File) -> Response:
    db, (store, keyring) = get_session(), services()
    if not file.has_thumb:
        raise not_found()
    etag = f'"t{file.version_id}"'
    headers = {"ETag": etag, "Cache-Control": "private, max-age=86400"}
    if request.headers.get("If-None-Match") == etag:
        return Response(status=304, headers=headers)
    owner = db.get(User, file.owner_id)
    try:
        blob = store.get(thumb_key(file.owner_id, file.version_id))
        data = keyring.unseal(owner.enc_secret, blob, f"thumb:{file.version_id}")
    except (StorageError, CryptoError):
        raise not_found() from None
    return Response(data, mimetype="image/webp", headers=headers)


@bp.get("/files/<int:file_id>/thumb")
@login_required
def thumb(file_id: int):
    return thumb_response(need_file(file_id, g.user))


@bp.get("/files/<int:file_id>/text")
@login_required
def text_preview(file_id: int):
    """First 256 KB of a text file as JSON, so it can never run as HTML."""
    file = need_file(file_id, g.user)
    if not (file.mime.startswith("text/") or file.mime in ("application/json", "image/svg+xml")):
        raise ApiError(415, "no_text", "This file has no text preview.")
    db, (store, keyring) = get_session(), services()
    data = b"".join(stream_version(db, store, keyring, db.get(User, file.owner_id), file.version_id, 0, 256 * 1024 - 1)) if file.size else b""
    return jsonify(text=data.decode("utf-8", "replace"), truncated=file.size > len(data))


@bp.post("/files/<int:file_id>/verify")
@login_required
def verify(file_id: int):
    """Re-read the whole file from storage and prove that it is intact."""
    limit("verify", 30, 600)
    file = need_file(file_id, g.user, "downloader")
    db, (store, keyring) = get_session(), services()
    result = verify_version(db, store, keyring, db.get(User, file.owner_id), file.version_id, file.sha256)
    record("file.verified" if result["ok"] else "file.damaged", file.name, owner_id=file.owner_id, file_id=file.id)
    db.commit()
    return jsonify(result)


class _ZipSink(io.RawIOBase):
    """Write-only, unseekable target that hands finished bytes to the response."""

    def __init__(self) -> None:
        self.data, self._at = bytearray(), 0

    def writable(self) -> bool:
        return True

    def write(self, block) -> int:
        self.data += block
        self._at += len(block)
        return len(block)

    def tell(self) -> int:
        return self._at

    def take(self) -> bytes:
        out = bytes(self.data)
        self.data.clear()
        return out


def zip_response(entries: list[tuple[str, File]], name: str) -> Response:
    """Stream a ZIP while it is being built; memory stays at about one chunk."""
    db, (store, keyring) = get_session(), services()
    plan = [(path, stream_version(db, store, keyring, db.get(User, f.owner_id), f.version_id) if f.size else iter(()), f)
            for path, f in entries]
    db.commit()

    def generate():
        sink = _ZipSink()
        with zipfile.ZipFile(sink, "w", zipfile.ZIP_STORED) as archive:  # type: ignore[arg-type]
            for path, blocks, file in plan:
                info = zipfile.ZipInfo(path, file.modified_at.timetuple()[:6])
                with archive.open(info, "w", force_zip64=True) as entry:
                    for block in blocks:
                        entry.write(block)
                        yield sink.take()
                yield sink.take()
        yield sink.take()

    return Response(stream_with_context(generate()), mimetype="application/zip", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}", "Cache-Control": "private, no-store"})


def collect(folders: list[Folder], files: list[File]) -> list[tuple[str, File]]:
    """``(path in zip, file)`` for a selection, keeping the folder structure and unique names."""
    db = get_session()
    out = [(f.name, f) for f in files]
    stack = [(folder, folder.name) for folder in folders]
    while stack:
        folder, path = stack.pop()
        for file in db.execute(select(File).where(File.folder_id == folder.id, File.trashed_at.is_(None))).scalars():
            out.append((f"{path}/{file.name}", file))
        for child in db.execute(select(Folder).where(Folder.parent_id == folder.id, Folder.trashed_at.is_(None))).scalars():
            stack.append((child, f"{path}/{child.name}"))
    seen: dict[str, int] = {}
    unique = []
    for path, file in out:
        count = seen[path] = seen.get(path, 0) + 1
        unique.append((path if count == 1 else f"{path.rsplit('.', 1)[0]} ({count})" + (f".{path.rsplit('.', 1)[1]}" if "." in path else ""), file))
    return unique


@bp.get("/download")
@login_required
def download_zip():
    def ids(name: str) -> list[int]:
        return [int(i) for i in request.args.get(name, "").split(",") if i.isdigit()][:1000]

    limit("zip", 20, 600)
    if request.args.get("everything") == "1":  # data export: all own files
        db = get_session()
        folders = list(db.execute(select(Folder).where(
            Folder.owner_id == g.user.id, Folder.parent_id.is_(None), Folder.trashed_at.is_(None))).scalars())
        files = list(db.execute(select(File).where(
            File.owner_id == g.user.id, File.folder_id.is_(None), File.trashed_at.is_(None))).scalars())
        record("export", scope="security")
    else:
        files = [need_file(i, g.user, "downloader") for i in ids("files")]
        folders = [need_folder(i, g.user, "downloader") for i in ids("folders")]
        for item in (*files, *folders):
            record("file.downloaded", item.name, owner_id=item.owner_id,
                   file_id=item.id if isinstance(item, File) else None)
    entries = collect(folders, files)
    if not entries:
        raise ApiError(404, "empty", "There is nothing to download here.")
    return zip_response(entries, f"{folders[0].name if len(folders) == 1 and not files else 'CloudVault'}.zip")


# --- versions ---------------------------------------------------------------------------------

@bp.post("/files/<int:file_id>/versions/<int:version_id>/restore")
@login_required
def restore_version(file_id: int, version_id: int):
    file = need_file(file_id, g.user, "editor")
    db = get_session()
    version = db.get(FileVersion, version_id)
    if version is None or version.file_id != file.id:
        raise not_found()
    if version.id == file.version_id:
        raise ApiError(409, "current", "This version is already the current one.")
    drive.restore_version(db, file, version, g.user.id)
    record("version.restored", file.name, owner_id=file.owner_id, file_id=file.id, folder_id=file.folder_id, number=version.number)
    db.commit()
    drive.prune_versions(db, file)
    changed((file.owner_id, file.folder_id), file_id=file.id)
    return jsonify(ok=True)


# --- comments ---------------------------------------------------------------------------------

@bp.get("/files/<int:file_id>/comments")
@login_required
def comments(file_id: int):
    need_file(file_id, g.user)
    rows = get_session().execute(select(Comment, User).join(User, User.id == Comment.user_id)
                                 .where(Comment.file_id == file_id).order_by(Comment.id).limit(500)).all()
    return jsonify(comments=[{"id": c.id, "body": c.body, "at": drive.iso(c.created_at),
                              "by": {"id": u.id, "name": u.label}} for c, u in rows])


@bp.post("/files/<int:file_id>/comments")
@login_required
def add_comment(file_id: int):
    limit("comment", 60, 300)
    text = body(body=str)["body"].strip()[:2000]
    if not text:
        raise ApiError(400, "empty", "Write something first.")
    file, db = need_file(file_id, g.user), get_session()
    db.add(Comment(file_id=file.id, user_id=g.user.id, body=text))
    record("comment.added", file.name, owner_id=file.owner_id, file_id=file.id, folder_id=file.folder_id)
    db.commit()
    current_app.extensions["events"].publish(audience(db, file.owner_id, file.folder_id, file.id), "comment", file_id=file.id)
    return jsonify(ok=True), 201


@bp.delete("/comments/<int:comment_id>")
@login_required
def delete_comment(comment_id: int):
    db = get_session()
    comment = db.get(Comment, comment_id)
    if comment is None:
        raise not_found()
    file = need_file(comment.file_id, g.user)
    if g.user.id not in (comment.user_id, file.owner_id):
        raise not_found()
    db.delete(comment)
    db.commit()
    current_app.extensions["events"].publish(audience(db, file.owner_id, file.folder_id, file.id), "comment", file_id=file.id)
    return jsonify(ok=True)


# --- resumable uploads ------------------------------------------------------------------------

def open_upload(owner_id: int, folder_id: int | None, user_id: int | None, link_id: int | None = None):
    """Create an upload, or return the open one this client already started (resume)."""
    data = body(name=str, size=int, client_key=(str, ""), file_id=(int, None))
    config, db = current_app.config, get_session()
    size = data["size"]
    if size < 0 or size > config["MAX_UPLOAD_BYTES"]:
        raise ApiError(413, "too_large", f"Files can be up to {config['MAX_UPLOAD_BYTES'] // 1024**2} MB on this server.")
    sender = Upload.user_id == user_id if user_id else Upload.link_id == link_id
    key = f"{data['client_key']}:{size}"[:200] if data["client_key"] else ""
    mine = select(Upload).where(sender, Upload.status == "open")
    if key:
        same = db.execute(mine.where(Upload.client_key == key, Upload.folder_id.is_not_distinct_from(folder_id),
                                     Upload.name == drive.clean_name(data["name"]),
                                     Upload.target_file_id.is_not_distinct_from(data["file_id"] if user_id else None))
                          ).scalars().first()
        if same:
            return same
    if db.execute(select(func.count()).select_from(mine.subquery())).scalar_one() >= 50:
        raise ApiError(429, "too_many", "Too many unfinished uploads. Let some finish first.")
    target = None
    if data["file_id"] and user_id:
        target = need_file(data["file_id"], g.user, "editor")
        owner_id, folder_id = target.owner_id, target.folder_id
    upload = Upload(id=uuid.uuid4().hex, user_id=user_id, owner_id=owner_id, link_id=link_id, folder_id=folder_id,
                    target_file_id=target.id if target else None, client_key=key, name=drive.clean_name(data["name"]),
                    size=size, part_size=config["UPLOAD_PART_BYTES"], status="open")
    os.makedirs(drive.upload_dir(upload.id), exist_ok=True)
    db.add(upload)
    db.commit()
    return upload


def upload_json(upload: Upload) -> dict:
    return {"id": upload.id, "name": upload.name, "size": upload.size, "part_size": upload.part_size,
            "parts": drive.part_count(upload), "received": drive.received_parts(upload) if upload.status == "open" else [],
            "status": upload.status, "error": upload.error, "file_id": upload.file_id}


def put_part(upload: Upload, number: int):
    """Store one part. Sending the same part again simply replaces it, so retries are safe."""
    if upload.status != "open":
        raise ApiError(409, "closed", "This upload is already finished.")
    if not 0 <= number < drive.part_count(upload):
        raise ApiError(400, "invalid", "Unknown part number.")
    expected = min(upload.part_size, upload.size - number * upload.part_size)
    if request.content_length != expected:
        raise ApiError(400, "part_size", "The part has the wrong size.")
    folder = drive.upload_dir(upload.id)
    if not os.path.isdir(folder):
        raise ApiError(410, "gone", "The server restarted. Please start this upload again.")
    temp, total = os.path.join(folder, f"{number}.{uuid.uuid4().hex}.tmp"), 0
    try:
        with open(temp, "wb") as handle:
            while block := request.stream.read(256 * 1024):
                handle.write(block)
                total += len(block)
        if total != expected:
            raise ApiError(400, "part_size", "The connection dropped during this part.")
        os.replace(temp, os.path.join(folder, str(number)))
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    return jsonify(ok=True)


def complete_upload(upload: Upload):
    """Queue the sealing job. Calling it twice is harmless."""
    db = get_session()
    db.refresh(upload, with_for_update=True)
    if upload.status == "open":
        missing = drive.part_count(upload) - len(drive.received_parts(upload))
        if missing:
            db.rollback()
            raise ApiError(409, "incomplete", f"{missing} parts are still missing.")
        upload.status = "sealing"
        jobs.enqueue("ingest", upload.owner_id, upload=upload.id)
    db.commit()
    jobs.wake()
    return jsonify(upload_json(upload)), 202


def _my_upload(upload_id: str) -> Upload:
    upload = get_session().get(Upload, upload_id)
    if upload is None or upload.user_id != g.user.id:
        raise not_found()
    return upload


@bp.post("/uploads")
@login_required
def create_upload():
    limit("upload", 3000, 3600)
    data = body(folder_id=(int, None))
    folder = need_folder(data["folder_id"], g.user, "editor") if data["folder_id"] else None
    upload = open_upload(folder.owner_id if folder else g.user.id, folder.id if folder else None, g.user.id)
    return jsonify(upload_json(upload)), 201


@bp.put("/uploads/<upload_id>/parts/<int:number>")
@login_required
def upload_part(upload_id: str, number: int):
    return put_part(_my_upload(upload_id), number)


@bp.get("/uploads/<upload_id>")
@login_required
def upload_status(upload_id: str):
    return jsonify(upload_json(_my_upload(upload_id)))


@bp.post("/uploads/<upload_id>/complete")
@login_required
def upload_complete(upload_id: str):
    return complete_upload(_my_upload(upload_id))


@bp.delete("/uploads/<upload_id>")
@login_required
def upload_cancel(upload_id: str):
    upload = _my_upload(upload_id)
    if upload.status == "sealing":
        raise ApiError(409, "sealing", "This file is already being encrypted.")
    get_session().delete(upload)
    get_session().commit()
    drive.discard_parts(upload_id)
    return jsonify(ok=True)


# --- realtime ---------------------------------------------------------------------------------

@bp.get("/events")
@login_required
def events():
    user_id = g.user.id
    get_session().commit()  # do not hold a database connection while streaming
    return Response(current_app.extensions["events"].stream(user_id), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})


@bp.post("/presence")
@login_required
def presence():
    """"I am looking at this folder." Returns everyone else who is there right now."""
    folder = need_folder(body(folder_id=int)["folder_id"], g.user)
    broker = current_app.extensions["events"]
    people = broker.see(folder.id, g.user.id, g.user.label)
    return jsonify(people=[p for p in people if p["id"] != g.user.id])
