"""Sharing with people, teams and public links (including file requests)."""

from __future__ import annotations

import secrets
from datetime import timedelta

from flask import Blueprint, current_app, g, jsonify, request, session
from sqlalchemy import func, or_, select, update
from werkzeug.security import check_password_hash, generate_password_hash

from app import jobs
from app.access import GRANTABLE, ancestors, link_is_live, need_file, need_folder, need_in_link
from app.api.drive import (
    changed, collect, complete_upload, open_upload, put_part, send_version, thumb_response, upload_json, zip_response,
)
from app.config import plans
from app.models import (
    AbuseReport, File, FileVersion, Folder, Link, Share, Team, TeamMember, Upload, User, get_session, utcnow,
)
from app.security import ApiError, body, client_ip, digest, limit, login_required, not_found, record
from app.services import drive, external
from app.services.media import INLINE

bp = Blueprint("sharing", __name__, url_prefix="/api")


def _target(data: dict, role: str = "owner") -> tuple[File | Folder, dict]:
    if (data["file_id"] is None) == (data["folder_id"] is None):
        raise ApiError(400, "invalid", "Choose one file or folder.")
    if data["file_id"] is not None:
        return need_file(data["file_id"], g.user, role), {"file_id": data["file_id"]}
    return need_folder(data["folder_id"], g.user, role), {"folder_id": data["folder_id"]}


def _find_person(who: str) -> tuple[User | None, str | None]:
    """``@username`` or an e-mail. Unverified accounts are never matched by e-mail (it is not proven theirs)."""
    db, who = get_session(), who.strip()
    if "@" in who[1:]:
        email = who.lower()
        user = db.execute(select(User).where(User.email == email, User.email_verified.is_(True))).scalar_one_or_none()
        return user, email
    user = db.execute(select(User).where(User.username == who.lstrip("@"))).scalar_one_or_none()
    if user is None:
        raise ApiError(404, "no_user", "No account has that username.")
    return user, None


def link_json(link: Link) -> dict:
    user = get_session().get(User, link.owner_id)
    token = current_app.extensions["keyring"].unseal(user.enc_secret, link.token_sealed, "link").decode()
    return {"id": link.id, "url": f"{current_app.config['PUBLIC_URL']}/s/{token}", "permission": link.permission,
            "password": bool(link.password_hash), "expires_at": drive.iso(link.expires_at), "visits": link.visits,
            "live": link_is_live(link), "created_at": drive.iso(link.created_at)}


@bp.get("/shares")
@login_required
def list_shares():
    """People and links for one item (owner only)."""
    data = {"file_id": request.args.get("file_id", None, int), "folder_id": request.args.get("folder_id", None, int)}
    item, key = _target(data)
    db, column = get_session(), next(iter(key))
    rows = db.execute(select(Share, User).outerjoin(User, User.id == Share.user_id)
                      .where(getattr(Share, column) == item.id).order_by(Share.id)).all()
    links = db.execute(select(Link).where(getattr(Link, column) == item.id, Link.revoked_at.is_(None))
                       .order_by(Link.id.desc())).scalars()
    return jsonify(
        people=[{"id": s.id, "role": s.role, "name": u.label if u else s.email, "detail": f"@{u.username}" if u else
                 "Invited, waiting for this email to be verified"} for s, u in rows],
        links=[link_json(link) for link in links])


@bp.post("/shares")
@login_required
def add_share():
    limit("share", 60, 3600)
    data = body(file_id=(int, None), folder_id=(int, None), who=str, role=str)
    if data["role"] not in GRANTABLE:
        raise ApiError(400, "invalid", "Unknown role.")
    item, key = _target(data)
    if item.trashed_at is not None:
        raise ApiError(409, "state", "Restore this item before sharing it.")
    person, email = _find_person(data["who"])
    if person is not None and person.id == g.user.id:
        raise ApiError(400, "self", "This is already yours.")
    db = get_session()
    column = getattr(Share, next(iter(key)))
    who = Share.user_id == person.id if person else Share.email == email
    share = db.execute(select(Share).where(column == item.id, who)).scalar_one_or_none()
    if share is None:
        share = Share(owner_id=g.user.id, user_id=person.id if person else None, email=None if person else email, **key)
        db.add(share)
    share.role = data["role"]
    record("shared", item.name, with_=person.label if person else email, role=data["role"],
           file_id=data["file_id"], folder_id=data["folder_id"])
    config = current_app.config
    if external.mail_enabled(config) and (email or (person and person.email_verified)):
        jobs.enqueue("mail", to=email or person.email, subject=f"{g.user.label} shared “{item.name}” with you", text=(
            f"{g.user.label} shared “{item.name}” with you on {config['BRAND_NAME']}.\n\n"
            f"Open it here: {config['PUBLIC_URL']}/shared\n\n"
            "If you are new, sign up with this email address and confirm it to get access."))
    db.commit()
    jobs.wake()
    if person:
        current_app.extensions["events"].publish([person.id], "shared", name=item.name, by=g.user.label)
    return jsonify(ok=True), 201


