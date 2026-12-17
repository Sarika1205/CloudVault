"""The single place that decides who may do what with a file or folder.

Roles: viewer (see and preview) < downloader < editor (upload, rename, delete into trash) < owner.
A grant on a folder covers everything below it. Anything in the trash is visible to its owner only.
"""

from __future__ import annotations

from sqlalchemy import or_, select, union_all
from sqlalchemy.orm import Session, aliased

from app.models import File, Folder, Link, Share, Team, TeamMember, User, get_session, utcnow
from app.security import ApiError, not_found

RANK = {None: 0, "viewer": 1, "downloader": 2, "editor": 3, "owner": 4}
GRANTABLE = ("viewer", "downloader", "editor")
LINK_ROLE = {"view": "viewer", "download": "downloader", "edit": "editor", "drop": None}


def ancestors(db: Session, folder_id: int | None) -> list[Folder]:
    """The folder and its parents, innermost first."""
    chain: list[Folder] = []
    while folder_id is not None and len(chain) < 200:
        folder = db.get(Folder, folder_id)
        if folder is None:
            break
        chain.append(folder)
        folder_id = folder.parent_id
    return chain


def descendants(db: Session, folder_ids: list[int], include_trashed: bool = False) -> list[int]:
    """Ids of the folders and everything below them."""
    if not folder_ids:
        return []
    base = select(Folder.id).where(Folder.id.in_(folder_ids)).cte("tree", recursive=True)
    child = aliased(Folder)
    step = select(child.id).join(base, child.parent_id == base.c.id)
    if not include_trashed:
        step = step.where(child.trashed_at.is_(None))
    return list(db.execute(select(base.union(step).c.id)).scalars())


def team_ids(db: Session, user: User) -> dict[int, str]:
    """folder id -> role for every team folder the user can reach."""
    rows = db.execute(
        select(Team.folder_id, TeamMember.role).join(TeamMember, TeamMember.team_id == Team.id)
        .where(TeamMember.user_id == user.id, Team.folder_id.is_not(None))
    ).all()
    return dict(rows)  # type: ignore[arg-type]


def _mine(user: User):
    """Share rows that apply to this user. E-mail invitations need a verified address."""
    if user.email_verified:
        return or_(Share.user_id == user.id, Share.email == user.email)
    return Share.user_id == user.id


def role_of(user: User | None, item: File | Folder) -> str | None:
    """Effective role of ``user`` on ``item`` (``None``: no access at all)."""
    if user is None:
        return None
    if item.owner_id == user.id:
        return "owner"
    if item.trashed_at is not None:
        return None
    db = get_session()
    start = item.id if isinstance(item, Folder) else item.folder_id
    chain = [f.id for f in ancestors(db, start)]
    target = Share.folder_id.in_(chain)
    if isinstance(item, File):
        target = or_(target, Share.file_id == item.id)
    roles = list(db.execute(select(Share.role).where(target, _mine(user))).scalars())
    teams = team_ids(db, user)
    roles += [teams[f] for f in chain if f in teams]
    return max(roles, key=RANK.__getitem__, default=None)


def _require(item, user: User | None, role: str):
    have = role_of(user, item) if item is not None else None
    if have is None:
        raise not_found()
    if RANK[have] < RANK[role]:
        raise ApiError(403, "forbidden", "Your access to this item does not allow that.")
    return item


def need_file(file_id: int, user: User | None, role: str = "viewer") -> File:
    return _require(get_session().get(File, file_id), user, role)


def need_folder(folder_id: int, user: User | None, role: str = "viewer") -> Folder:
    return _require(get_session().get(Folder, folder_id), user, role)


def shared_roots(db: Session, user: User) -> tuple[dict[int, str], dict[int, str]]:
    """``({folder_id: role}, {file_id: role})`` granted directly to the user (including teams they joined)."""
    folders: dict[int, str] = {}
    files: dict[int, str] = {}
    for share in db.execute(select(Share).where(_mine(user), Share.owner_id != user.id)).scalars():
        bucket, key = (folders, share.folder_id) if share.folder_id else (files, share.file_id)
        if RANK[share.role] > RANK[bucket.get(key)]:
            bucket[key] = share.role
    for folder_id, role in team_ids(db, user).items():
        folder = db.get(Folder, folder_id)
        if folder and folder.owner_id != user.id and RANK[role] > RANK[folders.get(folder_id)]:
            folders[folder_id] = role
    return folders, files


def visible_files(db: Session, user: User):
    """Condition selecting every live file the user may read. Applied before search and retrieval."""
    folders, files = shared_roots(db, user)
    tree = descendants(db, [f for f in folders if (x := db.get(Folder, f)) and x.trashed_at is None])
    return File.trashed_at.is_(None) & or_(File.owner_id == user.id, File.folder_id.in_(tree), File.id.in_(list(files)))


def audience(db: Session, owner_id: int, folder_id: int | None, file_id: int | None = None) -> set[int]:
    """Everybody whose screen may show this place: the owner plus people it is shared with."""
    chain = [f.id for f in ancestors(db, folder_id)]
    users = {owner_id}
    target = Share.folder_id.in_(chain)
    if file_id is not None:
        target = or_(target, Share.file_id == file_id)
    direct = select(Share.user_id).where(target, Share.user_id.is_not(None))
    by_email = select(User.id).join(Share, Share.email == User.email).where(target, User.email_verified.is_(True))
    members = select(TeamMember.user_id).join(Team, Team.id == TeamMember.team_id).where(Team.folder_id.in_(chain))
    users.update(db.execute(union_all(direct, by_email, members)).scalars())
    return users


# --- public links -----------------------------------------------------------------------------

def link_is_live(link: Link | None) -> bool:
    return link is not None and link.revoked_at is None and (link.expires_at is None or link.expires_at > utcnow())


def need_in_link(link: Link, item: File | Folder | None, role: str = "viewer"):
    """Check that ``item`` lies inside the link's target and that the link's permission covers ``role``."""
    if item is None or item.trashed_at is not None or item.owner_id != link.owner_id:
        raise not_found()
    if link.file_id is not None:
        inside = isinstance(item, File) and item.id == link.file_id
    else:
        start = item.id if isinstance(item, Folder) else item.folder_id
        inside = link.folder_id in [f.id for f in ancestors(get_session(), start)]
    granted = LINK_ROLE[link.permission]
    if not inside or granted is None:
        raise not_found()
    if RANK[granted] < RANK[role]:
        raise ApiError(403, "forbidden", "This link does not allow that.")
    return item
