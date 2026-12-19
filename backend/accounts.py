"""Sign up, log in and profile routes, plus the login token helpers.

The routes live in a blueprint built from its collaborators, so tests can
pass a fake users collection and mailer instead of MongoDB and SMTP.
"""
import re
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from bson.objectid import ObjectId
from bson.errors import InvalidId
from flask import Blueprint, jsonify, request

from rate_limit import (NoLimits, address_key, client_ip, email_windows, ip_login_failure_windows,
                        login_failure_windows, signup_windows, too_many, wait_words)


class TokenSigner:
    """Issue and check the HS256 login tokens the frontend sends back."""

    def __init__(self, secret_key, expiration_seconds):
        self.secret_key = secret_key
        self.expiration_seconds = expiration_seconds

    def issue(self, user_id, now=None):
        now = now or datetime.now(timezone.utc)
        payload = {"user_id": str(user_id), "exp": now + timedelta(seconds=self.expiration_seconds)}
        return jwt.encode(payload, self.secret_key, algorithm="HS256")

    def user_id(self, token):
        """Return the user id inside a valid token, or None for any bad token."""
        try:
            payload = jwt.decode(token, self.secret_key, algorithms=["HS256"])
        except jwt.InvalidTokenError:
            return None
        return payload.get("user_id")


def hash_password(password):
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt())


def check_password(password, hashed):
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed)
    except (TypeError, ValueError):
        return False


def json_body():
    """The request JSON as a dict, or an empty dict for a missing or bad body."""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def text_field(data, name):
    value = data.get(name)
    return value.strip() if isinstance(value, str) else ""


def valid_contact(contact):
    return isinstance(contact, dict) and text_field(contact, "name") and text_field(contact, "email")


# One @, no spaces and a dot in the domain is enough to catch typos without
# turning away real addresses. 254 characters is the most SMTP accepts.
EMAIL_PATTERN = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
MAX_EMAIL_LENGTH = 254
# Only new passwords need this length, so older accounts can still sign in.
MIN_PASSWORD_LENGTH = 8

INVALID_EMAIL = "Enter a valid email address."
INVALID_CONTACT_EMAIL = "Enter a valid email address for your emergency contact."
SHORT_PASSWORD = f"Use a password of at least {MIN_PASSWORD_LENGTH} characters."


def normal_email(value):
    """The address trimmed and in lowercase, the form every account is saved in."""
    return value.strip().lower() if isinstance(value, str) else ""


def valid_email(email):
    return len(email) <= MAX_EMAIL_LENGTH and EMAIL_PATTERN.fullmatch(email) is not None


def find_by_email(users, email):
    """The account for an email in any letter case.

    Accounts made before emails were saved in lowercase keep the case they
    were typed in, so those are found with an exact, case blind match.
    """
    return users.find_one({"email": email}) or users.find_one(
        {"email": {"$regex": f"^{re.escape(email)}$", "$options": "i"}})


def bad_request(message):
    return jsonify({"error": message}), 400


def checked_contact(contact):
    """(contact, None) with a trimmed name and lowercase email, or (None, error response)."""
    if not valid_contact(contact):
        return None, None
    email = normal_email(contact["email"])
    if not valid_email(email):
        return None, bad_request(INVALID_CONTACT_EMAIL)
    return {"name": text_field(contact, "name"), "email": email}, None


def unauthorized(message):
    return jsonify({"error": message}), 401


def current_user(users, signer):
    """Return (user, None) for the token's user, or (None, error response)."""
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return None, unauthorized("Authorization header missing or invalid")
    user_id = signer.user_id(header[len("Bearer "):].strip())
    if not user_id:
        return None, unauthorized("Invalid or expired token")
    try:
        user = users.find_one({"_id": ObjectId(user_id)})
    except InvalidId:
        user = None
    if not user:
        return None, unauthorized("User not found")
    return user, None


def public_profile(user):
    """What the signed in user may read about their own account."""
    contact = user.get("emergency_contact") or {}
    return {
        "id": str(user["_id"]),
        "email": user.get("email", ""),
        "name": user.get("name") or "",
        "emergency_contact": {"name": contact.get("name", ""), "email": contact.get("email", "")},
    }