def _my_share(share_id: int) -> Share:
    share = get_session().get(Share, share_id)
    if share is None or g.user.id not in (share.owner_id, share.user_id):
        raise not_found()
    return share


@bp.patch("/shares/<int:share_id>")
@login_required
def change_share(share_id: int):
    share, role = _my_share(share_id), body(role=str)["role"]
    if share.owner_id != g.user.id:
        raise not_found()
    if role not in GRANTABLE:
        raise ApiError(400, "invalid", "Unknown role.")
    share.role = role
    get_session().commit()
    return jsonify(ok=True)


@bp.delete("/shares/<int:share_id>")
@login_required
def remove_share(share_id: int):
    """The owner revokes access, or the recipient leaves."""
    share, db = _my_share(share_id), get_session()
    item = db.get(File, share.file_id) if share.file_id else db.get(Folder, share.folder_id)
    record("unshared", item.name if item else "", owner_id=share.owner_id, file_id=share.file_id, folder_id=share.folder_id)
    user_id, owner_id = share.user_id, share.owner_id
    db.delete(share)
    db.commit()
    current_app.extensions["events"].publish([user_id, owner_id], "drive")
    return jsonify(ok=True)


# --- links: owner side ------------------------------------------------------------------------

@bp.post("/links")
@login_required
def create_link():
    limit("link", 100, 3600)
    data = body(file_id=(int, None), folder_id=(int, None), permission=str, password=(str, ""), days=(int, 0))
    item, key = _target(data)
    allowed = ("view", "download") if isinstance(item, File) else ("view", "download", "edit", "drop")
    if data["permission"] not in allowed:
        raise ApiError(400, "invalid", "Unknown permission for this item.")
    if item.trashed_at is not None:
        raise ApiError(409, "state", "Restore this item before sharing it.")
    if not 0 <= data["days"] <= 3650:
        raise ApiError(400, "invalid", "Choose an expiry within ten years.")
    if data["password"] and not 4 <= len(data["password"]) <= 128:
        raise ApiError(400, "invalid", "Link passwords need at least 4 characters.")
    db = get_session()
    live = db.execute(select(func.count()).select_from(Link).where(
        Link.owner_id == g.user.id, Link.revoked_at.is_(None))).scalar_one()
    if live >= plans(current_app.config)[drive.active_plan(g.user)]["links"]:
        raise ApiError(403, "plan_limit", "Your plan's limit of active links is reached. Turn off some links first.")
    token = secrets.token_urlsafe(24)
    link = Link(owner_id=g.user.id, token_hash=digest(token), permission=data["permission"], **key,
                token_sealed=current_app.extensions["keyring"].seal(g.user.enc_secret, token.encode(), "link"),
                password_hash=generate_password_hash(data["password"]) if data["password"] else None,
                expires_at=utcnow() + timedelta(days=data["days"]) if data["days"] else None)
    db.add(link)
    record("link.created", item.name, file_id=data["file_id"], folder_id=data["folder_id"], permission=data["permission"])
    db.commit()
    return jsonify(link_json(link)), 201


@bp.delete("/links/<int:link_id>")
@login_required
def revoke_link(link_id: int):
    db = get_session()
    link = db.get(Link, link_id)
    if link is None or link.owner_id != g.user.id:
        raise not_found()
    link.revoked_at = utcnow()
    item = db.get(File, link.file_id) if link.file_id else db.get(Folder, link.folder_id)
    record("link.revoked", item.name if item else "", file_id=link.file_id, folder_id=link.folder_id)
    db.commit()
    return jsonify(ok=True)


# --- links: visitor side ----------------------------------------------------------------------

def open_link(token: str, unlocked: bool = True) -> Link:
    """Resolve a token to a live link; password-protected links need an unlock in this browser first."""
    db = get_session()
    link = db.execute(select(Link).where(Link.token_hash == digest(token))).scalar_one_or_none()
    owner = db.get(User, link.owner_id) if link else None
    if not link_is_live(link) or owner is None or owner.suspended:
        raise ApiError(404, "link_gone", "This link does not exist, has expired or was turned off.")
    if unlocked and link.password_hash and session.get(f"link{link.id}") != link.password_hash[-16:]:
        raise ApiError(401, "link_password", "This link is protected by a password.")
    return link


