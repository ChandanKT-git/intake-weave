#!/usr/bin/env python3
"""Enqueue/show evaluations, or drain normal durable jobs in one local process."""

import argparse
import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.api.evaluations import evaluation_view
from app.database.models import EvaluationRun, Job, now
from app.database.service import migrate
from app.database.session import session_factory
from app.evaluation.runner import (
    DATASETS,
    advance_evaluations,
    enqueue_evaluation,
)
from app.jobs.worker import run_once
from sqlalchemy import select


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    enqueue_parser = commands.add_parser(
        "enqueue", help="Queue only; never perform inference"
    )
    enqueue_parser.add_argument("--dataset", choices=DATASETS, required=True)
    enqueue_parser.add_argument(
        "--split", choices=("train", "dev", "test"), required=True
    )
    enqueue_parser.add_argument(
        "--configurations", nargs="+", choices=("baseline", "improved"), required=True
    )
    commands.add_parser("show", help="Print persisted JSON").add_argument(
        "evaluation_id"
    )
    commands.add_parser(
        "run",
        help="Advance an existing evaluation and run normal jobs serially; stop other workers first",
    ).add_argument("evaluation_id")
    args = parser.parse_args(argv)
    migrate()
    factory = session_factory()
    try:
        if args.command == "enqueue":
            with factory() as session:
                evaluation = enqueue_evaluation(
                    session,
                    dataset=args.dataset,
                    split=args.split,
                    configurations=args.configurations,
                )
                print(evaluation_view(session, evaluation).model_dump_json(indent=2))
            return 0
        with factory() as session:
            if not session.get(EvaluationRun, args.evaluation_id):
                raise ValueError("Evaluation not found.")
            if args.command == "run" and session.scalar(
                select(Job.id)
                .where(Job.status == "running", Job.lease_until >= now())
                .limit(1)
            ):
                raise ValueError(
                    "Another worker owns a live job. Stop other workers before CLI run."
                )
        if args.command == "run":
            idle = threading.Event()
            while True:
                advance_evaluations(factory)
                with factory() as session:
                    evaluation = session.get(EvaluationRun, args.evaluation_id)
                    if evaluation.status in {"completed", "failed"}:
                        break
                if not run_once(factory):
                    idle.wait(0.5)
        with factory() as session:
            evaluation = session.get(EvaluationRun, args.evaluation_id)
            print(evaluation_view(session, evaluation).model_dump_json(indent=2))
            return int(evaluation.status == "failed")
    except (ValueError, OSError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted; persisted jobs/evaluation can be resumed.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
