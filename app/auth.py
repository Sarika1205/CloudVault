"""Registration, login and logout."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_user, logout_user
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from app.models import User, get_session
from app.services import crypto

bp = Blueprint("auth", __name__)

_USERNAME = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD_LENGTH = 8


def _safe_next(target: str | None) -> str | None:
    """Only allow same-site relative redirects (prevents open redirects)."""
    if target and not urlparse(target).netloc and target.startswith("/") and not target.startswith("//"):
        return target
    return None


@bp.route("/register", methods=["GET", "POST"])
def register():
    """Create an account. Only a salted hash of the password is stored."""
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        error = None
        if not _USERNAME.match(username):
            error = "Username must be 3-32 characters: letters, digits, . _ -"
        elif not _EMAIL.match(email):
            error = "Enter a valid email address."
        elif len(password) < MIN_PASSWORD_LENGTH:
            error = f"Password must be at least {MIN_PASSWORD_LENGTH} characters."
        if error is None:
            db = get_session()
            exists = db.execute(select(User.id).where(or_(User.username == username, User.email == email))).first()
            if exists:
                error = "That username or email is already registered."
            else:
                user = User(
                    username=username,
                    email=email,
                    password_hash=generate_password_hash(password),  # scrypt + random salt
                    enc_secret=crypto.generate_user_secret(),
                )
                db.add(user)
                try:
                    db.commit()
                except IntegrityError:  # lost a race with a concurrent registration
                    db.rollback()
                    error = "That username or email is already registered."
                else:
                    flash("Account created. Please log in.", "success")
                    return redirect(url_for("auth.login"))
        flash(error, "danger")
    return render_template("register.html")


@bp.route("/login", methods=["GET", "POST"])
def login():
    """Log a user in with username and password."""
    if current_user.is_authenticated:
        return redirect(url_for("main.dashboard"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = get_session().execute(select(User).where(User.username == username)).scalar_one_or_none()
        if user is not None and check_password_hash(user.password_hash, password):
            login_user(user)
            return redirect(_safe_next(request.args.get("next")) or url_for("main.dashboard"))
        flash("Invalid username or password.", "danger")
    return render_template("login.html")


@bp.route("/logout", methods=["POST"])
def logout():
    """Log the current user out."""
    logout_user()
    flash("Logged out.", "info")
    return redirect(url_for("auth.login"))
