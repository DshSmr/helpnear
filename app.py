"""HelpNear prototype: web front end (Flask).

Run:  python app.py   then open http://127.0.0.1:5000
(First time: python mockdata.py to create the databases.)
"""
import os
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import Any

from flask import Flask, flash, g, redirect, render_template, request, session, url_for
from werkzeug.wrappers import Response

import config
import db
import replication
import service

app = Flask(__name__)
app.secret_key = config.SECRET_KEY

User = service.User


# ------------------------------------------------------------------ helpers

def current_user() -> User | None:
    """Logged-in user, read from central once per HTTP request.

    Returns:
        User dict, or None when nobody is logged in.
    """
    if "user" not in g:
        user_id = session.get("user_id")
        g.user = service.get_user(user_id) if user_id else None
    return g.user


def login_required(view: Callable[..., Any]) -> Callable[..., Any]:
    """Decorator: redirect to the login page unless an active user is logged
    in, and pass that user to the view as the first argument."""
    @wraps(view)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        user = current_user()
        if not user:
            return redirect(url_for("login"))
        if user["blocked"]:
            session.clear()
            flash("Your account is blocked.", "error")
            return redirect(url_for("login"))
        return view(user, *args, **kwargs)
    return wrapper


def back_to_previous_page() -> Response:
    """Redirect to the page the user came from, or home.

    Only same-site referrers are followed, so a crafted Referer header cannot
    send the user to another site.
    """
    referrer = request.referrer
    if referrer and referrer.startswith(request.host_url):
        return redirect(referrer)
    return redirect(url_for("home"))


@app.context_processor
def globals_for_templates() -> dict[str, Any]:
    """Variables every template can use: the logged-in user and region names."""
    return {"me": current_user(),
            "region_names": {code: region.name for code, region in config.REGIONS.items()},
            "region_backup": {code: region.backup_region for code, region in config.REGIONS.items()}}


@app.template_filter("minutes")
def minutes(timestamp: str | None) -> str:
    """Show a stored timestamp as "2026-12-16 10:42" (no seconds, no T)."""
    return (timestamp or "")[:16].replace("T", " ")


@app.template_filter("ago")
def ago(timestamp: str | None) -> str:
    """Show a stored UTC timestamp the way people say it: "5 minutes ago",
    "yesterday", "3 days ago". Older dates are shown as "12 Nov"."""
    if not timestamp:
        return ""
    moment = datetime.fromisoformat(timestamp[:19]).replace(tzinfo=timezone.utc)
    seconds = int((datetime.now(timezone.utc) - moment).total_seconds())
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    if seconds < 86400:
        hours = seconds // 3600
        return f"{hours} hour{'s' if hours > 1 else ''} ago"
    days = seconds // 86400
    if days == 1:
        return "yesterday"
    if days < 14:
        return f"{days} days ago"
    return f"{moment.day} {moment:%b}"


# Photo shown on a request card, by help category id. The three photos come
# from the approved design; each one stands for a group of similar categories.
CATEGORY_PHOTOS = {1: "market.jpg", 5: "market.jpg", 2: "snow.jpg", 4: "snow.jpg", 9: "snow.jpg"}
DEFAULT_PHOTO = "walk.jpg"

try:
    from zoneinfo import ZoneInfo
    LOCAL_TIME = ZoneInfo("Europe/Helsinki")
except Exception:  # Windows without the tzdata package: Finnish winter time.
    LOCAL_TIME = timezone(timedelta(hours=2))


@app.template_filter("photo")
def photo(category_id: int) -> str:
    """Static path of the card photo for a help category."""
    return "img/" + CATEGORY_PHOTOS.get(category_id, DEFAULT_PHOTO)


@app.template_filter("short_name")
def short_name(name: str | None) -> str:
    """"Aino Korhonen" becomes "Aino K.", the way names are shown to strangers."""
    parts = (name or "").split()
    if len(parts) < 2:
        return name or ""
    return f"{parts[0]} {parts[-1][0]}."


@app.template_filter("first_name")
def first_name(name: str | None) -> str:
    """First word of a name."""
    return (name or "").split(" ")[0]


