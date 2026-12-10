"""The spoken incident report route.

Only signed in users can file a report, and the alert goes to the emergency
contact stored on that user's account.
"""
import math
from datetime import datetime, timezone
from threading import Thread

from flask import Blueprint, jsonify

from accounts import current_user, json_body
from rate_limit import NoLimits, address_key, email_windows, report_windows, too_many, wait_words

MAX_TRANSCRIPT_CHARS = 2000


def coordinate(value, limit):
    """Return value as a float inside [-limit, limit], or None."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and -limit <= number <= limit else None


def alert_body(transcript, lat, lon):
    return (
        "Hello,\n\n"
        "This is an email to inform you about an emergency report submitted by someone who has you as an emergency contact. "
        "Please check your application for more information.\n\n"
        f'The transcript of the audio shared is: "{transcript}"\n\n'
        f"The location is: {lat}, {lon}\n\n"
        "Regards,\n"
        "Safe Stride Safety Team"
    )


def contact_status(contact, alerts_on, emailed, limited=False):
    """Say plainly what happened to the reporter's emergency contact.

    notified: the alert email went out. no_contact: the account has no
    contact email. alerts_off: this server has no mail settings, so nothing
    could be sent. limited: this address already got as many alerts as the
    app sends to one address in an hour or a day. failed: the mail server
    refused or could not be reached.
    """
    if limited:
        return "limited"
    if emailed:
        return "notified"
    if not contact:
        return "no_contact"
    if not alerts_on:
        return "alerts_off"
    return "failed"


def create_reports_blueprint(db, signer, classify, rescore, send_email, run_later=None,
                             alerts_enabled=lambda: True, limiter=None):
    """Build the blueprint.

    rescore(lon, lat, incident_type) updates the street scores, and run_later
    runs it off the request thread (tests pass a function that runs it now).
    alerts_enabled() says whether the server can send email at all, so the
    app can warn people before they count on an alert that never leaves.
    limiter caps reports per account and alert emails per address (see
    rate_limit.py). Without one nothing is limited.
    """
    limiter = limiter or NoLimits()
    if run_later is None:
        def run_later(task):
            Thread(target=task, daemon=True).start()

    bp = Blueprint("reports", __name__)

    @bp.route("/alerts", methods=["GET"])
    def alerts():
        return jsonify({"email": bool(alerts_enabled())})

    @bp.route("/report_audio", methods=["POST"])
    def report_audio():
        user, error = current_user(db.users, signer)
        if error:
            return error

        data = json_body()
        transcript = data.get("transcript")
        transcript = transcript.strip()[:MAX_TRANSCRIPT_CHARS] if isinstance(transcript, str) else ""
        lat = coordinate(data.get("lat"), 90)
        lon = coordinate(data.get("lon"), 180)
        if not transcript or lat is None or lon is None:
            return jsonify({"error": "Missing transcript or location"}), 400

        wait = limiter.take(f"reports:{user['_id']}", report_windows())
        if wait:
            return too_many(
                f"You have sent the most reports allowed for now. Try again in {wait_words(wait)}. "
                "If you are in danger, call 911.", wait)

        incident_type = classify(transcript)
        db.incident_reports.insert_one({
            "transcript": transcript,
            "incident_type": incident_type,
            "location": {"lat": lat, "lon": lon},
            "timestamp": datetime.now(timezone.utc),
            "user_id": user["_id"],
        })

        def update_scores():
            try:
                rescore(lon, lat, incident_type)
            except Exception as exc:
                print("Error updating graph in background:", exc)

        run_later(update_scores)

        contact = (user.get("emergency_contact") or {}).get("email")
        alerts_on = bool(alerts_enabled())
        limited = bool(contact and alerts_on and limiter.take(address_key(contact), email_windows()))
        emailed = bool(contact and alerts_on and not limited
                       and send_email(contact, "Emergency Report", alert_body(transcript, lat, lon)))

        return jsonify({
            "incident_type": incident_type,
            "location": {"lat": lat, "lon": lon},
            "contact_notified": emailed,
            "contact_status": contact_status(contact, alerts_on, emailed, limited),
            "status": "Report received and processing in background",
        })

    return bp
