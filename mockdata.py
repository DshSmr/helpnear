"""HelpNear prototype: creates all databases and fills them with mock data.

Run:  python mockdata.py
It deletes the old databases in ./data and creates new ones.
Random but repeatable: the same seed always gives the same data.

The order of random calls defines the data, so reordering code below
changes the generated rows.
"""
import itertools
import random
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta

import config
import db
from db import Statement

SEED = 2026
START = datetime(2026, 6, 1)
END = datetime(2026, 12, 16, 12, 0)

# Share of users and requests per region, roughly by population.
WEIGHTS = {"HEL": 0.24, "UUS": 0.22, "VAR": 0.14, "PIR": 0.17, "EKA": 0.08, "POP": 0.15}
NEIGHBOURS = {"HEL": ["UUS"], "UUS": ["HEL", "EKA"], "VAR": ["PIR"], "PIR": ["VAR", "POP"],
              "EKA": ["UUS"], "POP": ["PIR"]}

FIRST = ["Aino", "Eino", "Helmi", "Juhani", "Liisa", "Matti", "Sanna", "Pekka", "Kaisa", "Mikko",
         "Anna", "Ville", "Elina", "Antti", "Laura", "Jari", "Tiina", "Timo", "Maria", "Olli",
         "Emma", "Leo", "Sofia", "Onni", "Venla", "Eetu", "Noora", "Aleksi", "Irma", "Raimo",
         "Daria", "Ahmed", "Olga", "Nguyen", "Fatima", "Erik", "Sara", "Lauri", "Hilkka", "Seppo"]
LAST = ["Virtanen", "Korhonen", "Mäkinen", "Nieminen", "Mäkelä", "Hämäläinen", "Laine", "Heikkinen",
        "Koskinen", "Järvinen", "Lehtonen", "Lehtinen", "Saarinen", "Salminen", "Heinonen", "Niemi",
        "Heikkilä", "Kinnunen", "Salonen", "Turunen", "Salo", "Laitinen", "Tuominen", "Rantanen",
        "Karjalainen", "Jokinen", "Mattila", "Savolainen", "Lahtinen", "Ahonen"]
STREETS = ["Koulukatu", "Kirkkokatu", "Rantatie", "Puistokatu", "Mannerheimintie", "Kauppakatu",
           "Koivutie", "Mäntytie", "Myllykatu", "Asemakatu", "Sairaalakatu", "Hämeenkatu"]

CATEGORIES = ["Shopping / groceries", "Moving and carrying", "Transport / a ride", "Snow work and yard",
              "Pharmacy errand", "Pet care", "Computer and phone help", "Company / a walk",
              "Small repairs at home", "Language help / forms", "Child care help", "Crisis help"]
MOVING = 1  # index of "Moving and carrying": often needs two volunteers

# Example texts per category index.
REQUEST_TEXTS = {
    0: ["Please buy food for me, I can't walk to the shop this week.",
        "I need milk, bread and coffee. I will pay with MobilePay.",
        "Could somebody bring groceries? My leg is broken."],
    1: ["Need two people to carry a sofa to the 3rd floor, no elevator.",
        "Moving to a new flat on Saturday, a few boxes and a bed.",
        "Help to carry a washing machine to the basement."],
    2: ["Ride to the health centre on Tuesday morning.",
        "I need a ride to the hospital for a check-up.",
        "Ride to the Kela office and back."],
    3: ["Snow in front of my door, I can't get out.", "Clear the snow from the car and the path.",
        "Rake the leaves in the garden."],
    4: ["Pick up my medicine from the pharmacy, the recipe is in the system.",
        "Bring medicine from Yliopiston Apteekki."],
    5: ["Walk my dog in the evenings this week.", "Feed my cat while I am in hospital."],
    6: ["Help me to use the bank app on my phone.", "Set up video calls with my grandchildren.",
        "My computer does not start, can someone look?"],
    7: ["I would like company for a walk, I live alone.", "Somebody to talk to and drink coffee with."],
    8: ["Change a light bulb in the ceiling, I can't climb.", "Fix a dripping tap.",
        "Put a shelf on the wall."],
    9: ["Help to fill in a Kela form in Finnish.", "Translate a letter from the city."],
    10: ["Pick up my child from kindergarten on Friday.", "Watch my kids for two hours."],
    11: ["Water came into the basement, need help to move things.",
         "Power cut, need help with warm food and blankets."],
}
# Volunteer offers, each with the index of its category in CATEGORIES.
OFFER_TEXTS = [(2, "I have a car and can drive people on weekends."),
               (0, "I can go shopping on weekday evenings."),
               (1, "Strong, can help carrying and moving."),
               (6, "IT student, can help with phones and computers."),
               (5, "I like dogs, can walk them."),
               (3, "Can help with snow work, I have a shovel."),
               (9, "I speak Finnish, Russian and English and can help with forms."),
               (7, "Retired, have time for coffee and walks.")]