@app.template_filter("clock")
def clock(timestamp: str | None, seconds: bool = False) -> str:
    """Stored UTC timestamp as Finnish local time, "14:06" or "14:06:18"."""
    if not timestamp:
        return ""
    moment = datetime.fromisoformat(timestamp[:19]).replace(tzinfo=timezone.utc).astimezone(LOCAL_TIME)
    return moment.strftime("%H:%M:%S" if seconds else "%H:%M")


@app.template_global()
def database_rows(status: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pair every primary database with its backup for the Databases table.

    Returns:
        One dict per database: name, primary and backup host, both roles and
        the number of changes still waiting to be copied.
    """
    by_label = {s["label"]: s for s in status}
    rows = [{"name": "Accounts (central)", "region_id": None,
             "primary_host": "Central", "backup_host": "Central backup",
             "primary": by_label["central (primary)"], "backup": by_label["central (backup)"]}]
    for region_id, region in config.REGIONS.items():
        rows.append({"name": region.name, "region_id": region_id,
                     "primary_host": region.name,
                     "backup_host": config.REGIONS[region.backup_region].name,
                     "primary": by_label[f"{region_id} primary"],
                     "backup": by_label[f"{region_id} backup"]})
    return rows


@app.template_global()
def towns_of(region_ids: list[str]) -> list[str]:
    """Sorted towns of the given regions, for the town drop-down."""
    return sorted(town for region_id in region_ids for town in config.MUNICIPALITIES[region_id])


@app.template_global()
def districts_by_town() -> dict[str, list[str]]:
    """Districts of every town, so the request form can offer known districts."""
    return {town: districts for region in config.MUNICIPALITIES.values()
            for town, districts in region.items()}


@app.template_global()
def district_key(row: dict[str, Any]) -> str:
    """Key that links a request card to its district on the map."""
    return f"{row.get('municipality')}/{row.get('district')}"


@app.template_global()
def district_points(region_ids: str | list[str], rows: list[dict[str, Any]] | None = None
                    ) -> list[dict[str, Any]]:
    """Every district of the given regions as a map point.

    Only the district centre from config is used, never an address, so the
    map can't reveal where a person lives before a volunteer accepts.

    Args:
        region_ids: one region code or a list of them.
        rows: requests to count per district (optional).
    """
    if isinstance(region_ids, str):
        region_ids = [region_ids]
    counts: dict[str, int] = {}
    for row in rows or []:
        counts[district_key(row)] = counts.get(district_key(row), 0) + 1
    points = []
    for region_id in region_ids:
        for town, districts in config.DISTRICTS[region_id].items():
            for district, (lat, lon) in districts.items():
                key = f"{town}/{district}"
                points.append({"key": key, "town": town, "district": district,
                               "label": town if district == "Keskusta" else district,
                               "lat": lat, "lon": lon, "count": counts.get(key, 0)})
    return points


@app.errorhandler(service.ServiceError)
@app.errorhandler(replication.FailoverError)
def show_error(exc: Exception) -> Response:
    """Show a refused action as a message on the previous page instead of an
    error page."""
    flash(str(exc), "error")
    return back_to_previous_page()


# ------------------------------------------------------------------ login

@app.route("/", methods=["GET", "POST"])
def login() -> Response | str:
    """Prototype login: choose a demo user (no passwords in the prototype)."""
    if request.method == "POST":
        user_id = request.form.get("user_id", type=int)
        user = service.get_user(user_id) if user_id else None
        if not user or user["blocked"]:
            flash("This user cannot log in.", "error")
            return redirect(url_for("login"))
        session["user_id"] = user_id
        return redirect(url_for("home"))
    return render_template("login.html", users=service.demo_users())


@app.route("/logout")
def logout() -> Response:
    """Forget the logged-in user."""
    session.clear()
    return redirect(url_for("login"))


@app.route("/home")
@login_required
def home(user: User) -> Response | str:
    """Start page, which depends on the user's role."""
    if user["role"] == "volunteer":
        return redirect(url_for("nearby"))
    if user["role"] == "requester":
        return render_template("my_requests.html", requests=service.my_requests(user))
    if user["role"] == "operator":
        return redirect(url_for("operator"))
    return redirect(url_for("system"))


# ------------------------------------------------------------------ scenario 1: create request

@app.route("/requests/new", methods=["GET", "POST"])
@login_required
def new_request(user: User) -> Response | str:
    """Form for a new help request, by a person or an operator for a caller."""
    if request.method == "POST":
        request_id = service.create_request(user, request.form, request.form.get("for_user_id"))
        flash(f"Request {request_id} saved in the {db.region_of(request_id)} regional database. "
              f"It will be copied to the backup in about {config.REPLICATION_LAG_SECONDS} s.", "ok")
        return redirect(url_for("request_detail", request_id=request_id))
    region_id = user["home_region_id"]
    people = service.region_people(region_id) if user["role"] == "operator" else []
    return render_template("new_request.html", categories=service.categories(),
                           municipalities=service.municipalities(region_id), people=people,
                           region_id=region_id)


# ------------------------------------------------------------------ scenario 2: volunteer

@app.route("/nearby")
@login_required
def nearby(user: User) -> str:
    """Open requests in the user's own regions. Local queries only."""
    category_id = request.args.get("category_id") or None
    rows, stats = service.search_requests(user["regions"], category_id=category_id)
    accepted = service.my_assignments(user) if user["role"] == "volunteer" else []
    return render_template("nearby.html", rows=rows, stats=stats, categories=service.categories(),
                           category_id=category_id, mine=accepted)


@app.route("/my-help")
@login_required
def my_help(user: User) -> Response | str:
    """Requests the volunteer has accepted."""
    if user["role"] != "volunteer":
        return redirect(url_for("home"))
    return render_template("my_help.html", rows=service.my_assignments(user))


@app.route("/search")
@login_required
def search(user: User) -> str:
    """Search in any region or in the whole of Finland (fan-out query)."""
    scope = request.args.get("scope", "ALL")
    if scope != "ALL" and scope not in config.REGIONS:
        scope = "ALL"
    region_ids = list(config.REGIONS) if scope == "ALL" else [scope]
    rows, stats = service.search_requests(
        region_ids,
        category_id=request.args.get("category_id") or None,
        status=request.args.get("status", "open") or None,
        text=request.args.get("text") or None)
    return render_template("search.html", rows=rows, stats=stats, categories=service.categories(),
                           args=request.args, scope=scope)


@app.route("/request/<request_id>")
@login_required
def request_detail(user: User, request_id: str) -> Response | str:
    """One request: details, volunteers, chat and the actions the user may take."""
    info = service.get_request(request_id, user)
    if not info:
        flash("Request not found.", "error")
        return redirect(url_for("home"))
    return render_template("request.html", **info)


@app.route("/request/<request_id>/accept", methods=["POST"])
@login_required
def accept(user: User, request_id: str) -> Response:
    """The "I'll help" button."""
    accepted, message = service.accept_request(request_id, user["user_id"])
    flash(message, "ok" if accepted else "error")
    return redirect(url_for("request_detail", request_id=request_id))


@app.route("/request/<request_id>/status", methods=["POST"])
@login_required
def change_status(user: User, request_id: str) -> Response:
    """Mark a request done or cancelled."""
    service.set_status(request_id, user, request.form.get("status", ""))
    return redirect(url_for("request_detail", request_id=request_id))


@app.route("/request/<request_id>/message", methods=["POST"])
@login_required
def message(user: User, request_id: str) -> Response:
    """Send a chat message. Empty messages are ignored."""
    text = request.form.get("text", "").strip()
    if text:
        service.send_message(request_id, user, text)
    return redirect(url_for("request_detail", request_id=request_id))


@app.route("/request/<request_id>/thank", methods=["POST"])
@login_required
def thank(user: User, request_id: str) -> Response:
    """The "Thank you" button next to a volunteer."""
    service.thank(request_id, user, request.form.get("volunteer_id"))
    flash("Thank you sent!", "ok")
    return redirect(url_for("request_detail", request_id=request_id))


@app.route("/request/<request_id>/complain", methods=["POST"])
@login_required
def complain(user: User, request_id: str) -> Response:
    """Send a report about this request to the regional organisation."""
    text = request.form.get("text", "").strip()
    if not text:
        raise service.InvalidInput("Please describe the problem.")
    service.complain(request_id, user, text)
    flash("Your report was sent to the regional organisation.", "ok")
    return redirect(url_for("request_detail", request_id=request_id))


# ------------------------------------------------------------------ offers

@app.route("/offers", methods=["GET", "POST"])
@login_required
def offers(user: User) -> Response | str:
    """List volunteer offers; volunteers can also add one."""
    if request.method == "POST":
        service.create_offer(user, request.form)
        flash("Offer saved.", "ok")
        return redirect(url_for("offers"))
    category_id = request.args.get("category_id") or None
    return render_template("offers.html", offers=service.list_offers(user["regions"], category_id),
                           categories=service.categories(), category_id=category_id,
                           municipalities=service.municipalities(user["home_region_id"]))


# ------------------------------------------------------------------ operator

@app.route("/operator")
@login_required
def operator(user: User) -> str:
    """Operator's overview of their region: latest requests and complaints."""
    if user["role"] != "operator":
        raise service.NotAllowed("Operators only.")
    region_id = user["home_region_id"]
    rows, _ = service.search_requests([region_id], status=None, limit=60)
    return render_template("operator.html", rows=rows, complaints=service.region_complaints(region_id))


# ------------------------------------------------------------------ system / admin

def _replicate_now(user: User, form: Any) -> None:
    """Run one replication round without waiting for the lag."""
    copied = replication.replicate_all(ignore_lag=True)
    flash(f"Replication run: {copied} changes copied.", "ok")


def _crash_region(user: User, form: Any) -> None:
    """Simulate a crash of one region's primary."""
    region_id = form.get("region_id", "")
    lost = replication.fail_primary(region_id)
    flash(f"Primary of {region_id} is DOWN. Backup took over. "
          f"Changes not yet replicated and lost: {lost}.", "error")


def _recover_region(user: User, form: Any) -> None:
    """Bring a crashed primary back from its backup."""
    region_id = form.get("region_id", "")
    replication.recover_primary(region_id)
    flash(f"Primary of {region_id} recovered from the backup.", "ok")


def _block_user(user: User, form: Any) -> None:
    """Block or unblock a user (eager write to both central copies)."""
    service.set_blocked(user, form.get("user_id"), form.get("blocked") == "1")
    flash("Saved to central primary AND central backup (eager replication).", "ok")


def _add_category(user: User, form: Any) -> None:
    """Add a help category in central; it reaches the regions lazily."""
    service.add_category(user, form.get("name", ""))
    flash("Category saved in central (both copies). It will appear in every region "
          f"in about {config.REPLICATION_LAG_SECONDS} s.", "ok")


ADMIN_ACTIONS: dict[str, Callable[[User, Any], None]] = {
    "replicate": _replicate_now,
    "fail": _crash_region,
    "recover": _recover_region,
    "block": _block_user,
    "category": _add_category,
}


def _render_system(concurrency_result: dict[str, Any] | None = None) -> str:
    """The Databases page, optionally with a concurrency test result."""
    query = request.args.get("q", "")
    return render_template("system.html", status=service.system_status(), regions=service.regions(),
                           log=service.recent_log(), demo=concurrency_result, q=query,
                           found=service.find_users(query) if query else [],
                           lag=config.REPLICATION_LAG_SECONDS)


@app.route("/system", methods=["GET", "POST"])
@login_required
def system(user: User) -> Response | str:
    """Databases page. Everybody can look; only admins can press the buttons."""
    if request.method == "GET":
        return _render_system()
    if user["role"] != "admin":
        raise service.NotAllowed("Admins only.")
    action = request.form.get("action", "")
    if action == "concurrency":
        # Rendered directly, not redirected, because the result is shown once.
        result = service.concurrency_demo()
        if not result:
            flash("No open Pirkanmaa request for one volunteer, or fewer than two volunteers.", "error")
        return _render_system(result)
    handler = ADMIN_ACTIONS.get(action)
    if not handler:
        raise service.InvalidInput(f"Unknown action {action!r}.")
    handler(user, request.form)
    return redirect(url_for("system", q=request.form.get("q", "")))


if __name__ == "__main__":
    if not os.path.exists(config.CENTRAL_PRIMARY):
        print("Databases not found, creating them with mock data first...")
        import mockdata
        mockdata.generate()
    replication.start_worker()
    app.run(debug=False, port=5000)