@bp.get("/s/<token>")
def link_info(token: str):
    limit("link-open", 300, 300, key=client_ip())
    link, db = open_link(token), get_session()
    owner = db.get(User, link.owner_id)
    item = db.get(File, link.file_id) if link.file_id else db.get(Folder, link.folder_id)
    if item is None or item.trashed_at is not None:
        raise ApiError(404, "link_gone", "This link does not exist, has expired or was turned off.")
    folder_id = request.args.get("folder", link.folder_id, int)
    out = {"owner": owner.label, "name": item.name, "permission": link.permission, "expires_at": drive.iso(link.expires_at),
           "type": "file" if link.file_id else "folder", "files": [], "folders": [], "crumbs": [],
           "max_upload": current_app.config["MAX_UPLOAD_BYTES"]}
    if link.permission != "drop":  # a file request never shows what is inside
        if link.file_id:
            files, folders = [item], []
        else:
            here = need_in_link(link, db.get(Folder, folder_id))
            for step in ancestors(db, here.id):
                out["crumbs"].insert(0, {"id": step.id, "name": step.name})
                if step.id == link.folder_id:
                    break
            files = list(db.execute(select(File).where(File.folder_id == here.id, File.trashed_at.is_(None))
                                    .order_by(func.lower(File.name)).limit(2000)).scalars())
            folders = list(db.execute(select(Folder).where(Folder.parent_id == here.id, Folder.trashed_at.is_(None))
                                      .order_by(func.lower(Folder.name)).limit(500)).scalars())
        out["files"], out["folders"] = drive.present(db, files, folders, None)
    if folder_id == link.folder_id:
        db.execute(update(Link).where(Link.id == link.id).values(visits=Link.visits + 1))
        db.commit()
    return jsonify(out)


@bp.post("/s/<token>/unlock")
def unlock_link(token: str):
    link = open_link(token, unlocked=False)
    limit("link-password", 10, 600, key=f"{client_ip()}:{link.id}")
    limit("link-password-all", 100, 600, key=str(link.id))
    if not link.password_hash or not check_password_hash(link.password_hash, body(password=str)["password"]):
        raise ApiError(403, "bad_password", "That password is not right.")
    session[f"link{link.id}"] = link.password_hash[-16:]
    return jsonify(ok=True)


@bp.get("/s/<token>/files/<int:file_id>/content")
def link_content(token: str, file_id: int):
    link, db = open_link(token), get_session()
    inline = request.args.get("inline") == "1"
    file = need_in_link(link, db.get(File, file_id))
    if not inline or file.mime not in INLINE:
        need_in_link(link, file, "downloader")
        if not request.headers.get("Range"):
            record("link.downloaded", file.name, owner_id=file.owner_id, file_id=file.id)
            db.commit()
    return send_version(file, db.get(FileVersion, file.version_id), inline)


@bp.get("/s/<token>/files/<int:file_id>/thumb")
def link_thumb(token: str, file_id: int):
    return thumb_response(need_in_link(open_link(token), get_session().get(File, file_id)))


@bp.get("/s/<token>/download")
def link_zip(token: str):
    limit("link-zip", 10, 600, key=client_ip())
    link, db = open_link(token), get_session()
    folder = need_in_link(link, db.get(Folder, request.args.get("folder", link.folder_id or 0, int)), "downloader")
    entries = collect([folder], [])
    if not entries:
        raise ApiError(404, "empty", "There is nothing to download here.")
    record("link.downloaded", folder.name, owner_id=folder.owner_id, folder_id=folder.id)
    db.commit()
    return zip_response(entries, f"{folder.name}.zip")


@bp.post("/s/<token>/uploads")
def link_upload(token: str):
    limit("link-upload", 200, 3600, key=client_ip())
    link, db = open_link(token), get_session()
    if link.permission not in ("edit", "drop"):
        raise ApiError(403, "forbidden", "This link does not accept files.")
    folder_id = link.folder_id
    if link.permission == "edit" and (wanted := body(folder_id=(int, None))["folder_id"]):
        folder_id = need_in_link(link, db.get(Folder, wanted), "editor").id
    return jsonify(upload_json(open_upload(link.owner_id, folder_id, None, link.id))), 201


def _link_upload(token: str, upload_id: str) -> Upload:
    upload = get_session().get(Upload, upload_id)
    if upload is None or upload.link_id != open_link(token).id:
        raise not_found()
    return upload


@bp.put("/s/<token>/uploads/<upload_id>/parts/<int:number>")
def link_part(token: str, upload_id: str, number: int):
    return put_part(_link_upload(token, upload_id), number)


@bp.get("/s/<token>/uploads/<upload_id>")
def link_upload_status(token: str, upload_id: str):
    return jsonify({**upload_json(_link_upload(token, upload_id)), "file_id": None})