AVAILABILITY = ["weekends", "weekday evenings", "any time", "mornings"]
CHAT = ["Hi! I can come today at 17.", "Great, thank you so much!", "I am at the door now.",
        "Do you need anything else from the shop?", "Everything is fine, thank you!",
        "I will be 10 minutes late, sorry.", "The code of the door is in the request."]

UsersByRegion = dict[str, list[int]]
Fill = Callable[[sqlite3.Connection], None]


# ------------------------------------------------------------------ small random helpers

def ts(moment: datetime) -> str:
    """Timestamp in the format stored in the databases."""
    return moment.strftime("%Y-%m-%dT%H:%M:%S")


def rand_time(earliest: datetime = START, latest: datetime = END) -> datetime:
    """Random moment between two datetimes, whole seconds."""
    return earliest + timedelta(seconds=random.randint(0, int((latest - earliest).total_seconds())))


def pick_region() -> str:
    """Random region, weighted by population."""
    return random.choices(list(WEIGHTS), weights=list(WEIGHTS.values()))[0]


def pick_place(region_id: str) -> tuple[str, str]:
    """Random (municipality, district) inside a region."""
    municipality = random.choice(list(config.MUNICIPALITIES[region_id]))
    return municipality, random.choice(config.MUNICIPALITIES[region_id][municipality])


def phone() -> str:
    """Random Finnish mobile number."""
    return f"+358 4{random.randint(0, 9)} {random.randint(100, 999)} {random.randint(1000, 9999)}"


# ------------------------------------------------------------------ central data

def _reference_rows() -> tuple[list[Statement], dict[str, list[int]]]:
    """Regions, help categories and two organisations per region.

    Returns:
        (INSERT statements, {region_id: organisation ids}).
    """
    statements: list[Statement] = []
    for region_id, region in config.REGIONS.items():
        statements.append(("INSERT INTO regions VALUES (?,?,?,?,?, 'primary')",
                           (region_id, region.name, region.main_city, f"node_{region_id}",
                            f"node_{region.backup_region}")))
    for category_id, name in enumerate(CATEGORIES, 1):
        statements.append(("INSERT INTO help_categories VALUES (?,?)", (category_id, name)))
    orgs_by_region: dict[str, list[int]] = {}
    org_ids = itertools.count(1)
    for region_id, region in config.REGIONS.items():
        for org_name in (f"Red Cross {region.main_city}", f"City of {region.main_city} senior services"):
            org_id = next(org_ids)
            statements.append(("INSERT INTO organizations VALUES (?,?,?,?)",
                               (org_id, org_name, region_id, phone())))
            orgs_by_region.setdefault(region_id, []).append(org_id)
    return statements, orgs_by_region


def _volunteer_rows(user_id: int, region_id: str) -> list[Statement]:
    """ID check and work regions of a new volunteer."""
    verified = 1 if random.random() < 0.92 else 0  # a few still wait for the ID check
    statements: list[Statement] = [
        ("INSERT INTO identity_checks VALUES (?,?,?,?)",
         (user_id, random.choice(["passport", "ID card", "strong e-ID"]), verified,
          ts(rand_time(START - timedelta(days=150), START)) if verified else None)),
        ("INSERT INTO volunteer_regions VALUES (?,?)", (user_id, region_id)),
    ]
    if random.random() < 0.15:  # lives near a border and works in two regions
        statements.append(("INSERT INTO volunteer_regions VALUES (?,?)",
                           (user_id, random.choice(NEIGHBOURS[region_id]))))
    return statements


def _user_rows(n_users: int) -> tuple[list[Statement], dict[str, list[tuple[int, str]]]]:
    """Admin, two operators per region and n_users people and volunteers.

    Returns:
        (INSERT statements, {role: [(user_id, home region)]}).
    """
    statements: list[Statement] = []
    users_by_role: dict[str, list[tuple[int, str]]] = {
        "requester": [], "volunteer": [], "operator": [], "admin": []}
    user_ids = itertools.count(1)

    def add_user(role: str, region_id: str) -> int:
        user_id = next(user_ids)
        first, last = random.choice(FIRST), random.choice(LAST)
        created = rand_time(START - timedelta(days=200), START)
        statements.append(("INSERT INTO users VALUES (?,?,?,?,?,?,0,?)",
                           (user_id, f"{first} {last}", f"{first}.{last}{user_id}@example.fi".lower(),
                            phone(), role, region_id, ts(created))))
        users_by_role[role].append((user_id, region_id))
        return user_id

    add_user("admin", "HEL")
    for region_id in config.REGIONS:
        for _ in range(2):
            add_user("operator", region_id)
    for _ in range(n_users):
        region_id = pick_region()
        role = "volunteer" if random.random() < 0.35 else "requester"
        user_id = add_user(role, region_id)
        if role == "volunteer":
            statements += _volunteer_rows(user_id, region_id)
        elif random.random() < 0.4:
            # After the Part 1 feedback, people asking for help can verify themselves too.
            statements.append(("INSERT INTO identity_checks VALUES (?,?,1,?)",
                               (user_id, "strong e-ID", ts(rand_time(START, END)))))
    return statements, users_by_role


