"""Drive operations shared by the private API, public links and the worker."""

from __future__ import annotations

import os
import re
import shutil
from typing import Iterable

from flask import current_app
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.access import descendants
from app.config import plans
from app.models import (
    File, FileVersion, Folder, Link, MediaPrint, Share, Star, Upload, User, utcnow,
)
from app.security import ApiError, record
from app.services import media
from app.services.upload import add_version, link_chunks, lock_owner, release_versions, remove_objects, store_file


class Rejected(Exception):
    """The upload can never succeed; the message is shown to the user."""


# --- names and quota --------------------------------------------------------------------------

def clean_name(name: str) -> str:
    """Keep the user's name but drop path parts and control characters."""
    name = re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "", name).replace("\\", "/").split("/")[-1].strip()
    if not name or name in {".", ".."}:
        raise ApiError(400, "bad_name", "Enter a valid name.")
    return name[:255]


def free_name(db: Session, owner_id: int, folder_id: int | None, name: str, model=File, ignore: int | None = None) -> str:
    """``report.pdf`` -> ``report (1).pdf`` when the name is taken in that folder."""
    parent = File.folder_id if model is File else Folder.parent_id
    query = select(model.name).where(model.owner_id == owner_id, parent.is_not_distinct_from(folder_id),
                                     model.trashed_at.is_(None))
    if ignore is not None:
        query = query.where(model.id != ignore)
    taken = {n.lower() for n in db.execute(query).scalars()}
    if name.lower() not in taken:
        return name
    base, dot, ext = name.rpartition(".") if model is File and "." in name[1:] else (name, "", "")
    number = 1
    while f"{base} ({number}){dot}{ext}".lower() in taken:
        number += 1
    return f"{base} ({number}){dot}{ext}"


def active_plan(user: User) -> str:
    expired = user.plan_until is not None and user.plan_until < utcnow()
    return "free" if expired or user.plan not in plans(current_app.config) else user.plan


def quota_of(user: User) -> int:
    if user.quota_override is not None:
        return user.quota_override
    return plans(current_app.config)[active_plan(user)]["quota"]


# --- upload parts -----------------------------------------------------------------------------

def upload_dir(upload_id: str) -> str:
    return os.path.join(current_app.config["UPLOAD_TEMP_DIR"], upload_id)


def received_parts(upload: Upload) -> list[int]:
    try:
        names = os.listdir(upload_dir(upload.id))
    except FileNotFoundError:
        return []
    return sorted(int(n) for n in names if n.isdigit())


