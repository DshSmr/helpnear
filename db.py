"""HelpNear prototype: database layer.

Databases (all SQLite files, each in its own "node" folder):
  * central primary + central backup: eager (synchronous) replication
  * one primary database per region: horizontal fragmentation by region
  * one backup copy per region, kept on the neighbour region's node:
    lazy (asynchronous) primary-copy replication

Lazy replication uses a change log: SQLite triggers write every change of a
replicated table into `replication_log`, but only on the copy whose role is
'primary'. The replication worker (replication.py) later applies the log to
the backup copy.
"""
import os
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from typing import Any

import config

# ------------------------------------------------------------------ schemas
# table name: (column definitions, primary key columns)

TableSchemas = dict[str, tuple[str, list[str]]]

CENTRAL_TABLES: TableSchemas = {
    "regions": (
        "region_id TEXT PRIMARY KEY, name TEXT NOT NULL, main_city TEXT, "
        "node TEXT, backup_node TEXT, active_copy TEXT NOT NULL DEFAULT 'primary'",
        ["region_id"]),
    "users": (
        "user_id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT UNIQUE, "
        "phone TEXT, role TEXT NOT NULL, home_region_id TEXT NOT NULL, "
        "blocked INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL",
        ["user_id"]),
    # Vertical fragment of users: identity data has stricter access rules.
    "identity_checks": (
        "user_id INTEGER PRIMARY KEY, method TEXT, verified INTEGER NOT NULL DEFAULT 0, "
        "verified_at TEXT",
        ["user_id"]),
    "volunteer_regions": (
        "user_id INTEGER NOT NULL, region_id TEXT NOT NULL, PRIMARY KEY (user_id, region_id)",
        ["user_id", "region_id"]),
    "organizations": (
        "org_id INTEGER PRIMARY KEY, name TEXT NOT NULL, region_id TEXT NOT NULL, phone TEXT",
        ["org_id"]),
    "help_categories": (
        "category_id INTEGER PRIMARY KEY, name TEXT NOT NULL",
        ["category_id"]),
}

# Reference data that every region keeps a read-only copy of.
REFERENCE_TABLES = ["help_categories", "organizations", "regions"]

# Reference tables whose changes the central primary logs and pushes to regions.
PUSHED_REFERENCE_TABLES = ["help_categories", "organizations"]

REGION_TABLES: TableSchemas = {
    "requests": (
        "request_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, category_id INTEGER NOT NULL, "
        "region_id TEXT NOT NULL, municipality TEXT, district TEXT, address TEXT, "
        "description TEXT, volunteers_needed INTEGER NOT NULL DEFAULT 1, "
        "status TEXT NOT NULL DEFAULT 'open', created_by_operator INTEGER NOT NULL DEFAULT 0, "
        "created_at TEXT NOT NULL",
        ["request_id"]),
    "offers": (
        "offer_id TEXT PRIMARY KEY, volunteer_id INTEGER NOT NULL, category_id INTEGER NOT NULL, "
        "region_id TEXT NOT NULL, municipality TEXT, description TEXT, available_when TEXT, "
        "created_at TEXT NOT NULL",
        ["offer_id"]),
    "assignments": (
        "request_id TEXT NOT NULL, volunteer_id INTEGER NOT NULL, accepted_at TEXT NOT NULL, "
        "status TEXT NOT NULL DEFAULT 'active', PRIMARY KEY (request_id, volunteer_id)",
        ["request_id", "volunteer_id"]),
    "messages": (
        "message_id TEXT PRIMARY KEY, request_id TEXT NOT NULL, sender_id INTEGER NOT NULL, "
        "text TEXT NOT NULL, sent_at TEXT NOT NULL",
        ["message_id"]),
    "thanks": (
        "request_id TEXT NOT NULL, volunteer_id INTEGER NOT NULL, created_at TEXT NOT NULL, "
        "PRIMARY KEY (request_id, volunteer_id)",
        ["request_id", "volunteer_id"]),
    "complaints": (
        "complaint_id TEXT PRIMARY KEY, request_id TEXT, about_user_id INTEGER, org_id INTEGER, "
        "text TEXT NOT NULL, created_at TEXT NOT NULL",
        ["complaint_id"]),
}

# Everything a regional database holds: its own tables plus the reference copy.
REGION_DB_TABLES: TableSchemas = {
    **REGION_TABLES, **{name: CENTRAL_TABLES[name] for name in REFERENCE_TABLES}}

REGION_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_req_status ON requests(status, category_id)",
    "CREATE INDEX IF NOT EXISTS idx_req_user ON requests(user_id)",
    "CREATE INDEX IF NOT EXISTS idx_asg_vol ON assignments(volunteer_id)",
    "CREATE INDEX IF NOT EXISTS idx_msg_req ON messages(request_id)",
]
CENTRAL_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_users_role ON users(role, home_region_id)",
]

LOG_TABLE = (
    "CREATE TABLE IF NOT EXISTS replication_log ("
    " log_id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " tbl TEXT NOT NULL,"
    " op TEXT NOT NULL,"                        # upsert / delete
    " row_json TEXT NOT NULL,"
    " created_at TEXT NOT NULL,"
    " status TEXT NOT NULL DEFAULT 'pending',"  # pending / applied / lost
    " applied_at TEXT)"
)

