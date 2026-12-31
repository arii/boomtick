import argparse
import asyncio
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import httpx

from .audit import credit_rows, inspect_trace, report
from .catalog import catalog_models, configured_providers, sync
from .store import CREDIT_FRESH_SECONDS, Store


def record_credit_offers(store, configured, source):
    """Record config balances as verified offers, stamped now (#1631).

    Every entry must carry balance_usd and expires_on; a partial record
    fails instead of silently leaving some providers unverified.
    """
    if not isinstance(configured, dict):
        raise ValueError("credit configuration must be an object keyed by provider")
    verified_at = datetime.now(UTC).isoformat()
    for provider, entry in configured.items():
        if (
            not isinstance(entry, dict)
            or entry.get("balance_usd") is None
            or entry.get("expires_on") is None
        ):
            raise ValueError(
                f"{provider}: recording a credit offer requires balance_usd and expires_on"
            )
        expires_on = entry["expires_on"]
        expires_at = (
            f"{expires_on}T23:59:59+00:00" if len(expires_on) == 10 else expires_on
        )
        store.set_credit_offer(
            provider,
            entry["balance_usd"],
            expires_at,
            verified_at,
            models=entry.get("models"),
            source=source,
        )


def print_verified_offers(store):
    print(
        "PROVIDER\tVERIFIED BALANCE\tREMAINING\tUNIT\tEXPIRES AT (UTC)\tVERIFIED AT (UTC)\tMODELS\tSOURCE\tSTATUS"
    )
    current = datetime.now(UTC)
    for offer in store.credit_offers():
        expires_at = offer["expires_at"]
        if expires_at is not None and datetime.fromisoformat(expires_at) <= current:
            status = "Expired"
        elif (
            current - datetime.fromisoformat(offer["verified_at"])
        ).total_seconds() > CREDIT_FRESH_SECONDS:
            status = "Stale"
        elif expires_at is None:
            status = "Unknown"
        else:
            status = "Fresh"
        models = ",".join(offer["models"]) if offer["models"] else "all"
        remaining = (
            store.credit_remaining(offer["provider"])
            if offer["unit"] == "USD" and expires_at is not None
            else offer["remaining"]
        )
        remaining_label = "Unknown" if remaining is None else f"{remaining:.12g}"
        print(
            f"{offer['provider']}\t{offer['balance']:.12g}\t{remaining_label}\t"
            f"{offer['unit']}\t{expires_at or 'Unknown'}\t{offer['verified_at']}\t"
            f"{models}\t{offer['source']}\t{status}"
        )


def since_date(value):
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC).isoformat()
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            "--since expects an ISO date or timestamp"
        ) from error


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="TokensWithTaste local proxy and audit"
    )
    parser.add_argument(
        "--db",
        help="SQLite path (default: TWT_DB or ~/.local/share/twt/catalog.sqlite3)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve")
    serve.add_argument("--port", type=int, default=8000)
    commands.add_parser("sync")
    models = commands.add_parser("models")
    models.add_argument("--free", action="store_true")
    models.add_argument("--tools", action="store_true")
    audit = commands.add_parser("audit")
    audit.add_argument("--flagged", action="store_true")
    inspect = commands.add_parser("inspect")
    inspect.add_argument("trace_id")
    summary = commands.add_parser("report")
    summary.add_argument("--since", type=since_date)
    credits = commands.add_parser("credits")
    credits.add_argument(
        "--config", type=Path, help="JSON provider credit configuration"
    )
    credits.add_argument("--since", type=since_date)
    credits.add_argument(
        "--record",
        action="store_true",
        help="record the --config balances as verified credit offers for routing",
    )
    credits.add_argument(
        "--source",
        default="operator-config",
        help="where the recorded balances were verified (default: operator-config)",
    )
    args = parser.parse_args(argv)
    store = Store(args.db)
    try:
        if args.command == "serve":
            import uvicorn

            from .gateway import create_app

            uvicorn.run(create_app(store=store), host="127.0.0.1", port=args.port)
        elif args.command == "sync":
            try:
                print("\n".join(asyncio.run(sync(store))))
            except (
                httpx.HTTPError,
                OSError,
                sqlite3.Error,
                ValueError,
                KeyError,
                TypeError,
            ) as error:
                parser.exit(
                    1,
                    f"Catalog sync failed ({type(error).__name__}: {error}); existing catalog retained.\n",
                )
        elif args.command == "models":
            rows = [
                m
                for m in catalog_models(store, configured_providers())
                if m["chat"]
                and (not args.free or m["free"])
                and (not args.tools or m["tools"])
            ]
            print(
                "PROVIDER\tMODEL\tFREE\tTOOLS\tJSON\tCONTEXT\tRPM\tINPUT_USD/TOKEN\tOUTPUT_USD/TOKEN"
            )
            for m in rows:
                print(
                    "\t".join(
                        str(m[key])
                        for key in (
                            "provider",
                            "id",
                            "free",
                            "tools",
                            "json",
                            "context_length",
                            "rpm",
                            "input_price",
                            "output_price",
                        )
                    )
                )
            print(f"{len(rows)} models")
        elif args.command == "audit":
            for trace in store.traces():
                if not args.flagged or trace["flags"]:
                    print(
                        json.dumps(
                            {
                                key: trace[key]
                                for key in (
                                    "trace_id",
                                    "timestamp",
                                    "provider",
                                    "model",
                                    "cost_usd",
                                    "flags",
                                )
                            }
                        )
                    )
        elif args.command == "inspect":
            trace = store.trace(args.trace_id)
            if trace is None:
                parser.exit(1, "Trace not found\n")
            print(inspect_trace(trace))
        elif args.command == "report":
            print(json.dumps(report(store.traces(args.since)), indent=2))
        elif args.command == "credits":
            try:
                configured = (
                    json.loads(args.config.read_text(encoding="utf-8"))
                    if args.config
                    else {}
                )
                if args.record:
                    record_credit_offers(store, configured, args.source)
                    print_verified_offers(store)
                    return
                groups = report(store.traces(args.since))["groups"]
                rows = credit_rows(configured, groups, datetime.now(UTC).date())
            except (OSError, ValueError, TypeError, OverflowError) as error:
                parser.exit(1, f"Credit report failed: {error}\n")
            print(
                "PROVIDER\tCONFIGURED BALANCE USD\tEXPIRES ON (UTC)\tKNOWN RECEIPT SPEND USD\tUNKNOWN COST CALLS\tSTATUS"
            )
            for provider, balance, expiry, spend, unknown, status in rows:
                amount = "Unknown" if balance is None else str(balance)
                date_label = "Unknown" if expiry is None else expiry.isoformat()
                print(
                    f"{provider}\t{amount}\t{date_label}\t{spend:.12g}\t{unknown}\t{status}"
                )
    finally:
        store.close()


if __name__ == "__main__":
    main()
