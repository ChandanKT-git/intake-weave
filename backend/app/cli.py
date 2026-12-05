import argparse
import json
import sys
from pathlib import Path

from app.database.service import migrate, save_result
from app.database.session import session_factory
from app.ingestion.parser import IngestionError
from app.pipeline import packet_paths, process_packet


def main():
    parser = argparse.ArgumentParser(
        prog="intake-weave", description="Local synthetic referral evidence processing"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-db", help="Apply local database migrations")
    process = commands.add_parser(
        "process", help="Extract source-backed fields from a synthetic packet"
    )
    process.add_argument("folder", type=Path)
    process.add_argument(
        "--synthetic-only",
        action="store_true",
        help="Confirm all input documents contain synthetic data only",
    )
    process.add_argument(
        "--persist", action="store_true", help="Persist originals and append-only results locally"
    )
    args = parser.parse_args()
    try:
        if args.command == "init-db":
            migrate()
            print("Local database is up to date.")
            return
        paths = packet_paths(args.folder)
        result = process_packet(paths, synthetic_acknowledged=args.synthetic_only)
        if args.persist:
            migrate()
            with session_factory()() as session, session.begin():
                created = save_result(session, result, paths)
            print(
                "Persisted a new result." if created else "The identical result is already stored.",
                file=sys.stderr,
            )
        print(result.model_dump_json(indent=2))
    except IngestionError as exc:
        print(json.dumps({"error": str(exc), "code": exc.code}), file=sys.stderr)
        raise SystemExit(2) from exc


if __name__ == "__main__":
    main()