def _bulk_load(path: str, final_role: str, fill: Fill) -> None:
    """Fill one database in a single transaction without logging the rows.

    The role is "loading" meanwhile, so the change-log triggers stay quiet:
    initial data must not be replicated row by row.

    Args:
        path: database file.
        final_role: role to set when the data is in.
        fill: function that receives the connection and inserts the rows.
    """
    with db.connection(path) as conn:
        conn.execute("UPDATE node_info SET role='loading'")
        with db.transaction(conn):
            fill(conn)
        conn.execute("UPDATE node_info SET role=?", (final_role,))


def _execute_all(statements: list[Statement]) -> Fill:
    """Fill function for _bulk_load that runs the given statements."""
    def fill(conn: sqlite3.Connection) -> None:
        for sql, params in statements:
            conn.execute(sql, params)
    return fill


def _verified_volunteers_by_region() -> UsersByRegion:
    """Verified volunteers per work region, border volunteers in both regions."""
    by_region: UsersByRegion = {}
    with db.central() as conn:
        for row in conn.execute("SELECT v.user_id, v.region_id FROM volunteer_regions v "
                                "JOIN identity_checks i ON i.user_id=v.user_id WHERE i.verified=1"):
            by_region.setdefault(row["region_id"], []).append(row["user_id"])
    return by_region


def _reference_snapshot() -> dict[str, list[tuple]]:
    """Rows of every reference table, for the read-only copy in each region."""
    with db.central() as conn:
        return {table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")]
                for table in db.REFERENCE_TABLES}


# ------------------------------------------------------------------ regional data

def _request_status(created: datetime) -> str:
    """Realistic status: recent requests are mostly open, old ones mostly done."""
    if (END - created).days < 3:
        return random.choices(["open", "taken"], [0.7, 0.3])[0]
    return random.choices(["done", "taken", "cancelled", "open"], [0.75, 0.08, 0.1, 0.07])[0]


def _assignment_rows(region_id: str, request_id: str, owner: int, volunteer: int,
                     created: datetime, status: str) -> list[Statement]:
    """One volunteer's assignment with chat messages and maybe a thank you."""
    accepted = created + timedelta(minutes=random.randint(5, 600))
    statements: list[Statement] = [
        ("INSERT INTO assignments VALUES (?,?,?,?)",
         (request_id, volunteer, ts(accepted), "done" if status == "done" else "active"))]
    for k in range(random.randint(1, 4)):
        sender = random.choice([owner, volunteer])
        statements.append(("INSERT INTO messages VALUES (?,?,?,?,?)",
                           (f"{region_id}-M{request_id[4:]}{volunteer}{k}", request_id, sender,
                            random.choice(CHAT), ts(accepted + timedelta(minutes=10 * (k + 1))))))
    if status == "done" and random.random() < 0.6:
        statements.append(("INSERT INTO thanks VALUES (?,?,?)",
                           (request_id, volunteer, ts(accepted + timedelta(hours=random.randint(2, 48))))))
    return statements


def _request_rows(region_id: str, request_id: str, requesters: list[int], volunteers: list[int],
                  org_id: int) -> list[Statement]:
    """One help request with its assignments, chat, thanks and rare complaint."""
    owner = random.choice(requesters)
    category = random.randrange(len(CATEGORIES))
    municipality, district = pick_place(region_id)
    created = rand_time()
    needed = 2 if category == MOVING and random.random() < 0.7 else 1
    status = _request_status(created)
    by_operator = 1 if random.random() < 0.12 else 0
    street, house = random.choice(STREETS), random.randint(1, 60)
    stairway, flat = random.choice("ABC"), random.randint(1, 30)
    address = f"{street} {house} {stairway} {flat}"
    statements: list[Statement] = [
        ("INSERT INTO requests VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
         (request_id, owner, category + 1, region_id, municipality, district, address,
          random.choice(REQUEST_TEXTS[category]), needed, status, by_operator, ts(created)))]
    if status not in ("taken", "done"):
        return statements
    helpers = random.sample(volunteers, needed)
    for helper in helpers:
        statements += _assignment_rows(region_id, request_id, owner, helper, created, status)
    if status == "done" and random.random() < 0.01:
        statements.append(("INSERT INTO complaints VALUES (?,?,?,?,?,?)",
                           (f"{region_id}-C{request_id[4:]}", request_id, helpers[0], org_id,
                            "Volunteer did not come at the agreed time.", ts(created + timedelta(days=1)))))
    return statements


