import json
import os
import secrets
from contextlib import closing
from http.client import HTTPSConnection, HTTPException

import psycopg
from flask import Flask, jsonify, redirect, render_template, request, url_for
from psycopg.rows import dict_row

app = Flask(__name__)
PRIORITIES = ("Low", "Medium", "High")
MAX_DESCRIPTION_LENGTH = 2000
CLOUDFLARE_STATUS_HOST = "www.cloudflarestatus.com"
CLOUDFLARE_STATUS_PATH = "/api/v2/summary.json"
CLOUDFLARE_TIMEOUT_SECONDS = 2
MAX_SUMMARY_BYTES = 2 * 1024 * 1024


def require_api_key():
    expected_key = os.environ.get("TICKETING_API_KEY")
    if not expected_key:
        return jsonify({"error": "API authentication is not configured"}), 503

    provided_key = request.headers.get("X-API-Key", "")
    if not secrets.compare_digest(provided_key.encode(), expected_key.encode()):
        return jsonify({"error": "Unauthorized"}), 401

    return None


def connect_db():
    return psycopg.connect(
        host=os.environ["PGHOST"],
        port=5432,
        dbname=os.environ["PGDATABASE"],
        user=os.environ["PGUSER"],
        password=os.environ["PGPASSWORD"],
        row_factory=dict_row,
    )


def get_tickets():
    with connect_db() as conn:
        return conn.execute(
            "SELECT ticket_id, description, priority, status "
            "FROM tickets ORDER BY ticket_id"
        ).fetchall()


def insert_ticket(description, priority):
    with connect_db() as conn:
        conn.execute(
            "INSERT INTO tickets (description, priority, status) VALUES (%s, %s, %s)",
            (description, priority, "Open"),
        )


def get_cloudflare_status():
    try:
        with closing(HTTPSConnection(
            CLOUDFLARE_STATUS_HOST, timeout=CLOUDFLARE_TIMEOUT_SECONDS
        )) as connection:
            connection.request("GET", CLOUDFLARE_STATUS_PATH, headers={
                "Accept": "application/json",
                "User-Agent": "TeamYetiTicketing/1.0 (+https://github.com/Chizzlewub/300W-Yeti)",
            })
            with connection.getresponse() as response:
                if response.status != 200:
                    raise ValueError(f"Unexpected HTTP status {response.status}")
                body = response.read(MAX_SUMMARY_BYTES + 1)
                if len(body) > MAX_SUMMARY_BYTES:
                    raise ValueError("Status summary exceeded the response size limit")

        summary = json.loads(body)
        status = summary["status"]
        indicator = status["indicator"]
        description = status["description"]
        incidents = summary["incidents"]
        if not isinstance(indicator, str) or not isinstance(description, str):
            raise ValueError("Invalid overall status")
        if not isinstance(incidents, list):
            raise ValueError("Invalid incident list")
        public_incidents = []
        for incident in incidents:
            name = incident["name"]
            incident_status = incident["status"]
            if not isinstance(name, str) or not isinstance(incident_status, str):
                raise ValueError("Invalid incident")
            public_incidents.append({"name": name, "status": incident_status})
    except (OSError, HTTPException, ValueError, TypeError, KeyError, RecursionError) as exc:
        app.logger.warning("Cloudflare status unavailable (%s)", type(exc).__name__)
        return {
            "available": False,
            "indicator": None,
            "description": "Cloudflare status is temporarily unavailable.",
            "incidents": None,
        }

    return {
        "available": True,
        "indicator": indicator,
        "description": description,
        "incidents": public_incidents,
    }


@app.route("/api/tickets")
def api_tickets():
    auth_error = require_api_key()
    if auth_error is not None:
        return auth_error

    return jsonify(get_tickets())


@app.get("/api/dashboard")
def api_dashboard():
    auth_error = require_api_key()
    if auth_error is not None:
        return auth_error

    tickets = get_tickets()
    response = jsonify(tickets=tickets, cloudflare_status=get_cloudflare_status())
    response.cache_control.no_store = True
    return response


@app.get("/")
def home():
    return redirect(url_for("display_tickets"))


@app.get("/tickets")
def display_tickets():
    return render_dashboard(submitted=request.args.get("submitted") == "1")


