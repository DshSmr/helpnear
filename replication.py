"""HelpNear prototype: lazy replication, failover and recovery.

1. Region primary to region backup (lazy primary copy):
   changes logged by triggers in the primary are applied to the backup copy
   after REPLICATION_LAG_SECONDS.
2. Central reference data to every region (lazy centralized):
   categories and organisations change only in the central database; the
   change is pushed to the read-only copy in every regional database.
"""
import json
import logging
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

import config
import db

log = logging.getLogger(__name__)

# The worker, failover and recovery all switch or copy region databases.
# Running them one at a time stops the worker from copying a change to the
# backup and marking it "applied" while a crash is marking it "lost".
_replication_lock = threading.RLock()


class FailoverError(Exception):
    """Crash or recovery was requested for a region in the wrong state."""


def _require_known_region(region_id: str) -> None:
    """Raise FailoverError for a region code that is not configured."""
    if region_id not in config.REGIONS:
        raise FailoverError(f"Unknown region {region_id!r}.")


def _utc_now() -> datetime:
    """Current UTC time without tzinfo, comparable with SQLite timestamps."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _timestamp(moment: datetime) -> str:
    """Format a time like the change-log triggers do (milliseconds, no zone)."""
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]


def _due_entries(conn: sqlite3.Connection, ignore_lag: bool) -> list[sqlite3.Row]:
    """Pending change-log entries that are old enough to replicate.

    Args:
        conn: database whose replication_log is read.
        ignore_lag: take every pending entry, skipping the simulated delay.
    Returns:
        Entries in the order they were written.
    """
    lag = 0 if ignore_lag else config.REPLICATION_LAG_SECONDS
    cutoff = _timestamp(_utc_now() - timedelta(seconds=lag))
    return conn.execute(
        "SELECT * FROM replication_log WHERE status='pending' AND created_at <= ? ORDER BY log_id",
        (cutoff,)).fetchall()


def _mark_applied(conn: sqlite3.Connection, entries: list[sqlite3.Row]) -> None:
    """Mark change-log entries as copied.

    Args:
        conn: database that owns the log.
        entries: entries that were applied to the target.
    """
    applied_at = _timestamp(_utc_now())
    with db.transaction(conn):
        conn.executemany(
            "UPDATE replication_log SET status='applied', applied_at=? WHERE log_id=? AND status='pending'",
            [(applied_at, entry["log_id"]) for entry in entries])


def _apply(conn: sqlite3.Connection, tables: db.TableSchemas, entry: sqlite3.Row) -> None:
    """Apply one change-log entry to a database.

    Upserts make the apply idempotent, so an entry that is applied twice
    (for example after an error halfway) does no harm.

    Args:
        conn: target database, inside a transaction.
        tables: schemas, used to find the primary key for deletes.
        entry: replication_log row (tbl, op, row_json).
    """
    row = json.loads(entry["row_json"])
    table = entry["tbl"]
    if entry["op"] == "upsert":
        columns = list(row)
        conn.execute(
            f"INSERT OR REPLACE INTO {table} ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' * len(columns))})",
            [row[c] for c in columns])
    else:
        key = tables[table][1]
        conn.execute(f"DELETE FROM {table} WHERE " + " AND ".join(f"{c}=?" for c in key),
                     [row[c] for c in key])


def replicate_region(region_id: str, ignore_lag: bool = False) -> int:
    """Copy pending changes of one region from its primary to its backup.

    Args:
        region_id: region code.
        ignore_lag: replicate at once instead of waiting REPLICATION_LAG_SECONDS.
    Returns:
        Number of applied changes (0 while the primary is down).
    """
    with _replication_lock:
        if db.active_copy(region_id) != "primary":
            return 0
        with db.region(region_id, "primary") as primary, db.region(region_id, "backup") as backup:
            entries = _due_entries(primary, ignore_lag)
            if not entries:
                return 0
            with db.transaction(backup):
                for entry in entries:
                    _apply(backup, db.REGION_DB_TABLES, entry)
            _mark_applied(primary, entries)
            return len(entries)


def _region_copies_in_use(region_id: str) -> list[str]:
    """Copies of a region that must receive reference data.

    Args:
        region_id: region code.
    Returns:
        Both copies normally; only the backup while the primary is down.
    """
    if db.active_copy(region_id) == "primary":
        return ["primary", "backup"]
    return ["backup"]


def replicate_reference_data(ignore_lag: bool = False) -> int:
    """Push changed categories and organisations from central to all regions.

    Args:
        ignore_lag: replicate at once instead of waiting REPLICATION_LAG_SECONDS.
    Returns:
        Number of applied changes.
    """
    with _replication_lock, db.central() as central:
        entries = _due_entries(central, ignore_lag)
        if not entries:
            return 0
        for region_id in config.REGIONS:
            for copy in _region_copies_in_use(region_id):
                with db.region(region_id, copy) as conn, db.transaction(conn):
                    for entry in entries:
                        _apply(conn, db.CENTRAL_TABLES, entry)
        _mark_applied(central, entries)
        return len(entries)


def replicate_all(ignore_lag: bool = False) -> int:
    """One replication round: reference data first, then every region.

    Args:
        ignore_lag: replicate at once instead of waiting REPLICATION_LAG_SECONDS.
    Returns:
        Total number of applied changes.
    """
    total = replicate_reference_data(ignore_lag)
    for region_id in config.REGIONS:
        total += replicate_region(region_id, ignore_lag)
    return total


# ------------------------------------------------------------------ failover

def fail_primary(region_id: str) -> int:
    """Simulate a crash of a region's primary server.

    The backup copy on the neighbour node takes over. Changes that were not
    replicated yet are lost: this is the price of lazy replication (Part 1:
    "in the worst case the last few seconds are lost").

    Args:
        region_id: region code.
    Returns:
        Number of lost changes.
    Raises:
        FailoverError: unknown region, or the primary is already down.
    """
    _require_known_region(region_id)
    with _replication_lock:
        if db.active_copy(region_id) != "primary":
            raise FailoverError(f"The primary of {region_id} is already down.")
        with db.region(region_id, "primary") as primary:
            lost = primary.execute(
                "UPDATE replication_log SET status='lost' WHERE status='pending'").rowcount
            primary.execute("UPDATE node_info SET role='down'")
        db.set_role(config.region_backup_path(region_id), "primary")
        db.central_write([("UPDATE regions SET active_copy='backup' WHERE region_id=?", (region_id,))])
        return lost


def recover_primary(region_id: str) -> None:
    """Bring a crashed primary back: copy the current data from the backup to
    it and switch the region back to normal operation.

    Args:
        region_id: region code.
    Raises:
        FailoverError: unknown region, or the primary is not down. Copying
            the backup over a working primary would throw away its
            unreplicated changes.
    """
    _require_known_region(region_id)
    with _replication_lock:
        if db.active_copy(region_id) != "backup":
            raise FailoverError(f"The primary of {region_id} is running, there is nothing to recover.")
        backup_path = config.region_backup_path(region_id)
        primary_path = config.region_primary_path(region_id)
        db.copy_database(backup_path, primary_path)
        # Both copies hold the same data now, so the old log means nothing.
        for path, role in ((primary_path, "primary"), (backup_path, "backup")):
            with db.connection(path) as conn, db.transaction(conn):
                conn.execute("DELETE FROM replication_log")
                conn.execute("UPDATE node_info SET role=?", (role,))
        db.central_write([("UPDATE regions SET active_copy='primary' WHERE region_id=?", (region_id,))])


# ------------------------------------------------------------------ background worker

def _worker_loop() -> None:
    """Run replication rounds forever. One failed round must not stop the
    worker, so errors are logged and the next round tries again."""
    while True:
        try:
            replicate_all()
        except Exception:
            log.exception("Replication round failed")
        time.sleep(config.REPLICATION_INTERVAL_SECONDS)


def start_worker() -> threading.Thread:
    """Start the background replication worker.

    Returns:
        The started daemon thread (it stops together with the app).
    """
    worker = threading.Thread(target=_worker_loop, name="replication-worker", daemon=True)
    worker.start()
    return worker
