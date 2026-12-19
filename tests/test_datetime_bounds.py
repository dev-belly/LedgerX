import json
from datetime import datetime
from decimal import Decimal

import pytest

from ledgerx import CashEvent, FillEvent, LedgerError, PriceQuote, load_quotes
from ledgerx.cli import main
from ledgerx.ingestion import ingest_journal, load_events

INVALID_TIMES = ["0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-12:00"]
OVERFLOWING_OFFSETS = ["+00:60", "-0060", "+00:00:60", "-000060"]


@pytest.mark.parametrize("text", INVALID_TIMES)
@pytest.mark.parametrize("kind", ["cash", "fill", "quote"])
def test_unrepresentable_utc_times_are_ledger_errors(text, kind) -> None:
    value = datetime.fromisoformat(text)
    with pytest.raises(LedgerError, match="UTC datetime range"):
        if kind == "cash":
            CashEvent("fund", value, "deposit", Decimal("10"))
        elif kind == "fill":
            FillEvent("fill", value, "ACME", "buy", Decimal("1"), Decimal("1"), Decimal("0"))
        else:
            PriceQuote("ACME", value, value, Decimal("1"))


@pytest.mark.parametrize(
    "text, expected",
    [
        ("0001-01-01T14:00:00+14:00", "0001-01-01T00:00:00+00:00"),
        ("9999-12-31T11:59:59-12:00", "9999-12-31T23:59:59+00:00"),
    ],
)
def test_representable_utc_boundaries_remain_valid(text, expected) -> None:
    value = datetime.fromisoformat(text)
    event = CashEvent("fund", value, "deposit", Decimal("10"))
    quote = PriceQuote("ACME", value, value, Decimal("1"))
    assert event.occurred_at.isoformat() == expected
    assert quote.observed_at.isoformat() == expected


@pytest.mark.parametrize(
    ("text", "message"),
    [(text, "UTC datetime range") for text in INVALID_TIMES]
    + [(f"2024-01-04T17:00:00{offset}", "timezone offset") for offset in OVERFLOWING_OFFSETS]
    + [
        ("2024-01-04T17:00:00.123456999Z", "microsecond"),
        ("20240104T170000,00000001+0000", "microsecond"),
        ("2024-01-04T17:00:00+01:00:00.0000001", "microsecond"),
        ("2024-01-04T17:00:00-00:00:00.000001", "timezone offset"),
        ("2024-01-04T17.5Z", "explicit seconds"),
        ("2024-01-04T17:30.5+00:00", "explicit seconds"),
        ("20240104T1730,5Z", "explicit seconds"),
        ("2024-01-04T17:30:00+01:30.5", "explicit seconds"),
        ("20240104T173000.5-0130,5", "explicit seconds"),
    ],
)
def test_cli_mark_reports_invalid_cutoff_without_output_or_journal_changes(
    tmp_path, capsys, text, message
) -> None:
    journal = tmp_path / "journal.jsonl"
    assert main(["demo", "--out", str(journal)]) == 0
    capsys.readouterr()
    before = journal.read_bytes()
    assert (
        main(
            [
                "mark",
                str(journal),
                "--quotes",
                "examples/demo_quotes.csv",
                "--as-of",
                text,
            ]
        )
        == 2
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert message in captured.err
    assert journal.read_bytes() == before


@pytest.mark.parametrize("offset", OVERFLOWING_OFFSETS)
def test_raw_event_feed_rejects_overflowing_offset_fields(tmp_path, offset) -> None:
    feed = tmp_path / "events.jsonl"
    event = {
        "kind": "cash",
        "event_id": "fund",
        "occurred_at": f"2024-01-04T17:00:00{offset}",
        "direction": "deposit",
        "amount": "10",
    }
    feed.write_text(json.dumps(event) + "\n", encoding="utf-8")

    with pytest.raises(LedgerError, match="Invalid event feed row 1.*timezone offset"):
        load_events(feed)


@pytest.mark.parametrize("offset", OVERFLOWING_OFFSETS)
def test_quote_csv_rejects_overflowing_offset_fields(tmp_path, offset) -> None:
    quotes = tmp_path / "quotes.csv"
    quotes.write_text(
        "symbol,observed_at,available_at,price\n"
        f"ACME,2024-01-04T17:00:00{offset},2024-01-04T19:00:00Z,100\n",
        encoding="utf-8",
    )

    with pytest.raises(LedgerError, match="Invalid quote CSV row 2.*timezone offset"):
        load_quotes(quotes)


def test_later_quote_cannot_be_truncated_into_the_cutoff(tmp_path) -> None:
    quotes = tmp_path / "quotes.csv"
    csv = (
        "symbol,observed_at,available_at,price\n"
        "ACME,2024-01-04T17:00:00Z,2024-01-04T17:00:00.123456999Z,130\n"
    )
    quotes.write_text(csv, encoding="utf-8")
    with pytest.raises(LedgerError, match="Invalid quote CSV row 2.*microsecond"):
        load_quotes(quotes)

    quotes.write_text(csv.replace("123456999", "123456000"), encoding="utf-8")
    records, _ = load_quotes(quotes)
    assert records[0].available_at.isoformat() == "2024-01-04T17:00:00.123456+00:00"


def test_submicrosecond_change_is_not_an_idempotent_retry(tmp_path) -> None:
    journal = tmp_path / "journal.jsonl"
    feed = tmp_path / "events.jsonl"
    event = {
        "kind": "cash",
        "event_id": "fund",
        "occurred_at": "2024-01-04T17:00:00.123456Z",
        "direction": "deposit",
        "amount": "10",
    }
    feed.write_text(json.dumps(event) + "\n", encoding="utf-8")
    ingest_journal(journal, feed)
    before = journal.read_bytes()
    event["occurred_at"] = "2024-01-04T17:00:00.123456001Z"
    feed.write_text(json.dumps(event) + "\n", encoding="utf-8")
    with pytest.raises(LedgerError, match="Invalid event feed row 1.*microsecond"):
        ingest_journal(journal, feed)
    assert journal.read_bytes() == before


def test_quote_csv_accepts_valid_basic_and_extended_offset_fields(tmp_path) -> None:
    quotes = tmp_path / "quotes.csv"
    quotes.write_text(
        "symbol,observed_at,available_at,price\n"
        "ACME,2024-01-04T17:59:59+005959,2024-01-04T17:59:59+00:59:59,100\n",
        encoding="utf-8",
    )

    records, _ = load_quotes(quotes)
    assert records[0].observed_at.isoformat() == "2024-01-04T17:00:00+00:00"
    assert records[0].available_at == records[0].observed_at