@bp.post("/s/<token>/uploads/<upload_id>/complete")
def link_complete(token: str, upload_id: str):
    return complete_upload(_link_upload(token, upload_id))


@bp.post("/s/<token>/report")
def report_link(token: str):
    limit("report", 5, 3600, key=client_ip())
    link, data = open_link(token, unlocked=False), body(reason=str, details=(str, ""))
    if data["reason"] not in ("malware", "illegal", "privacy", "other"):
        raise ApiError(400, "invalid", "Choose a reason.")
    get_session().add(AbuseReport(link_id=link.id, owner_id=link.owner_id, reason=data["reason"],
                                  details=data["details"][:1000]))
    get_session().commit()
    return jsonify(ok=True), 201


# --- teams ------------------------------------------------------------------------------------

def _member(team_id: int, user_id: int) -> TeamMember | None:
    return get_session().execute(select(TeamMember).where(
        TeamMember.team_id == team_id, TeamMember.user_id == user_id)).scalar_one_or_none()


def _team(team_id: int, manage: bool = False) -> Team:
    team = get_session().get(Team, team_id)
    if team is None or (team.owner_id != g.user.id and (manage or _member(team_id, g.user.id) is None)):
        raise not_found()
    return team


@bp.get("/teams")
@login_required
def teams():
    db = get_session()
    joined = select(TeamMember.team_id).where(TeamMember.user_id == g.user.id)
    out = []
    for team in db.execute(select(Team).where(or_(Team.owner_id == g.user.id, Team.id.in_(joined))).order_by(Team.name)).scalars():
        members = db.execute(select(TeamMember, User).join(User, User.id == TeamMember.user_id)
                             .where(TeamMember.team_id == team.id).order_by(TeamMember.id)).all()
        owner = db.get(User, team.owner_id)
        out.append({"id": team.id, "name": team.name, "folder_id": team.folder_id, "mine": team.owner_id == g.user.id,
                    "owner": {"id": owner.id, "name": owner.label},
                    "members": [{"user_id": u.id, "name": u.label, "username": u.username, "role": m.role}
                                for m, u in members]})
    return jsonify(teams=out)


@bp.post("/teams")
@login_required
def create_team():
    name, db = drive.clean_name(body(name=str)["name"])[:80], get_session()
    count = db.execute(select(func.count()).select_from(Team).where(Team.owner_id == g.user.id)).scalar_one()
    if count >= plans(current_app.config)[drive.active_plan(g.user)]["teams"]:
        raise ApiError(403, "plan_limit", "Your plan's limit of teams is reached.")
    folder = Folder(owner_id=g.user.id, created_by=g.user.id, name=drive.free_name(db, g.user.id, None, name, Folder))
    db.add(folder)
    db.flush()
    team = Team(name=name, owner_id=g.user.id, folder_id=folder.id)
    db.add(team)
    record("team.created", name, folder_id=folder.id)
    changed((g.user.id, None))
    return jsonify(id=team.id, folder_id=folder.id), 201


@bp.put("/teams/<int:team_id>/members")
@login_required
def set_member(team_id: int):
    """Add a person or change their role."""
    team, data, db = _team(team_id, manage=True), body(who=str, role=str), get_session()
    if data["role"] not in GRANTABLE:
        raise ApiError(400, "invalid", "Unknown role.")
    person, _ = _find_person(data["who"])
    if person is None:
        raise ApiError(404, "no_user", "Nobody with that verified email is registered yet.")
    if person.id == team.owner_id:
        raise ApiError(400, "self", "The team owner always has full access.")
    member = _member(team.id, person.id)
    if member is None:
        member = TeamMember(team_id=team.id, user_id=person.id)
        db.add(member)
        record("team.joined", team.name, folder_id=team.folder_id, with_=person.label)
    member.role = data["role"]
    db.commit()
    current_app.extensions["events"].publish([person.id], "shared", name=team.name, by=g.user.label)
    return jsonify(ok=True)


@bp.delete("/teams/<int:team_id>/members/<int:user_id>")
@login_required
def remove_member(team_id: int, user_id: int):
    team, db = _team(team_id, manage=user_id != g.user.id), get_session()
    member = _member(team.id, user_id)
    if member is None:
        raise not_found()
    db.delete(member)
    db.commit()
    current_app.extensions["events"].publish([user_id, team.owner_id], "drive")
    return jsonify(ok=True)


@bp.delete("/teams/<int:team_id>")
@login_required
def delete_team(team_id: int):
    """Dissolve the team. Its folder and files stay with the owner."""
    team, db = _team(team_id, manage=True), get_session()
    record("team.deleted", team.name, folder_id=team.folder_id)
    db.delete(team)
    changed((g.user.id, None))
    return jsonify(ok=True)