Statement = tuple[str, Sequence[Any]]


def columns_of(definition: str) -> list[str]:
    """Column names of a table.

    Args:
        definition: column definition string from one of the schema dicts.
    Returns:
        Column names in definition order, without table constraints.
    """
    columns = []
    for part in definition.split(","):
        word = part.strip().split(" ")[0]
        # Skip table constraints such as "PRIMARY KEY (a, b)".
        if word and word.upper() != "PRIMARY" and not word.endswith(")"):
            columns.append(word)
    return columns


def _trigger_sql(table: str, columns: list[str]) -> list[str]:
    """CREATE TRIGGER statements that log every change of a table.

    The triggers check node_info.role, so the same schema works on both
    copies: only the copy that is currently primary writes to the log.

    Args:
        table: table to watch.
        columns: its column names, stored as JSON in the log.
    Returns:
        Three statements: insert, update and delete trigger.
    """
    def row_as_json(prefix: str) -> str:
        return "json_object(" + ", ".join(f"'{c}', {prefix}.{c}" for c in columns) + ")"

    only_on_primary = "WHEN (SELECT role FROM node_info) = 'primary'"
    now = "strftime('%Y-%m-%dT%H:%M:%f', 'now')"
    triggers = (("ins", "INSERT", "upsert", "NEW"),
                ("upd", "UPDATE", "upsert", "NEW"),
                ("del", "DELETE", "delete", "OLD"))
    return [
        f"CREATE TRIGGER IF NOT EXISTS trg_{table}_{suffix} AFTER {event} ON {table} {only_on_primary} "
        f"BEGIN INSERT INTO replication_log(tbl, op, row_json, created_at) "
        f"VALUES ('{table}', '{op}', {row_as_json(row)}, {now}); END"
        for suffix, event, op, row in triggers
    ]


# ------------------------------------------------------------------ connections

def connect(path: str) -> sqlite3.Connection:
    """Open one SQLite database in autocommit mode (transactions are explicit).

    Prefer `connection()`, which also closes it. An unclosed connection keeps
    the file open, and on Windows an open file cannot be deleted or replaced.

    Args:
        path: database file.
    Returns:
        Connection with rows as sqlite3.Row.
    """
    # timeout: how long to wait for another writer's lock before giving up.
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    # WAL lets readers work while the replication worker writes.
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


@contextmanager
def connection(path: str) -> Iterator[sqlite3.Connection]:
    """Open a database for the duration of a `with` block.

    Args:
        path: database file.
    Yields:
        Open connection, closed when the block ends.
    """
    conn = connect(path)
    try:
        yield conn
    finally:
        conn.close()


def _rollback(conn: sqlite3.Connection) -> None:
    """Roll back if a transaction is still open.

    SQLite rolls back by itself after some errors, and an unconditional
    ROLLBACK would then raise and hide the original error.
    """
    if conn.in_transaction:
        conn.execute("ROLLBACK")


@contextmanager
def transaction(conn: sqlite3.Connection, immediate: bool = False) -> Iterator[sqlite3.Connection]:
    """Run the `with` block in one transaction: COMMIT on success, ROLLBACK on error.

    Args:
        conn: open connection.
        immediate: take the write lock at BEGIN. Needed for check-then-write
            logic, such as "accept request", so that two writers cannot both
            pass the check.
    Yields:
        The same connection.
    """
    conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield conn
    except BaseException:
        _rollback(conn)
        raise
    conn.execute("COMMIT")


def central() -> AbstractContextManager[sqlite3.Connection]:
    """Connection for reading central data from the primary copy.

    Usage: `with db.central() as conn: ...`

    Returns:
        Context manager that yields an open connection.
    """
    return connection(config.CENTRAL_PRIMARY)


def active_copy(region_id: str) -> str:
    """Which copy of a region serves traffic right now.

    Args:
        region_id: region code.
    Returns:
        "primary" normally, "backup" after a failover.
    """
    with central() as conn:
        row = conn.execute("SELECT active_copy FROM regions WHERE region_id=?", (region_id,)).fetchone()
    return row["active_copy"] if row else "primary"


def region_path(region_id: str, copy: str | None = None) -> str:
    """File of a region's copy.

    Args:
        region_id: region code.
        copy: "primary" or "backup"; None means the copy in use right now.
    Returns:
        Path of the SQLite file.
    """
    copy = copy or active_copy(region_id)
    if copy == "primary":
        return config.region_primary_path(region_id)
    return config.region_backup_path(region_id)


@contextmanager
def region(region_id: str, copy: str | None = None) -> Iterator[sqlite3.Connection]:
    """Connection to a regional database. The application server routes every
    regional query through here, so failover is invisible to callers.

    Args:
        region_id: region code.
        copy: force "primary" or "backup"; None means the copy in use.
    Yields:
        Open connection, closed when the block ends.
    Raises:
        ValueError: unknown region.
    """
    if region_id not in config.REGIONS:
        raise ValueError(f"Unknown region {region_id!r}")
    with connection(region_path(region_id, copy)) as conn:
        yield conn