@app.post("/tickets")
def submit_ticket():
    description = request.form.get("description", "").strip()
    priority = request.form.get("priority", "")

    if not description or len(description) > MAX_DESCRIPTION_LENGTH or "\0" in description:
        error = f"Enter a valid description of 1 to {MAX_DESCRIPTION_LENGTH} characters."
    elif priority not in PRIORITIES:
        error = "Choose Low, Medium, or High priority."
    else:
        try:
            insert_ticket(description, priority)
        except psycopg.Error:
            app.logger.exception("Could not save ticket")
            return render_dashboard(
                description=description, priority=priority,
                error="The ticket could not be saved. Please try again later.",
                status=503,
            )
        return redirect(url_for("display_tickets", submitted=1), code=303)

    return render_dashboard(
        description=description, priority=priority, error=error, status=400,
    )


def render_dashboard(description="", priority="Medium", error=None, status=200, submitted=False):
    try:
        tickets = get_tickets()
    except psycopg.Error:
        app.logger.exception("Could not load tickets")
        tickets = None
        status = 503

    return render_template(
        "tickets.html",
        tickets=tickets,
        cloudflare_status=get_cloudflare_status(),
        priorities=PRIORITIES,
        max_description_length=MAX_DESCRIPTION_LENGTH,
        description=description,
        priority=priority,
        error=error,
        submitted=submitted,
    ), status


# Admin Dashboard - Jeffrey Barnyak

import os
import secrets
from flask import session, abort, request, redirect, url_for, render_template

app.config["SECRET_KEY"] = os.environ.get("ADMIN_SESSION_SECRET")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Strict"
app.config["SESSION_COOKIE_SECURE"] = True

ADMIN_STATUSES = ("Open", "In Progress", "Resolved")


def admin_configured():
    return bool(
        os.environ.get("ADMIN_PASSWORD")
        and app.config.get("SECRET_KEY")
    )


def admin_csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(32)
    return session["csrf_token"]


def check_admin_csrf():
    token = request.form.get("csrf_token", "")
    expected = session.get("csrf_token", "")

    if not expected or not secrets.compare_digest(token, expected):
        abort(403)


@app.route("/admin", methods=["GET", "POST"])
def admin_dashboard():

    if not admin_configured():
        return "Admin dashboard is not configured.", 503

    if not session.get("admin_logged_in"):

        error = None

        if request.method == "POST":
            check_admin_csrf()

            password = request.form.get("password", "")
            expected = os.environ["ADMIN_PASSWORD"]

            if secrets.compare_digest(
                password.encode(), expected.encode()
            ):
                session.clear()
                session["admin_logged_in"] = True
                return redirect(url_for("admin_dashboard"))

            error = "Incorrect password."

        return render_template(
            "admin.html",
            logged_in=False,
            error=error,
            csrf_token=admin_csrf_token()
        )

    tickets = get_tickets()

    return render_template(
        "admin.html",
        logged_in=True,
        tickets=tickets,
        statuses=ADMIN_STATUSES,
        priorities=PRIORITIES,
        csrf_token=admin_csrf_token()
    )


@app.post("/admin/update/<int:ticket_id>")
def admin_update_ticket(ticket_id):

    if not admin_configured() or not session.get("admin_logged_in"):
        abort(403)

    check_admin_csrf()

    status = request.form.get("status")
    priority = request.form.get("priority")

    if status not in ADMIN_STATUSES:
        abort(400)

    if priority not in PRIORITIES:
        abort(400)

    with connect_db() as conn:
        conn.execute(
            "UPDATE tickets SET status = %s, priority = %s "
            "WHERE ticket_id = %s",
            (status, priority, ticket_id)
        )

    return redirect(url_for("admin_dashboard"), code=303)


@app.post("/admin/delete/<int:ticket_id>")
def admin_delete_ticket(ticket_id):

    if not admin_configured() or not session.get("admin_logged_in"):
        abort(403)

    check_admin_csrf()

    with connect_db() as conn:
        conn.execute(
            "DELETE FROM tickets WHERE ticket_id = %s",
            (ticket_id,)
        )

    return redirect(url_for("admin_dashboard"), code=303)


@app.post("/admin/logout")
def admin_logout():

    if not admin_configured() or not session.get("admin_logged_in"):
        abort(403)

    check_admin_csrf()
    session.clear()

    return redirect(url_for("admin_dashboard"))