def part_count(upload: Upload) -> int:
    return -(-upload.size // upload.part_size)


def discard_parts(upload_id: str) -> None:
    shutil.rmtree(upload_dir(upload_id), ignore_errors=True)


class PartsStream:
    """Read the uploaded part files as one continuous binary stream."""

    def __init__(self, directory: str, size: int, part_size: int) -> None:
        self._paths = [os.path.join(directory, str(i)) for i in range(-(-size // part_size))]
        self._handle = None
        self._index = 0
        if not all(os.path.isfile(p) for p in self._paths) or sum(map(os.path.getsize, self._paths)) != size:
            raise Rejected("The upload is incomplete. Please upload the file again.")

    def seek(self, position: int) -> int:
        if position != 0:
            raise ValueError("only rewinding is supported")
        self.close()
        self._index = 0
        return 0

    def read(self, count: int) -> bytes:
        out = bytearray()
        while len(out) < count and self._index < len(self._paths):
            if self._handle is None:
                self._handle = open(self._paths[self._index], "rb")
            block = self._handle.read(count - len(out))
            if not block:
                self.close()
                self._index += 1
                continue
            out += block
        return bytes(out)

    def close(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None


def seal_upload(db: Session, upload: Upload, stream: PartsStream) -> File:
    """Store the finished upload. File, history entry, analysis job and upload state commit together."""
    from app.jobs import enqueue

    config, ext = current_app.config, current_app.extensions
    owner = db.get(User, upload.owner_id)
    target = db.get(File, upload.target_file_id) if upload.target_file_id else None
    if target is not None and target.trashed_at is not None:
        target = None
    folder = db.get(Folder, upload.folder_id) if upload.folder_id else None
    folder_id = folder.id if folder is not None and folder.trashed_at is None else None
    if upload.folder_id and folder_id is None and upload.user_id != upload.owner_id:
        raise Rejected("The destination folder is no longer available.")
    stream.seek(0)
    mime, kind = media.sniff(stream.read(8192), upload.name)
    stream.seek(0)
    name = upload.name if target else free_name(db, owner.id, folder_id, upload.name)

    def finalize(file: File) -> None:
        upload.status, upload.file_id = "done", file.id
        record("version.added" if target else "file.received" if upload.link_id else "file.uploaded", file.name,
               owner_id=owner.id, actor_id=upload.user_id, file_id=file.id, folder_id=folder_id,
               size=file.size)
        enqueue("analyse", owner.id, file=file.id, version=file.version_id)

    file = store_file(
        db, ext["object_store"], ext["keyring"], owner, name, stream, upload.size, config["CHUNKER_PARAMS"],
        mime=mime, kind=kind, folder_id=folder_id, created_by=upload.user_id, target=target, quota=quota_of(owner),
        finalize=finalize,
    )
    prune_versions(db, file)
    return file


# --- versions and copies ----------------------------------------------------------------------

def prune_versions(db: Session, file: File) -> None:
    """Keep the newest MAX_VERSIONS versions."""
    old = db.execute(
        select(FileVersion.id).where(FileVersion.file_id == file.id, FileVersion.id != file.version_id)
        .order_by(FileVersion.number.desc()).offset(current_app.config["MAX_VERSIONS"] - 1)
    ).scalars().all()
    if old:
        keys = release_versions(db, file.owner_id, old)
        db.commit()
        remove_objects(current_app.extensions["object_store"], keys)


def restore_version(db: Session, file: File, version: FileVersion, by: int) -> None:
    """Make an old version current again by appending a new version that shares its chunks."""
    from app.jobs import enqueue

    lock_owner(db, file.owner_id)
    fresh = add_version(db, file, version.size, version.sha256, version.mime, version.kind, by)
    link_chunks(db, version.id, fresh.id)
    enqueue("analyse", file.owner_id, file=file.id, version=fresh.id)


def copy_file(db: Session, file: File, folder_id: int | None, by: int) -> File:
    """Copy inside one owner's space: new metadata, same chunks, zero extra stored bytes."""
    from app.jobs import enqueue

    lock_owner(db, file.owner_id)
    copy = File(owner_id=file.owner_id, created_by=by, folder_id=folder_id, size=file.size, category=file.category,
                name=free_name(db, file.owner_id, folder_id, file.name))
    db.add(copy)
    db.flush()
    version = add_version(db, copy, file.size, file.sha256, file.mime, file.kind, by)
    link_chunks(db, file.version_id, version.id)
    enqueue("analyse", file.owner_id, file=copy.id, version=version.id)
    return copy


# --- trash ------------------------------------------------------------------------------------

def trash(db: Session, files: Iterable[File], folders: Iterable[Folder]) -> None:
    """Move items to the trash. Contents of a trashed folder remember which folder took them along."""
    now = utcnow()
    for file in files:
        file.trashed_at, file.trash_root_id = now, None
        record("file.trashed", file.name, owner_id=file.owner_id, file_id=file.id, folder_id=file.folder_id)
    for folder in folders:
        tree = descendants(db, [folder.id])
        db.execute(update(File).where(File.folder_id.in_(tree), File.trashed_at.is_(None))
                   .values(trashed_at=now, trash_root_id=folder.id))
        db.execute(update(Folder).where(Folder.id.in_(tree), Folder.id != folder.id, Folder.trashed_at.is_(None))
                   .values(trashed_at=now, trash_root_id=folder.id))
        folder.trashed_at, folder.trash_root_id = now, None
        record("folder.trashed", folder.name, owner_id=folder.owner_id, folder_id=folder.id)


def _live_parent(db: Session, folder_id: int | None) -> int | None:
    folder = db.get(Folder, folder_id) if folder_id else None
    return folder.id if folder is not None and folder.trashed_at is None else None


def restore(db: Session, files: Iterable[File], folders: Iterable[Folder]) -> None:
    """Undo :func:`trash`. Items whose folder is gone return to the top level."""
    for folder in folders:
        folder.parent_id = _live_parent(db, folder.parent_id)
        folder.name = free_name(db, folder.owner_id, folder.parent_id, folder.name, Folder, folder.id)
        folder.trashed_at, folder.trash_root_id = None, None
        for model in (Folder, File):
            db.execute(update(model).where(model.trash_root_id == folder.id).values(trashed_at=None, trash_root_id=None))
        record("folder.restored", folder.name, owner_id=folder.owner_id, folder_id=folder.id)
        db.flush()
    for file in files:
        file.folder_id = _live_parent(db, file.folder_id)
        file.name = free_name(db, file.owner_id, file.folder_id, file.name, File, file.id)
        file.trashed_at, file.trash_root_id = None, None
        record("file.restored", file.name, owner_id=file.owner_id, file_id=file.id, folder_id=file.folder_id)


# --- JSON -------------------------------------------------------------------------------------

def iso(value) -> str | None:
    return value.isoformat() if value else None


def present(db: Session, files: list[File], folders: list[Folder], viewer: User | None, role=None) -> tuple[list, list]:
    """Serialise items for one viewer with as few queries as possible. ``role`` maps an item to a role."""
    file_ids, folder_ids = [f.id for f in files], [f.id for f in folders]
    owners = {u.id: u for u in db.execute(
        select(User).where(User.id.in_({i.owner_id for i in (*files, *folders)}))).scalars()}
    prints = {p.file_id: p for p in db.execute(
        select(MediaPrint).where(MediaPrint.file_id.in_(file_ids))).scalars()} if file_ids else {}
    stars: set = set()
    shared: set = set()
    if viewer is not None:
        for star in db.execute(select(Star).where(Star.user_id == viewer.id, or_(
                Star.file_id.in_(file_ids), Star.folder_id.in_(folder_ids)))).scalars():
            stars.add(("f", star.file_id) if star.file_id else ("d", star.folder_id))
        for model in (Share, Link):
            rows = select(model.file_id, model.folder_id).where(or_(
                model.file_id.in_(file_ids), model.folder_id.in_(folder_ids)))
            if model is Link:
                rows = rows.where(Link.revoked_at.is_(None))
            for file_id, folder_id in db.execute(rows):
                shared.add(("f", file_id) if file_id else ("d", folder_id))
    counts = dict(db.execute(select(File.folder_id, func.count()).where(
        File.folder_id.in_(folder_ids), File.trashed_at.is_(None)).group_by(File.folder_id)).all()) if folder_ids else {}

    def base(item, key) -> dict:
        owner = owners[item.owner_id]
        mine = viewer is not None and viewer.id == item.owner_id
        return {
            "id": item.id, "name": item.name, "owner": {"id": owner.id, "name": owner.label, "me": mine},
            "role": "owner" if mine else (role(item) if role else "viewer"),
            "created_at": iso(item.created_at), "modified_at": iso(item.modified_at), "trashed_at": iso(item.trashed_at),
            "starred": key in stars, "shared": key in shared,
        }

    out_files = []
    for f in files:
        p = prints.get(f.id)
        out_files.append({
            **base(f, ("f", f.id)), "type": "file", "folder_id": f.folder_id, "size": f.size, "mime": f.mime,
            "kind": f.kind, "version_id": f.version_id, "thumb": f.has_thumb, "analysis": f.analysis,
            "category": f.category, "mark": f.sha256[:16], "width": p.width if p else None,
            "height": p.height if p else None, "duration": p.duration if p else None,
        })
    out_folders = [{**base(d, ("d", d.id)), "type": "folder", "parent_id": d.parent_id, "files": counts.get(d.id, 0),
                    "scan_excluded": d.scan_excluded} for d in folders]
    return out_files, out_folders


def drop_derived(db: Session, owner: User, media_prints: bool = False, text: bool = False) -> None:
    """Delete derived data when the owner switches an analysis off."""
    from app.models import DupGroup, DupPair, Passage

    if media_prints:
        db.execute(update(MediaPrint).where(MediaPrint.owner_id == owner.id).values(data=None, compared=False))
        db.execute(delete(DupGroup).where(DupGroup.owner_id == owner.id, DupGroup.category != "exact"))
        db.execute(delete(DupPair).where(DupPair.owner_id == owner.id))
    if text:
        db.execute(delete(Passage).where(Passage.owner_id == owner.id))
