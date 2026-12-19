"""HelpNear prototype: application server logic.

The Flask pages call only these functions. This module knows which database
holds what and routes every query to the right regional database.
"""
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

import config
import db

User = dict[str, Any]
Row = dict[str, Any]
Form = Mapping[str, str]

ALREADY_TAKEN = "Already taken. Someone was faster, thank you anyway!"
MAX_VOLUNTEERS_PER_REQUEST = 5
# Statuses the owner or an operator may set by hand. "taken" is set only by
# accept_request, so that the volunteer count stays consistent.
CLOSING_STATUSES = ("done", "cancelled")
SEARCH_STATUSES = ("open", "taken", "done", "cancelled")

# Number of volunteers currently working on a request (r = requests row).
ACTIVE_VOLUNTEERS_SQL = ("(SELECT COUNT(*) FROM assignments a "
                         "WHERE a.request_id=r.request_id AND a.status='active') AS taken_by")


class ServiceError(Exception):
    """The action cannot be done. The message is shown to the user as is."""


class NotAllowed(ServiceError):
    """The user's role or region does not allow this action."""


class InvalidInput(ServiceError):
    """A form field is missing or has a wrong value."""


class NotFound(ServiceError):
    """The requested object does not exist."""


def now() -> str:
    """Current UTC time as stored in the databases (seconds precision)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _rows(conn: sqlite3.Connection, sql: str, params: Sequence[Any] = ()) -> list[Row]:
    """Run a query and return plain dicts, which templates and callers can extend."""
    return [dict(row) for row in conn.execute(sql, params)]


def _to_int(value: Any, field: str) -> int:
    """Parse an integer form field.

    Args:
        value: raw form value.
        field: human name of the field for the error message.
    Returns:
        The integer.
    Raises:
        InvalidInput: the value is missing or not a whole number.
    """
    try:
        return int(value)
    except (TypeError, ValueError):
        raise InvalidInput(f"Please choose a valid {field}.") from None


def _require_region(region_id: str | None) -> str:
    """Check that a region code exists.

    Args:
        region_id: region code from a form or URL.
    Returns:
        The same code.
    Raises:
        InvalidInput: unknown region.
    """
    if region_id not in config.REGIONS:
        raise InvalidInput(f"Unknown region {region_id!r}.")
    return region_id


def _require_category(category_id: Any) -> int:
    """Check that a help category exists.

    Args:
        category_id: raw form value.
    Returns:
        The category id as an integer.
    Raises:
        InvalidInput: missing or unknown category.
    """
    category = _to_int(category_id, "kind of help")
    if category not in category_names():
        raise InvalidInput("Please choose a valid kind of help.")
    return category


# ------------------------------------------------------------------ central data

def get_user(user_id: int) -> User | None:
    """One user with identity check and work regions.

    Args:
        user_id: user id.
    Returns:
        User dict with "verified", "method" and "regions" (volunteers'
        work regions, otherwise just the home region), or None.
    """
    with db.central() as conn:
        row = conn.execute(
            "SELECT u.*, i.verified, i.method FROM users u "
            "LEFT JOIN identity_checks i ON i.user_id = u.user_id WHERE u.user_id=?",
            (user_id,)).fetchone()
        if not row:
            return None
        user = dict(row)
        user["regions"] = [r["region_id"] for r in conn.execute(
            "SELECT region_id FROM volunteer_regions WHERE user_id=? ORDER BY region_id", (user_id,))]
    if not user["regions"]:
        user["regions"] = [user["home_region_id"]]
    return user


def get_users(ids: Iterable[int | None]) -> dict[int, Row]:
    """Many users in one query to central.

    Args:
        ids: user ids; None values and duplicates are ignored.
    Returns:
        {user_id: row with name, phone, role, home region and verified flag}.
    """
    unique_ids = list({i for i in ids if i is not None})
    if not unique_ids:
        return {}
    with db.central() as conn:
        rows = _rows(
            conn,
            "SELECT u.user_id, u.name, u.phone, u.role, u.home_region_id, i.verified FROM users u "
            "LEFT JOIN identity_checks i ON i.user_id=u.user_id "
            f"WHERE u.user_id IN ({','.join('?' * len(unique_ids))})",
            unique_ids)
    return {row["user_id"]: row for row in rows}


def _two_per_region(users: list[Row]) -> list[Row]:
    """Keep at most two users per home region, in the given order."""
    shown: dict[str, int] = {}
    short_list = []
    for user in users:
        region_id = user["home_region_id"]
        if shown.get(region_id, 0) < 2:
            short_list.append(user)
            shown[region_id] = shown.get(region_id, 0) + 1
    return short_list


def demo_users() -> dict[str, list[Row]]:
    """A few users of every role for the login page.

    Returns:
        {role: users}. Requesters and verified volunteers are cut to two per
        region so the lists stay short.
    """
    with db.central() as conn:
        by_role = {role: _rows(
            conn,
            "SELECT u.user_id, u.name, u.home_region_id, i.verified FROM users u "
            "LEFT JOIN identity_checks i ON i.user_id=u.user_id "
            "WHERE role=? AND blocked=0 ORDER BY u.home_region_id, u.user_id", (role,))
            for role in ("requester", "volunteer", "operator", "admin")}
    by_role["requester"] = _two_per_region(by_role["requester"])
    by_role["volunteer"] = _two_per_region([u for u in by_role["volunteer"] if u["verified"]])
    return by_role


def categories() -> list[Row]:
    """All help categories, sorted by name."""
    with db.central() as conn:
        return _rows(conn, "SELECT * FROM help_categories ORDER BY name")


def category_names() -> dict[int, str]:
    """Help categories as {category_id: name}."""
    return {c["category_id"]: c["name"] for c in categories()}


def regions() -> list[Row]:
    """All regions with their active copy, from central."""
    with db.central() as conn:
        return _rows(conn, "SELECT * FROM regions ORDER BY region_id")


def municipalities(region_id: str) -> list[str]:
    """Municipalities of a region, sorted, for the form drop-downs."""
    return sorted(config.MUNICIPALITIES[region_id])


# ------------------------------------------------------------------ requests

def _request_owner(user: User, for_user_id: Any) -> tuple[User, bool]:
    """Who a new request belongs to.

    Args:
        user: logged-in user.
        for_user_id: the caller an operator creates the request for.
    Returns:
        (owner, created_by_operator).
    Raises:
        NotAllowed: wrong role, blocked account or a person outside the
            operator's region.
    """
    if user["blocked"]:
        raise NotAllowed("Your account is blocked.")
    if user["role"] == "requester":
        return user, False
    if user["role"] != "operator":
        raise NotAllowed("Only people who need help and operators create requests.")
    owner = get_user(_to_int(for_user_id, "person who called"))
    if (not owner or owner["role"] != "requester"
            or owner["home_region_id"] != user["home_region_id"]):
        raise NotAllowed("Operators create requests only for people of their own region.")
    return owner, True


def _next_request_id(conn: sqlite3.Connection, region_id: str) -> str:
    """Next free request id of a region, e.g. PIR-00753.

    Must run inside a write transaction, otherwise two requests could get
    the same id.
    """
    number = conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0] + 1
    while conn.execute("SELECT 1 FROM requests WHERE request_id=?",
                       (f"{region_id}-{number:05d}",)).fetchone():
        number += 1
    return f"{region_id}-{number:05d}"


def create_request(user: User, form: Form, for_user_id: Any = None) -> str:
    """Scenario 1: a person, or an operator for them, creates a help request.

    The request is written only to the database of its region (horizontal
    fragmentation). The trigger logs it, and the replication worker copies
    it to the backup in the neighbour region a few seconds later.

    Args:
        user: logged-in requester or operator.
        form: category_id, description, municipality, district, address,
            volunteers_needed and optionally region_id (requesters only).
        for_user_id: the caller, when an operator creates the request.
    Returns:
        The new request id.
    """
    owner, by_operator = _request_owner(user, for_user_id)
    region_id = owner["home_region_id"] if by_operator else form.get("region_id") or owner["home_region_id"]
    _require_region(region_id)
    category_id = _require_category(form.get("category_id"))
    description = (form.get("description") or "").strip()
    if not description:
        raise InvalidInput("Please describe what you need.")
    needed = _to_int(form.get("volunteers_needed") or 1, "number of volunteers")
    needed = max(1, min(MAX_VOLUNTEERS_PER_REQUEST, needed))
    with db.region(region_id) as conn, db.transaction(conn, immediate=True):
        request_id = _next_request_id(conn, region_id)
        conn.execute(
            "INSERT INTO requests (request_id, user_id, category_id, region_id, municipality, "
            "district, address, description, volunteers_needed, status, created_by_operator, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?, 'open', ?, ?)",
            (request_id, owner["user_id"], category_id, region_id, form.get("municipality"),
             form.get("district"), form.get("address"), description, needed, int(by_operator), now()))
    return request_id


def _attach_names(rows: list[Row]) -> list[Row]:
    """Add category name and requester name and ID badge to request rows.

    Names live in central, requests in regions, so they are joined here in
    the application server instead of in SQL.

    Args:
        rows: request rows; changed in place.
    Returns:
        The same rows.
    """
    names = category_names()
    users = get_users(r["user_id"] for r in rows)
    for row in rows:
        requester = users.get(row["user_id"], {})
        row["category"] = names.get(row["category_id"], "?")
        row["requester_name"] = requester.get("name", "?")
        row["requester_verified"] = bool(requester.get("verified"))
    return rows


def _search_sql(category_id: int | None, status: str | None, text: str | None,
                limit: int) -> tuple[str, list[Any]]:
    """Build the request search query that runs in every chosen region."""
    sql = f"SELECT r.*, {ACTIVE_VOLUNTEERS_SQL} FROM requests r WHERE 1=1"
    params: list[Any] = []
    if status:
        sql += " AND r.status=?"
        params.append(status)
    if category_id:
        sql += " AND r.category_id=?"
        params.append(category_id)
    if text:
        sql += " AND (r.description LIKE ? OR r.municipality LIKE ? OR r.district LIKE ?)"
        params += [f"%{text}%"] * 3
    sql += " ORDER BY r.created_at DESC LIMIT ?"
    params.append(limit)
    return sql, params


def search_requests(region_ids: Iterable[str], category_id: Any = None, status: str | None = "open",
                    text: str | None = None, limit: int = 200) -> tuple[list[Row], list[Row]]:
    """Search one or many regional databases and merge the results.

    A volunteer normally searches only their own regions (fast, local).
    After the feedback on Part 1, anyone can also search other regions or the
    whole of Finland: the query is sent to every regional database (fan-out)
    and the results are merged here.

    Args:
        region_ids: regions to query.
        category_id: only this help category, or None for all.
        status: only this status, or None for any.
        text: word to look for in description, municipality and district.
        limit: maximum number of rows in the merged result.
    Returns:
        (newest rows first, one stats dict per database: region_id,
        copy_name, rows, ms).
    """
    if status and status not in SEARCH_STATUSES:
        raise InvalidInput(f"Unknown status {status!r}.")
    category = _to_int(category_id, "kind of help") if category_id else None
    sql, params = _search_sql(category, status, text, limit)
    rows: list[Row] = []
    stats = []
    for region_id in region_ids:
        _require_region(region_id)
        started = time.perf_counter()
        # Resolve the copy once, so the stats show the copy that answered.
        copy = db.active_copy(region_id)
        with db.region(region_id, copy) as conn:
            found = _rows(conn, sql, params)
        stats.append({"region_id": region_id, "copy_name": copy, "rows": len(found),
                      "ms": round((time.perf_counter() - started) * 1000, 1)})
        rows += found
    rows.sort(key=lambda r: r["created_at"], reverse=True)
    return _attach_names(rows[:limit]), stats


def my_requests(user: User) -> list[Row]:
    """Requests created by a person. They all live in the home region.

    Args:
        user: logged-in requester.
    Returns:
        Newest first, with names attached.
    """
    with db.region(user["home_region_id"]) as conn:
        rows = _rows(conn, f"SELECT r.*, {ACTIVE_VOLUNTEERS_SQL} FROM requests r "
                           "WHERE user_id=? ORDER BY created_at DESC", (user["user_id"],))
    return _attach_names(rows)


def my_assignments(user: User) -> list[Row]:
    """Requests a volunteer has accepted, from all their work regions.

    Args:
        user: logged-in volunteer.
    Returns:
        Up to 50 per region, newest first, with names attached.
    """
    rows: list[Row] = []
    for region_id in user["regions"]:
        with db.region(region_id) as conn:
            rows += _rows(
                conn,
                "SELECT r.*, a.accepted_at, a.status AS assignment_status FROM assignments a "
                "JOIN requests r ON r.request_id=a.request_id WHERE a.volunteer_id=? "
                "ORDER BY a.accepted_at DESC LIMIT 50", (user["user_id"],))
    rows.sort(key=lambda r: r["accepted_at"], reverse=True)
    return _attach_names(rows)


def _load_request(conn: sqlite3.Connection, request_id: str) -> dict[str, Any] | None:
    """Read a request and everything attached to it from its regional database.

    Returns:
        {"request", "assignments", "messages", "thanked", "complaints"} or
        None when the request does not exist.
    """
    request = conn.execute("SELECT * FROM requests WHERE request_id=?", (request_id,)).fetchone()
    if not request:
        return None
    return {
        "request": dict(request),
        "assignments": _rows(conn, "SELECT * FROM assignments WHERE request_id=? ORDER BY accepted_at",
                             (request_id,)),
        "messages": _rows(conn, "SELECT * FROM messages WHERE request_id=? ORDER BY sent_at", (request_id,)),
        "thanked": {row["volunteer_id"] for row in conn.execute(
            "SELECT volunteer_id FROM thanks WHERE request_id=?", (request_id,))},
        "complaints": _rows(conn, "SELECT * FROM complaints WHERE request_id=?", (request_id,)),
    }


def _access_rights(user: User, request: Row, assignments: list[Row]) -> dict[str, bool]:
    """What a user may see and do on one request page.

    Part 1, 4.2: the exact address is shown only to the owner, the volunteer
    who accepted and the operator of the request's region.
    """
    active_ids = {a["volunteer_id"] for a in assignments if a["status"] == "active"}
    is_owner = user["user_id"] == request["user_id"]
    is_helper = user["user_id"] in active_ids
    is_operator = user["role"] == "operator" and user["home_region_id"] == request["region_id"]
    return {
        "see_address": is_owner or is_helper or is_operator,
        "chat": is_owner or is_helper,
        "accept": user["role"] == "volunteer" and request["status"] == "open" and not is_helper,
        "owner": is_owner,
        "operator": is_operator,
        "complain": is_owner or is_helper,
    }


def get_request(request_id: str, user: User) -> dict[str, Any] | None:
    """One request with its volunteers, chat and the user's access rights.

    Args:
        request_id: e.g. PIR-00042.
        user: logged-in user; decides what is hidden.
    Returns:
        {"request", "assignments", "messages", "access", "copy",
        "complaints"}, or None when the request does not exist.
    """
    region_id = db.region_of(request_id)
    if region_id not in config.REGIONS:
        return None
    copy = db.active_copy(region_id)
    with db.region(region_id, copy) as conn:
        loaded = _load_request(conn, request_id)
    if not loaded:
        return None
    request, assignments, messages = loaded["request"], loaded["assignments"], loaded["messages"]
    _attach_names([request])
    people = get_users([request["user_id"]] + [a["volunteer_id"] for a in assignments]
                       + [m["sender_id"] for m in messages])
    for assignment in assignments:
        volunteer = people.get(assignment["volunteer_id"], {})
        assignment["name"] = volunteer.get("name", "?")
        assignment["phone"] = volunteer.get("phone")
        assignment["thanked"] = assignment["volunteer_id"] in loaded["thanked"]
    for message in messages:
        message["sender"] = people.get(message["sender_id"], {}).get("name", "?")

    access = _access_rights(user, request, assignments)
    if access["see_address"]:
        request["requester_phone"] = people.get(request["user_id"], {}).get("phone")
    else:
        request["address"] = None
        request["requester_phone"] = None
    return {"request": request, "assignments": assignments,
            "messages": messages if access["chat"] or access["operator"] else [],
            "access": access, "copy": copy,
            "complaints": loaded["complaints"] if access["operator"] else []}


def _require_request(request_id: str, user: User) -> dict[str, Any]:
    """Like get_request, but raises NotFound instead of returning None."""
    info = get_request(request_id, user)
    if not info:
        raise NotFound("Request not found.")
    return info


def accept_request(request_id: str, volunteer_id: int) -> tuple[bool, str]:
    """Scenario 2: a volunteer presses "I'll help".

    1. Central check: the volunteer is verified and not blocked.
    2. One short transaction in the regional database only, no distributed
       transaction: lock, count volunteers, insert the assignment, close the
       request when enough volunteers have accepted.
    BEGIN IMMEDIATE takes the write lock before the check, so when two
    volunteers press at the same moment the second one waits, then sees the
    first one's assignment and gets "Already taken".

    Args:
        request_id: e.g. PIR-00042.
        volunteer_id: user id of the volunteer.
    Returns:
        (accepted, message for the volunteer).
    """
    volunteer = get_user(volunteer_id)
    if not volunteer or volunteer["role"] != "volunteer":
        raise NotAllowed("Only volunteers can accept requests.")
    if volunteer["blocked"]:
        raise NotAllowed("Your account is blocked.")
    if not volunteer["verified"]:
        raise NotAllowed("Your ID has not been checked yet. Only verified volunteers can help.")
    region_id = db.region_of(request_id)
    if region_id not in config.REGIONS:
        raise NotFound("Request not found.")
    with db.region(region_id) as conn, db.transaction(conn, immediate=True):
        request = conn.execute("SELECT status, volunteers_needed FROM requests WHERE request_id=?",
                               (request_id,)).fetchone()
        if not request:
            raise NotFound("Request not found.")
        if request["status"] != "open":
            return False, ALREADY_TAKEN
        if conn.execute("SELECT 1 FROM assignments WHERE request_id=? AND volunteer_id=?",
                        (request_id, volunteer_id)).fetchone():
            return False, "You have already accepted this request."
        taken = conn.execute("SELECT COUNT(*) FROM assignments WHERE request_id=? AND status='active'",
                             (request_id,)).fetchone()[0]
        if taken >= request["volunteers_needed"]:
            return False, ALREADY_TAKEN
        conn.execute("INSERT INTO assignments (request_id, volunteer_id, accepted_at, status) "
                     "VALUES (?,?,?, 'active')", (request_id, volunteer_id, now()))
        if taken + 1 >= request["volunteers_needed"]:
            conn.execute("UPDATE requests SET status='taken' WHERE request_id=?", (request_id,))
    return True, "You accepted the request. The address and phone number are now visible."


def set_status(request_id: str, user: User, status: str) -> None:
    """The owner or the regional operator marks a request done or cancelled.

    Args:
        request_id: e.g. PIR-00042.
        user: logged-in user.
        status: "done" or "cancelled".
    """
    if status not in CLOSING_STATUSES:
        raise InvalidInput(f"Unknown status {status!r}.")
    info = _require_request(request_id, user)
    if not (info["access"]["owner"] or info["access"]["operator"]):
        raise NotAllowed("Only the person who asked for help can do this.")
    with db.region(db.region_of(request_id)) as conn, db.transaction(conn):
        # The status condition keeps a finished request from being reopened
        # or changed twice, for example by a double click.
        changed = conn.execute(
            "UPDATE requests SET status=? WHERE request_id=? AND status IN ('open', 'taken')",
            (status, request_id)).rowcount
        if not changed:
            raise InvalidInput("This request is already closed.")
        if status == "done":
            conn.execute("UPDATE assignments SET status='done' WHERE request_id=? AND status='active'",
                         (request_id,))


def send_message(request_id: str, user: User, text: str) -> None:
    """Add a chat message. Only the owner and the request's volunteers chat.

    Args:
        request_id: e.g. PIR-00042.
        user: logged-in user.
        text: message text, already stripped.
    """
    info = _require_request(request_id, user)
    if not info["access"]["chat"]:
        raise NotAllowed("Only the person and the volunteers of this request can chat.")
    region_id = db.region_of(request_id)
    with db.region(region_id) as conn, db.transaction(conn):
        conn.execute("INSERT INTO messages VALUES (?,?,?,?,?)",
                     (f"{region_id}-M{uuid.uuid4().hex[:10]}", request_id, user["user_id"], text, now()))


def thank(request_id: str, user: User, volunteer_id: Any) -> None:
    """Say thank you to a volunteer. Used instead of star ratings (Part 1, 2.1).

    Args:
        request_id: e.g. PIR-00042.
        user: the owner of the request.
        volunteer_id: a volunteer who accepted this request.
    """
    info = _require_request(request_id, user)
    if not info["access"]["owner"]:
        raise NotAllowed("Only the person who got help can say thank you.")
    volunteer = _to_int(volunteer_id, "volunteer")
    if volunteer not in {a["volunteer_id"] for a in info["assignments"]}:
        raise InvalidInput("This volunteer did not help with this request.")
    with db.region(db.region_of(request_id)) as conn, db.transaction(conn):
        conn.execute("INSERT OR IGNORE INTO thanks VALUES (?,?,?)", (request_id, volunteer, now()))


def complain(request_id: str, user: User, text: str) -> None:
    """Report a problem to the regional organisation.

    The report is about the other side: the owner reports the first
    volunteer, a volunteer reports the owner.

    Args:
        request_id: e.g. PIR-00042.
        user: the owner or a volunteer of the request.
        text: report text.
    """
    info = _require_request(request_id, user)
    if not info["access"]["complain"]:
        raise NotAllowed("Only the person and the volunteers of this request can report a problem.")
    request, assignments = info["request"], info["assignments"]
    if user["user_id"] != request["user_id"]:
        about = request["user_id"]
    else:
        about = assignments[0]["volunteer_id"] if assignments else None
    region_id = db.region_of(request_id)
    with db.central() as conn:
        org = conn.execute("SELECT org_id FROM organizations WHERE region_id=? LIMIT 1",
                           (region_id,)).fetchone()
    with db.region(region_id) as conn, db.transaction(conn):
        conn.execute("INSERT INTO complaints VALUES (?,?,?,?,?,?)",
                     (f"{region_id}-C{uuid.uuid4().hex[:8]}", request_id, about,
                      org["org_id"] if org else None, text, now()))


# ------------------------------------------------------------------ offers

def list_offers(region_ids: Iterable[str], category_id: Any = None, limit: int = 100) -> list[Row]:
    """Volunteer offers from the given regions, newest first.

    Args:
        region_ids: regions to query.
        category_id: only this help category, or None for all.
        limit: maximum number of offers.
    Returns:
        Offer rows with "category" and "volunteer" names attached.
    """
    sql, params = "SELECT * FROM offers", []
    if category_id:
        sql += " WHERE category_id=?"
        params.append(_to_int(category_id, "kind of help"))
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)
    rows: list[Row] = []
    for region_id in region_ids:
        with db.region(region_id) as conn:
            rows += _rows(conn, sql, params)
    names = category_names()
    volunteers = get_users(r["volunteer_id"] for r in rows)
    for row in rows:
        row["category"] = names.get(row["category_id"])
        row["volunteer"] = volunteers.get(row["volunteer_id"], {}).get("name", "?")
    rows.sort(key=lambda r: r["created_at"], reverse=True)
    return rows[:limit]


def create_offer(user: User, form: Form) -> None:
    """A volunteer offers help in one of their work regions.

    Args:
        user: logged-in volunteer.
        form: category_id, region_id, municipality, description, available_when.
    """
    if user["role"] != "volunteer":
        raise NotAllowed("Only volunteers create offers.")
    if user["blocked"]:
        raise NotAllowed("Your account is blocked.")
    region_id = form.get("region_id") or user["home_region_id"]
    if region_id not in user["regions"]:
        raise NotAllowed("You can only offer help in your own region(s).")
    category_id = _require_category(form.get("category_id"))
    with db.region(region_id) as conn, db.transaction(conn):
        conn.execute("INSERT INTO offers VALUES (?,?,?,?,?,?,?,?)",
                     (f"{region_id}-O{uuid.uuid4().hex[:8]}", user["user_id"], category_id, region_id,
                      form.get("municipality"), form.get("description"), form.get("available_when"), now()))


# ------------------------------------------------------------------ operator

def region_people(region_id: str, limit: int = 300) -> list[Row]:
    """People of a region that an operator can create requests for.

    Returns:
        Rows with user_id, name and phone, sorted by name.
    """
    with db.central() as conn:
        return _rows(conn, "SELECT user_id, name, phone FROM users WHERE role='requester' "
                           "AND home_region_id=? ORDER BY name LIMIT ?", (region_id, limit))


def region_complaints(region_id: str) -> list[Row]:
    """Latest 50 complaints of a region, with the name of the reported person."""
    with db.region(region_id) as conn:
        rows = _rows(conn, "SELECT * FROM complaints ORDER BY created_at DESC LIMIT 50")
    users = get_users(r["about_user_id"] for r in rows)
    for row in rows:
        row["about"] = users.get(row["about_user_id"], {}).get("name", "-")
    return rows


# ------------------------------------------------------------------ admin (central, eager)

def _require_admin(user: User) -> None:
    """Raise NotAllowed unless the user is an administrator."""
    if user["role"] != "admin":
        raise NotAllowed("Admins only.")


def set_blocked(admin: User, user_id: Any, blocked: bool) -> None:
    """Block or unblock a user.

    Blocking must work everywhere at once, so it is an eager write to both
    central copies.

    Args:
        admin: logged-in administrator.
        user_id: user to change.
        blocked: True to block, False to unblock.
    """
    _require_admin(admin)
    target = _to_int(user_id, "user")
    if target == admin["user_id"]:
        raise NotAllowed("You cannot block yourself.")
    if not get_user(target):
        raise NotFound("User not found.")
    db.central_write([("UPDATE users SET blocked=? WHERE user_id=?", (int(blocked), target))])


def add_category(admin: User, name: str) -> None:
    """Add a help category.

    Eager write to central; the trigger logs it and the worker pushes it to
    every regional database (lazy centralized replication).

    Args:
        admin: logged-in administrator.
        name: category name.
    """
    _require_admin(admin)
    name = name.strip()
    if not name:
        raise InvalidInput("Please give the category a name.")
    db.central_write([("INSERT INTO help_categories (name) VALUES (?)", (name,))])


def find_users(text: str, limit: int = 30) -> list[Row]:
    """Users whose name or email contains the text (admin search)."""
    pattern = f"%{text}%"
    with db.central() as conn:
        return _rows(
            conn,
            "SELECT u.user_id, u.name, u.role, u.home_region_id, u.blocked, i.verified FROM users u "
            "LEFT JOIN identity_checks i ON i.user_id=u.user_id "
            "WHERE u.name LIKE ? OR u.email LIKE ? ORDER BY u.name LIMIT ?",
            (pattern, pattern, limit))


# Tables counted on the Databases page, per kind of database.
STATUS_TABLES = {
    "central": ("users", "identity_checks", "help_categories", "organizations"),
    "region": ("requests", "assignments", "messages", "help_categories"),
}


def _count(conn: sqlite3.Connection, sql: str) -> int:
    """Run a COUNT query and return the number."""
    return conn.execute(sql).fetchone()[0]


def system_status() -> list[Row]:
    """Row counts and replication state of every database copy.

    Returns:
        One dict per database: label, path, role, counts, pending, lost, kind.
    """
    status = []
    for label, path, kind in db.all_database_files():
        with db.connection(path) as conn:
            status.append({
                "label": label,
                "path": path.replace(config.BASE_DIR, "."),
                "kind": kind,
                "role": conn.execute("SELECT role FROM node_info").fetchone()["role"],
                "counts": {t: _count(conn, f"SELECT COUNT(*) FROM {t}") for t in STATUS_TABLES[kind]},
                "pending": _count(conn, "SELECT COUNT(*) FROM replication_log WHERE status='pending'"),
                "lost": _count(conn, "SELECT COUNT(*) FROM replication_log WHERE status='lost'"),
            })
    return status


def recent_log(limit: int = 15) -> list[Row]:
    """Latest entries of the regional change logs, newest first.

    Args:
        limit: number of entries in the merged result.
    Returns:
        Log rows with region_id and a shortened row_json.
    """
    rows: list[Row] = []
    for region_id in config.REGIONS:
        with db.region(region_id, "primary") as conn:
            rows += [dict(row, region_id=region_id) for row in conn.execute(
                "SELECT log_id, tbl, op, created_at, status, applied_at, substr(row_json,1,90) AS row_json "
                "FROM replication_log ORDER BY log_id DESC LIMIT ?", (limit,))]
    rows.sort(key=lambda r: r["created_at"], reverse=True)
    return rows[:limit]


# ------------------------------------------------------------------ concurrency demo

CONCURRENCY_DEMO_REGION = "PIR"


def _demo_request_and_volunteers(region_id: str) -> tuple[str | None, list[int]]:
    """Newest open single-volunteer request of a region and two verified
    volunteers who work there."""
    with db.region(region_id) as conn:
        request = conn.execute("SELECT request_id FROM requests WHERE status='open' AND volunteers_needed=1 "
                               "ORDER BY created_at DESC LIMIT 1").fetchone()
    with db.central() as conn:
        volunteers = [row["user_id"] for row in conn.execute(
            "SELECT u.user_id FROM users u JOIN identity_checks i ON i.user_id=u.user_id "
            "JOIN volunteer_regions v ON v.user_id=u.user_id "
            "WHERE u.role='volunteer' AND i.verified=1 AND u.blocked=0 AND v.region_id=? LIMIT 2",
            (region_id,))]
    return (request["request_id"] if request else None), volunteers


def _press_at_same_moment(request_id: str, volunteer_ids: list[int]) -> dict[int, tuple[bool, str]]:
    """Each volunteer presses "I'll help" in their own thread, released together.

    Returns:
        {volunteer_id: result of accept_request}.
    """
    barrier = threading.Barrier(len(volunteer_ids))
    results: dict[int, tuple[bool, str]] = {}

    def press(volunteer_id: int) -> None:
        barrier.wait()
        try:
            results[volunteer_id] = accept_request(request_id, volunteer_id)
        except ServiceError as exc:
            results[volunteer_id] = (False, str(exc))

    threads = [threading.Thread(target=press, args=(v,)) for v in volunteer_ids]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def concurrency_demo() -> dict[str, Any] | None:
    """Two volunteers press "I'll help" on the same Pirkanmaa request at the
    same moment; exactly one of them must win.

    Returns:
        {"request_id", "results": [{"volunteer", "ok", "message"}]}, or None
        when there is no open request or fewer than two volunteers.
    """
    request_id, volunteers = _demo_request_and_volunteers(CONCURRENCY_DEMO_REGION)
    if not request_id or len(volunteers) < 2:
        return None
    results = _press_at_same_moment(request_id, volunteers)
    names = get_users(volunteers)
    return {"request_id": request_id,
            "results": [{"volunteer": names[v]["name"], "ok": results[v][0], "message": results[v][1]}
                        for v in volunteers]}