def region_of(object_id: str) -> str:
    """Region code of a regional object. Ids start with it, e.g. PIR-00042.

    Args:
        object_id: request, offer, message or complaint id.
    Returns:
        The prefix before the first dash. Not validated: check it against
        config.REGIONS before use.
    """
    return object_id.split("-", 1)[0]


# ------------------------------------------------------------------ eager writes to central

def central_write(statements: Sequence[Statement]) -> int | None:
    """Eager replication of the central database.

    The statements run in one transaction on both central copies, and the
    change is committed only when both copies executed every statement.
    SQLite has no PREPARE step, so this is a simplified two-phase commit:
    holding both write locks until the end means the final COMMITs can only
    fail on disk errors.

    Args:
        statements: list of (sql, params).
    Returns:
        lastrowid of the first statement on the primary (useful for INSERT).
    """
    # Always lock primary first, then backup. A fixed order means two
    # concurrent central writes cannot deadlock waiting for each other.
    with connection(config.CENTRAL_PRIMARY) as primary, connection(config.CENTRAL_BACKUP) as backup:
        primary.execute("BEGIN IMMEDIATE")
        backup.execute("BEGIN IMMEDIATE")
        try:
            first_id = None
            for sql, params in statements:
                cursor = primary.execute(sql, params)
                backup.execute(sql, params)
                if first_id is None:
                    first_id = cursor.lastrowid
        except BaseException:
            _rollback(primary)
            _rollback(backup)
            raise
        primary.execute("COMMIT")
        backup.execute("COMMIT")
        return first_id


# ------------------------------------------------------------------ creating databases

def _remove_database_files(path: str) -> None:
    """Delete a database file together with its WAL and shared-memory files.

    Args:
        path: database file.
    Raises:
        SystemExit: a file is still open in another process (Windows does
            not allow deleting open files).
    """
    for file in (path, path + "-wal", path + "-shm"):
        try:
            os.remove(file)
        except FileNotFoundError:
            pass
        except PermissionError:
            raise SystemExit(f"Cannot delete {file}: it is in use. Stop app.py and try again.")


def _create(path: str, tables: TableSchemas, indexes: list[str], role: str,
            logged_tables: list[str]) -> None:
    """Create one empty database from scratch.

    Args:
        path: database file; an existing one is deleted first.
        tables: schemas of the tables to create.
        indexes: CREATE INDEX statements.
        role: initial node_info.role ("primary" or "backup").
        logged_tables: tables that get change-log triggers.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _remove_database_files(path)
    with connection(path) as conn:
        conn.execute("CREATE TABLE node_info (role TEXT NOT NULL)")
        conn.execute("INSERT INTO node_info VALUES (?)", (role,))
        conn.execute(LOG_TABLE)
        for name, (definition, _) in tables.items():
            conn.execute(f"CREATE TABLE {name} ({definition})")
        for sql in indexes:
            conn.execute(sql)
        for name in logged_tables:
            for sql in _trigger_sql(name, columns_of(tables[name][0])):
                conn.execute(sql)


def create_all() -> None:
    """Create every database file from scratch, with empty tables."""
    # Central logs changes of reference data; the worker pushes them lazily
    # to every region.
    for path, role in ((config.CENTRAL_PRIMARY, "primary"), (config.CENTRAL_BACKUP, "backup")):
        _create(path, CENTRAL_TABLES, CENTRAL_INDEXES, role, PUSHED_REFERENCE_TABLES)
    # Reference tables get no triggers in regions: they are written only by
    # the replication worker and must not be replicated a second time.
    for region_id in config.REGIONS:
        for path, role in ((config.region_primary_path(region_id), "primary"),
                           (config.region_backup_path(region_id), "backup")):
            _create(path, REGION_DB_TABLES, REGION_INDEXES, role, list(REGION_TABLES))


def copy_database(src_path: str, dst_path: str) -> None:
    """Full copy of one database (initial sync, recovery after failover).

    Uses SQLite's online backup API, which is safe while other connections
    are reading or writing the source.

    Args:
        src_path: database to copy from.
        dst_path: database to overwrite.
    """
    with connection(src_path) as src, connection(dst_path) as dst:
        src.backup(dst)


def set_role(path: str, role: str) -> None:
    """Change the replication role stored inside a database copy.

    Args:
        path: database file.
        role: "primary", "backup", "down" or "loading".
    """
    with connection(path) as conn:
        conn.execute("UPDATE node_info SET role=?", (role,))


def all_database_files() -> list[tuple[str, str, str]]:
    """Every database of the system, for the Databases page.

    Returns:
        List of (label, path, kind) where kind is "central" or "region".
    """
    files = [("central (primary)", config.CENTRAL_PRIMARY, "central"),
             ("central (backup)", config.CENTRAL_BACKUP, "central")]
    for region_id in config.REGIONS:
        files.append((f"{region_id} primary", config.region_primary_path(region_id), "region"))
        files.append((f"{region_id} backup", config.region_backup_path(region_id), "region"))
    return files
