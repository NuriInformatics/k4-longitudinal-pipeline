import argparse
import sys
from datetime import date
from pathlib import Path
from uuid import UUID

from app.code_analysis.churn import measure_churn
from app.code_analysis.git import GitHistoryError
from app.code_analysis.metrics import MetricsError, measure_metrics
from app.code_analysis.snapshots import plan_snapshots
from app.config import BugLabelConfigError, load_environment, load_study
from app.database.connection import migrate
from app.helpers import constants
from app.helpers.output import print_error, print_json
from app.ingestion.transport.github import GitHubError
from app.pipeline.code_analysis.git_history import ingest_history
from app.pipeline.code_analysis.snapshot_metrics import store_metrics
from app.pipeline.datasets.issue_audit import IssueAuditError, read_issue_audits
from app.pipeline.datasets.issue_coverage import IssueCoverageError, read_issue_coverage
from app.pipeline.datasets.monthly_dataset import StudyObservationError
from app.pipeline.datasets.verify_issue_coverage import verify_issue_month
from app.pipeline.runs.runner import InjectedFailure, WorkerBusy, execute
from app.pipeline.runs.runs import (
    InvalidSelection,
    MissingIssueBaseline,
    create_run,
    status,
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Pipeline dataset longitudinal GitHub")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("validate")
    commands.add_parser("migrate")
    verify = commands.add_parser(
        "verify-issue-coverage", help="Cocokkan ID issue dari REST dan Search per bulan"
    )
    verify.add_argument("--repo", required=True)
    verify.add_argument(
        "--month", required=True, type=date.fromisoformat, metavar="YYYY-MM-01"
    )
    initial = commands.add_parser("initial", help="Ingestion pilot satu repositori")
    incremental = commands.add_parser("incremental", help="Sinkronisasi issue terbaru")
    issue_events = commands.add_parser("issue-events", help="Ambil riwayat event issue")
    reconcile = commands.add_parser(
        "reconcile-issue-events", help="Ambil riwayat untuk issue yang dipilih"
    )
    links = commands.add_parser(
        "link-pr-issues", help="Cari bukti relasi PR pada timeline issue"
    )
    for command in (reconcile, links):
        command.add_argument("--issue", type=int, action="append", required=True)
    pulls = commands.add_parser("pull-requests", help="Ambil pull request repositori")
    reviews = commands.add_parser("reviews", help="Ambil review untuk PR yang dipilih")
    reviews.add_argument("--pull", type=int, action="append", required=True)
    releases = commands.add_parser(
        "releases", help="Ambil release dan cocokkan tag ke commit"
    )
    scans = (
        initial,
        incremental,
        issue_events,
        reconcile,
        pulls,
        reviews,
        links,
        releases,
    )
    page_sizes = constants.ISSUE_PAGE_SIZES
    for command in scans:
        command.add_argument("--repo", required=True)
        command.add_argument(
            "--page-size",
            type=int,
            default=constants.DEFAULT_ISSUE_PAGE_SIZE,
            choices=page_sizes,
            metavar=f"{page_sizes[0]}-{page_sizes[-1]}",
        )
    history = commands.add_parser(
        "git-history", help="Impor metadata commit dari clone lokal"
    )
    snapshots = commands.add_parser("snapshots", help="Pilih SHA snapshot akhir bulan")
    churn = commands.add_parser(
        "churn", help="Hitung churn TypeScript bulanan dari Git lokal"
    )
    metrics = commands.add_parser(
        "metrics", help="Ukur LOC dan kompleksitas fungsi pada snapshot bulanan"
    )
    metrics.add_argument(
        "--store", action="store_true", help="Simpan hasil ke PostgreSQL"
    )
    code_dataset = commands.add_parser(
        "code-dataset", help="Buat versi dataset bulanan pilot di PostgreSQL"
    )
    code_dataset.add_argument(
        "--issue-audit",
        type=Path,
        action="append",
        default=[],
        help="Audit lokal Elysia; ulangi opsi untuk bulan berbeda",
    )
    code_dataset.add_argument(
        "--issue-coverage",
        type=Path,
        action="append",
        default=[],
        help="Bukti daftar ID issue per bulan; ulangi opsi untuk bulan berbeda",
    )
    for command in (history, snapshots, churn, metrics, code_dataset):
        command.add_argument("--repo", required=True)
        command.add_argument("--path", required=True, type=Path)
        command.add_argument("--ref", required=True)
    resume = commands.add_parser("resume")
    status_command = commands.add_parser("status")
    for command in (resume, status_command):
        command.add_argument("--run-id", required=True, type=UUID)
    for command in (*scans, resume):
        command.add_argument(
            "--max-pages",
            type=int,
            default=constants.DEFAULT_PILOT_MAX_PAGES,
            help="Batas halaman resource; 0 berarti tanpa batas",
        )
        command.add_argument(
            "--fail-after-raw", action="store_true", help=argparse.SUPPRESS
        )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "max_pages", 0) < 0:
        parser.error("--max-pages tidak boleh negatif")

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
    ) as error:
        print_error(str(error))
        return 1
    except Exception as error:  # noqa: BLE001
        print_error(f"Pipeline gagal: {type(error).__name__}.")
        return 1
    print_json(result)
    return 0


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


if __name__ == "__main__":
    raise SystemExit(main())
