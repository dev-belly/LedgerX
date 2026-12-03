"""Strict event-feed intake with atomic batch posting and snapshot publication."""

from __future__ import annotations

import errno
import hashlib
import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ledgerx.core import (
    GENESIS_HASH,
    Event,
    IntegrityError,
    JournalRecord,
    Ledger,
    LedgerError,
    _event_from_dict,
    _unique_object,
)

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


class JournalBusyError(LedgerError):
    """Another importer holds the journal's writer lock."""


@contextmanager
def _journal_writer(destination: Path) -> Iterator[None]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Replacement changes the journal's inode. Keep one stable lock file beside it.
    lock_path = destination.with_name(destination.name + ".ledgerx.lock")
    with lock_path.open("a+b") as lock:
        lock.seek(0)
        try:
            if sys.platform == "win32":
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in {errno.EACCES, errno.EAGAIN}:
                raise JournalBusyError(
                    "Another import is in progress. Try again after it finishes."
                ) from error
            raise
        try:
            yield
        finally:
            if sys.platform == "win32":
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def load_events(path: str | Path) -> tuple[list[Event], str]:
    """Read UTF-8 events with an optional BOM and hash the original bytes."""
    raw = Path(path).read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise LedgerError("Event feed must be UTF-8") from error
    lines = text.splitlines()
    if not lines:
        raise LedgerError("Event feed is empty")
    events = []
    for line_number, line in enumerate(lines, 1):
        try:
            row = json.loads(line, object_pairs_hook=_unique_object)
            if not isinstance(row, dict) or any(
                not isinstance(value, str) for value in row.values()
            ):
                raise LedgerError("Event feed fields must all be strings")
            events.append(_event_from_dict(row))
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            raise LedgerError(f"Invalid event feed row {line_number}: {error}") from error
    return events, hashlib.sha256(raw).hexdigest()


def _matches_committed_retry(ledger: Ledger, events: list[Event], expected_head: str) -> bool:
    records = ledger.records
    prefix_length = (
        0
        if expected_head == GENESIS_HASH
        else next((record.sequence for record in records if record.hash == expected_head), None)
    )
    if prefix_length is None:
        return False
    by_id = {record.event.event_id: record for record in records}
    suffix: dict[str, JournalRecord] = {}
    for event in events:
        record = by_id.get(event.event_id)
        if record is None or record.event != event:
            return False
        if record.sequence > prefix_length:
            suffix[event.event_id] = record
    return tuple(suffix.values()) == records[prefix_length:]


def ingest_journal(
    journal_path: str | Path,
    event_path: str | Path,
    *,
    expected_head: str | None = None,
    allow_committed_retry: bool = False,
) -> dict[str, Any]:
    """Verify, stage and publish a full batch; failed intake never publishes a prefix.

    The writer lock covers the head check and the full read-to-replace sequence.
    A fully repeated batch reuses the stored records without rewriting them.
    The workbench can acknowledge a retry when the verified suffix after its
    original checkpoint consists of exactly that batch's new events.
    """
    destination = Path(journal_path).resolve()
    with _journal_writer(destination):
        if destination.exists():
            ledger = Ledger.load(
                destination, expected_head=None if allow_committed_retry else expected_head
            )
        else:
            if expected_head is not None and expected_head != GENESIS_HASH:
                raise IntegrityError("A new journal requires the genesis head checkpoint")
            ledger = Ledger()
        prior_head = ledger.head_hash
        prior_count = len(ledger.records)
        events, digest = load_events(event_path)
        if expected_head is not None and prior_head != expected_head:
            if not allow_committed_retry or not _matches_committed_retry(
                ledger, events, expected_head
            ):
                raise IntegrityError("Journal head differs from expected checkpoint")
        ledger.append_batch(events)
        appended = len(ledger.records) - prior_count
        report = {
            "input_rows": len(events),
            "appended_events": appended,
            "reused_events": len(events) - appended,
            "input_sha256": digest,
            "previous_head": prior_head,
            "ledger": ledger.summary(),
        }
        if appended:
            ledger.save(destination)
        return report