def create_accounts_blueprint(users, signer, send_email, limiter=None, reports=None, on_reports_deleted=None):
    """Build the blueprint.

    limiter counts sign ups per address, failed logins and the emails sent
    to each contact (see rate_limit.py). Without one nothing is limited.
    reports is the incident reports collection, so deleting an account also
    deletes every report it filed. on_reports_deleted is called after that, so
    this copy of the backend takes them off its street scores right away.
    """
    limiter = limiter or NoLimits()
    bp = Blueprint("accounts", __name__)

    @bp.route("/signup", methods=["POST"])
    def signup():
        data = json_body()
        email = normal_email(data.get("email"))
        password = data.get("password")
        name = text_field(data, "name")

        if not email or not isinstance(password, str) or not password:
            return jsonify({"error": "Email and password are required"}), 400
        if not valid_email(email):
            return bad_request(INVALID_EMAIL)
        if len(password) < MIN_PASSWORD_LENGTH:
            return bad_request(SHORT_PASSWORD)
        contact, error = checked_contact(data.get("emergency_contact"))
        if error:
            return error
        if not contact:
            return jsonify({"error": "Emergency contact info required"}), 400
        wait = limiter.take("signup-ip:" + client_ip(request), signup_windows())
        if wait:
            return too_many(f"Too many accounts were created from this network. Try again in {wait_words(wait)}.",
                            wait)
        if find_by_email(users, email):
            return jsonify({"error": "User already exists"}), 409

        result = users.insert_one({
            "email": email,
            "password_hash": hash_password(password),
            "created_at": datetime.now(timezone.utc),
            "name": name,
            "emergency_contact": contact,
        })

        body = (
            f"Hello {contact['name']},\n\n"
            f"You have been listed as an emergency contact for a new Safe Stride user ({name or email}).\n"
            "You will be notified if your contact submits an emergency report from our app.\n\n"
            "Regards,\n"
            "Safe Stride Safety Team"
        )
        # Anyone can type any address here, so each address gets only a few
        # emails from the app however many accounts name it.
        if not limiter.take(address_key(contact["email"]), email_windows()):
            send_email(contact["email"], "You are an emergency contact for a new Safe Stride user", body)
        return jsonify({"token": signer.issue(result.inserted_id)})

    @bp.route("/login", methods=["POST"])
    def login():
        data = json_body()
        email = normal_email(data.get("email"))
        password = data.get("password")
        if not email or not isinstance(password, str) or not password:
            return jsonify({"error": "Email and password are required"}), 400

        # Failed attempts are counted per account and per network, so
        # nobody can keep guessing one password or sweep many accounts. A
        # network gets more room, since a campus or office shares one address.
        keys = (("login:" + email, login_failure_windows()),
                ("login-ip:" + client_ip(request), ip_login_failure_windows()))
        waits = [w for w in (limiter.blocked(k, windows) for k, windows in keys) if w]
        if waits:
            wait = max(waits)
            return too_many(f"Too many failed sign ins. Try again in {wait_words(wait)}.", wait)

        user = find_by_email(users, email)
        if not user or not check_password(password, user.get("password_hash")):
            for key, windows in keys:
                limiter.add(key, windows)
            return unauthorized("Invalid credentials")
        return jsonify({"token": signer.issue(user["_id"])})

    @bp.route("/me", methods=["GET"])
    def me():
        user, error = current_user(users, signer)
        if error:
            return error
        # A fresh token on every visit keeps people who use the app signed
        # in, so a report never fails because a session quietly ran out.
        return jsonify({**public_profile(user), "token": signer.issue(user["_id"])})

    @bp.route("/update_profile", methods=["PUT"])
    def update_profile():
        user, error = current_user(users, signer)
        if error:
            return error

        data = json_body()
        email = normal_email(data.get("email"))
        contact, error = checked_contact(data.get("emergency_contact"))
        if error:
            return error
        if not email or not contact:
            return jsonify({"error": "Missing required fields"}), 400
        if not valid_email(email):
            return bad_request(INVALID_EMAIL)

        other = find_by_email(users, email)
        if other and other["_id"] != user["_id"]:
            return jsonify({"error": "Another account already uses that email"}), 409

        users.update_one(
            {"_id": user["_id"]},
            {"$set": {"email": email, "emergency_contact": contact}},
        )
        return jsonify({"message": "Profile updated successfully"})

    @bp.route("/delete_account", methods=["POST"])
    def delete_account():
        """Delete the signed in account and every report it filed.

        The password is asked for again, so a token left on a shared phone
        cannot wipe the account, and wrong guesses count as failed logins.
        """
        user, error = current_user(users, signer)
        if error:
            return error
        password = json_body().get("password")
        if not isinstance(password, str) or not password:
            return bad_request("Enter your password to delete your account.")

        key = ("login:" + normal_email(user.get("email")), login_failure_windows())
        wait = limiter.blocked(*key)
        if wait:
            return too_many(f"Too many wrong passwords. Try again in {wait_words(wait)}.", wait)
        if not check_password(password, user.get("password_hash")):
            limiter.add(*key)
            return unauthorized("Wrong password")

        # Reports go first, so a failure part way never leaves reports that
        # point at an account nobody can sign in to any more.
        removed = reports.delete_many({"user_id": user["_id"]}).deleted_count if reports is not None else 0
        users.delete_one({"_id": user["_id"]})
        if removed and on_reports_deleted is not None:
            # This copy takes them off its street scores before its next route.
            on_reports_deleted()
        return jsonify({"deleted": True, "reports_deleted": removed})

    return bp
