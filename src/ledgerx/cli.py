"""Small reproducible demo and journal verification CLI."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from ledgerx.core import CashEvent, FillEvent, Ledger, LedgerError, _parse_timestamp
from ledgerx.ingestion import ingest_journal
from ledgerx.valuation import load_quotes, mark_to_market


def demo() -> Ledger:
    ledger = Ledger()
    utc = UTC
    ledger.append(
        CashEvent("fund-001", datetime(2024, 1, 2, tzinfo=utc), "deposit", Decimal("10000"))
    )
    ledger.append(
        FillEvent(
            "fill-001",
            datetime(2024, 1, 3, tzinfo=utc),
            "ACME",
            "buy",
            Decimal("10"),
            Decimal("100"),
            Decimal("1"),
        )
    )
    ledger.append(
        FillEvent(
            "fill-002",
            datetime(2024, 1, 4, tzinfo=utc),
            "ACME",
            "sell",
            Decimal("4"),
            Decimal("110"),
            Decimal("1"),
        )
    )
    return ledger


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ledgerx", description="Replayable trade-fill ledger")
    commands = parser.add_subparsers(dest="command", required=True)
    make_demo = commands.add_parser("demo", help="Run a three-event synthetic example")
    make_demo.add_argument("--out", type=Path, help="Write an auditable JSONL journal")
    verify = commands.add_parser("verify", help="Verify and replay a JSONL journal")
    verify.add_argument("journal", type=Path)
    verify.add_argument(
        "--expected-head", help="Check against a previously saved SHA-256 head checkpoint"
    )
    ingest = commands.add_parser(
        "ingest", help="Atomically import a retriable raw-event JSONL batch"
    )
    ingest.add_argument("journal", type=Path)
    ingest.add_argument("--events", type=Path, required=True)
    ingest.add_argument(
        "--expected-head", help="Check a separately retained pre-import journal head"
    )
    mark = commands.add_parser("mark", help="Value a verified journal using separate USD quotes")
    mark.add_argument("journal", type=Path)
    mark.add_argument("--quotes", type=Path, required=True)
    mark.add_argument("--as-of", required=True)
    mark.add_argument("--max-age-seconds", type=int, default=86_400)
    mark.add_argument(
        "--expected-head", help="Check a separately saved checkpoint for the complete journal"
    )
    mark.add_argument(
        "--replay-prefix",
        action="store_true",
        help="Replay the verified journal through the inclusive valuation cutoff",
    )
    web = commands.add_parser("web", help="Open the local browser workbench")
    web.add_argument("journal", type=Path)
    web.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    if args.command == "web":
        from ledgerx.workbench import serve

        try:
            if not 0 <= args.port <= 65535:
                raise ValueError("Port must be between 0 and 65535")
            serve(args.journal, args.port)
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
        return 0

    try:
        if args.command == "ingest":
            print(
                json.dumps(
                    ingest_journal(
                        args.journal,
                        args.events,
                        expected_head=args.expected_head,
                    ),
                    indent=2,
                )
            )
            return 0
        if args.command == "mark":
            cutoff = _parse_timestamp(args.as_of, "as_of")
            ledger = Ledger.load(args.journal, expected_head=args.expected_head)
            quotes, digest = load_quotes(args.quotes)
            report = mark_to_market(
                ledger,
                quotes,
                cutoff,
                max_age_seconds=args.max_age_seconds,
                replay_prefix=args.replay_prefix,
            )
            print(json.dumps({**report, "quotes_sha256": digest}, indent=2))
            return 0
        ledger = (
            demo()
            if args.command == "demo"
            else Ledger.load(args.journal, expected_head=args.expected_head)
        )
        if args.command == "demo" and args.out is not None:
            ledger.save(args.out)
        print(json.dumps(ledger.summary(), indent=2))
    except (LedgerError, OSError) as exc:
        print(f"ledgerx: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