def _offer_row(number: int, volunteers: UsersByRegion) -> tuple[str, Statement]:
    """One volunteer offer in a random region.

    Returns:
        (region_id, INSERT statement).
    """
    region_id = pick_region()
    volunteer = random.choice(volunteers[region_id])
    municipality, _ = pick_place(region_id)
    category, text = random.choice(OFFER_TEXTS)
    return region_id, ("INSERT INTO offers VALUES (?,?,?,?,?,?,?,?)",
                       (f"{region_id}-O{number:05d}", volunteer, category + 1,
                        region_id, municipality, text, random.choice(AVAILABILITY),
                        ts(rand_time())))


def _regional_rows(n_requests: int, n_offers: int, requesters: UsersByRegion, volunteers: UsersByRegion,
                   orgs_by_region: dict[str, list[int]]) -> tuple[dict[str, list[Statement]], dict[str, int]]:
    """Requests (with everything attached) and offers for all regions.

    Returns:
        ({region_id: INSERT statements}, {region_id: number of requests}).
    """
    statements: dict[str, list[Statement]] = {region_id: [] for region_id in config.REGIONS}
    request_counts = {region_id: 0 for region_id in config.REGIONS}
    for _ in range(n_requests):
        region_id = pick_region()
        request_counts[region_id] += 1
        request_id = f"{region_id}-{request_counts[region_id]:05d}"
        statements[region_id] += _request_rows(region_id, request_id, requesters[region_id],
                                               volunteers[region_id], orgs_by_region[region_id][0])
    for number in range(n_offers):
        region_id, statement = _offer_row(number, volunteers)
        statements[region_id].append(statement)
    return statements, request_counts


def _load_region(region_id: str, reference: dict[str, list[tuple]], statements: list[Statement]) -> None:
    """Fill a region's primary, then copy it to the backup on the neighbour node."""
    def fill(conn: sqlite3.Connection) -> None:
        for table, rows in reference.items():
            for row in rows:
                conn.execute(f"INSERT INTO {table} VALUES ({','.join('?' * len(row))})", row)
        _execute_all(statements)(conn)

    primary, backup = config.region_primary_path(region_id), config.region_backup_path(region_id)
    _bulk_load(primary, "primary", fill)
    db.copy_database(primary, backup)
    db.set_role(backup, "backup")


def _short_path(path: str) -> str:
    """Path relative to the project folder, for printing."""
    return path.replace(config.BASE_DIR, ".")


# ------------------------------------------------------------------ entry point

def generate(n_users: int = 2000, n_requests: int = 4500, n_offers: int = 900) -> None:
    """Delete all databases and create them again with mock data.

    Args:
        n_users: people and volunteers (admin and operators come on top).
        n_requests: help requests over all regions.
        n_offers: volunteer offers over all regions.
    """
    random.seed(SEED)
    db.create_all()

    reference_statements, orgs_by_region = _reference_rows()
    user_statements, users_by_role = _user_rows(n_users)
    central_statements = reference_statements + user_statements
    # Mock data goes into both central copies directly instead of through
    # db.central_write: one bulk load per copy is much faster.
    _bulk_load(config.CENTRAL_PRIMARY, "primary", _execute_all(central_statements))
    _bulk_load(config.CENTRAL_BACKUP, "backup", _execute_all(central_statements))

    requesters: UsersByRegion = {}
    for user_id, region_id in users_by_role["requester"]:
        requesters.setdefault(region_id, []).append(user_id)
    regional, request_counts = _regional_rows(n_requests, n_offers, requesters,
                                              _verified_volunteers_by_region(), orgs_by_region)

    reference = _reference_snapshot()
    for region_id in config.REGIONS:
        _load_region(region_id, reference, regional[region_id])
        print(f"{region_id}: {request_counts[region_id]} requests in "
              f"{_short_path(config.region_primary_path(region_id))} "
              f"(+ backup {_short_path(config.region_backup_path(region_id))})")
    n_orgs = sum(len(ids) for ids in orgs_by_region.values())
    n_all_users = sum(len(users) for users in users_by_role.values())
    print(f"central: {n_all_users} users, {len(CATEGORIES)} categories, {n_orgs} organisations")


if __name__ == "__main__":
    generate()
    print("Done. Start the app with: python app.py")
