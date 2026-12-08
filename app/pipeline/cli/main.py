import argparse
import sys
from uuid import UUID

from app.code_analysis.churn import measure_churn
from app.code_analysis.git import GitHistoryError
from app.code_analysis.metrics import MetricsError, measure_metrics
from app.code_analysis.snapshots import plan_snapshots
from app.config import BugLabelConfigError, load_environment, load_study
from app.database.connection import migrate
from app.helpers.output import print_error, print_json
from app.ingestion.transport.github import GitHubError
from app.pipeline import sources
from app.pipeline.cli.parser import build_parser
from app.pipeline.code_analysis.git_history import ingest_history
from app.pipeline.code_analysis.snapshot_metrics import store_metrics
from app.pipeline.datasets.issue_audit import IssueAuditError, read_issue_audits
from app.pipeline.datasets.issue_coverage import IssueCoverageError, read_issue_coverage
from app.pipeline.datasets.monthly_dataset import StudyObservationError
from app.pipeline.datasets.verify_issue_coverage import verify_issue_month
from app.pipeline.runs.batch import retry_batch, submit_batch
from app.pipeline.runs.dispatcher import serve_queue
from app.pipeline.runs.runner import InjectedFailure, WorkerBusy, execute
from app.pipeline.runs.runs import (
    InvalidSelection,
    MissingIssueBaseline,
    create_run,
    status,
)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "max_pages", 0) < 0:
        parser.error("--max-pages tidak boleh negatif")
    if args.command == "run":
        if args.timeout <= 0:
            parser.error("--retry-timeout harus positif")
        if args.scope == "all" and args.ref is not None:
            parser.error("--ref hanya bisa dipakai dengan --repo")

    try:
        if args.command == "validate":
            print_json(load_study().model_dump(mode="json"))
            return 0
        if args.command == "snapshots":
            print_json(plan_snapshots(args.repo, args.path, args.ref))
            return 0
        if args.command == "churn":
            print_json(measure_churn(args.repo, args.path, args.ref))
            return 0
        if args.command == "metrics":
            print_json(_metrics(args))
            return 0
        load_environment()
        if args.command == "migrate":
            result = {"applied": migrate()}
        elif args.command == "add":
            repositories = _read_source_list() if args.stdin else args.repo
            if repositories is None:
                repositories = load_study().repositories
            result = sources.add_sources(repositories)
        elif args.command == "list":
            result = sources.list_sources()
        elif args.command == "run":
            result = submit_batch(args.repo, args.ref, args.workers, args.timeout)
        elif args.command == "retry":
            result = retry_batch(args.batch, args.repo)
        elif args.command == "worker":
            serve_queue()
            return 0
        elif args.command == "runs":
            result = sources.list_runs(args.repo)
        elif args.command == "remove":
            result = sources.remove_source(args.repo)
        elif args.command == "verify-issue-coverage":
            result = verify_issue_month(args.repo, args.month)
        elif args.command == "status":
            result = status(args.run_id)
        elif args.command == "git-history":
            result = ingest_history(args.repo, args.path, args.ref)
        elif args.command == "code-dataset":
            audits = read_issue_audits(args.issue_audit, args.repo)
            coverage = read_issue_coverage(args.issue_coverage)
            result = store_metrics(
                args.repo,
                args.path,
                args.ref,
                versioned=True,
                audits=audits,
                coverage=coverage,
            )
        else:
            run_id = _run_id(args)
            print(f"Run ID: {run_id}", file=sys.stderr, flush=True)
            result = execute(run_id, args.max_pages, args.fail_after_raw)
    except (
        BugLabelConfigError,
        GitHistoryError,
        GitHubError,
        InjectedFailure,
        InvalidSelection,
        IssueAuditError,
        IssueCoverageError,
        MetricsError,
        MissingIssueBaseline,
        StudyObservationError,
        WorkerBusy,
        sources.SourceError,
    ) as error:
        print_error(str(error))
        return 1
    except Exception as error:  # noqa: BLE001
        print_error(f"Pipeline gagal: {type(error).__name__}.")
        return 1
    print_json(result)
    return 0


def _read_source_list() -> list[str]:
    try:
        content = sys.stdin.read()
    except (OSError, UnicodeError):
        raise sources.SourceError("Gagal membaca daftar repo dari stdin") from None
    repositories = [
        name
        for item in content.replace(",", "\n").splitlines()
        if (name := item.strip())
    ]
    if not repositories:
        raise sources.SourceError("Daftar repo dari stdin kosong")
    return repositories


def _metrics(args: argparse.Namespace) -> dict:
    if args.store:
        load_environment()
        return store_metrics(args.repo, args.path, args.ref)
    return measure_metrics(args.repo, args.path, args.ref)


def _run_id(args: argparse.Namespace) -> str | UUID:
    if args.command == "resume":
        return args.run_id
    if args.command in {"reconcile-issue-events", "link-pr-issues"}:
        return create_run(
            args.repo, args.page_size, mode=args.command, issue_numbers=args.issue
        )
    if args.command == "reviews":
        return create_run(
            args.repo, args.page_size, mode=args.command, pull_numbers=args.pull
        )
    return create_run(args.repo, args.page_size, mode=args.command)
