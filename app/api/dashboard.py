import re
from uuid import UUID

from flask import Blueprint, abort, jsonify, render_template, request
from psycopg import IsolationLevel

from app.api import dataset_csv, filters
from app.database import batch_reads
from app.database import dashboard as reads
from app.database.connection import connect
from app.database.datasets import dashboard_exports, dataset_reads
from app.helpers import constants

bp = Blueprint("dashboard", __name__)
_PAGE_SIZE = 50
_LOG_LIMIT = 200
_LOG_KINDS = {
    "completed": "Sukses",
    "failed": "Gagal lainnya",
    "retry_exhausted": "Jatah retry habis",
    "retry": "Retry / Menunggu",
    "progress": "Progres",
}
_STATUS = {
    "queued": "Menunggu",
    "pending": "Menunggu",
    "running": "Berjalan",
    "paused": "Dijeda",
    "completed": "Selesai",
    "failed": "Gagal",
    "unavailable": "Tidak tersedia",
    "complete": "Lengkap",
    "empty": "Kosong",
    "partial": "Parsial",
}
_RESOURCE = {
    "repository": "Metadata repo",
    "issues": "Issue",
    "issue_events": "Event issue",
    "pull_requests": "Pull request",
    "reviews": "Review PR",
}
_RUN_MODE = {
    "initial": "Issue awal",
    "incremental": "Pembaruan issue",
    "issue-events": "Event issue",
    "reconcile-issue-events": "Rekonsiliasi event issue",
    "pull-requests": "Pull request",
    "reviews": "Review PR",
    "releases": "Rilis",
}


@bp.get("/dashboard")
def repositories():
    filters.check_keys(request.args, {"repo"})
    repository = filters.repository_filter(request.args)
    with connect() as db:
        db.read_only = True
        items = reads.repository_overview(db)
        selected = _selected_repo(items, repository)
        detail = _repo_detail(db, selected) if selected else None
    return render_template(
        "dashboard/repositories.html",
        items=items,
        selected=selected,
        detail=detail,
        status=_STATUS,
        resource=_RESOURCE,
        mode=_RUN_MODE,
        capacity=constants.WORKER_SLOTS,
    )


def _selected_repo(items, repository):
    if repository is None:
        return None
    for item in items:
        if item["repository"].lower() == repository.lower():
            return item
    abort(404, description="Repositori tidak ditemukan.")


def _repo_detail(db, selected):
    repository = selected["repository"]
    version_id = selected["dataset_version_id"]
    runs = reads.recent_runs(db, repository)
    return {
        "runs": runs,
        "tasks": reads.run_task_summary(db, runs[0]["id"]) if runs else [],
        "worker": reads.worker_status(db, repository),
        "snapshots": reads.recent_snapshots(db, version_id) if version_id else [],
        "analysis": reads.recent_analysis(db, repository),
    }


@bp.get("/dashboard/runs")
def runs():
    filters.check_keys(request.args, {"page"})
    page = _page_number()
    with connect() as db:
        db.read_only = True
        rows = batch_reads.recent_batches(
            db, limit=_PAGE_SIZE + 1, offset=(page - 1) * _PAGE_SIZE
        )
    if page > 1 and not rows:
        abort(404, description="Halaman riwayat tidak tersedia.")
    return render_template(
        "dashboard/runs.html",
        batches=[_batch_view(row) for row in rows[:_PAGE_SIZE]],
        page=page,
        has_next=len(rows) > _PAGE_SIZE,
    )


@bp.get("/dashboard/runs/<uuid:batch_id>")
def run(batch_id: UUID):
    kinds = filters.log_kinds(request.args, {"page"}, _LOG_KINDS)
    page = _page_number()
    state = _batch_state(batch_id, page, after=0, kinds=kinds)
    return render_template(
        "dashboard/run.html",
        **state,
        page=page,
        log_kinds=_LOG_KINDS,
        selected_kinds=kinds,
        log_limit=_LOG_LIMIT,
    )


@bp.get("/dashboard/runs/<uuid:batch_id>/updates")
def run_updates(batch_id: UUID):
    kinds = filters.log_kinds(request.args, {"after", "page"}, _LOG_KINDS)
    page = _page_number()
    after = request.args.get("after", "0")
    if not re.fullmatch(r"0|[1-9][0-9]{0,18}", after) or int(after) > 2**63 - 1:
        abort(400, description="Kursor log tidak valid.")
    return jsonify(_batch_state(batch_id, page, after=int(after), kinds=kinds))


def _batch_state(batch_id: UUID, page: int, *, after: int, kinds: list[str]) -> dict:
    with connect() as db:
        db.read_only = True
        # The terminal flag and final log page must come from the same snapshot.
        db.isolation_level = IsolationLevel.REPEATABLE_READ
        batch = batch_reads.batch_summary(db, batch_id)
        if batch is None:
            abort(404, description="Run tidak ditemukan.")
        jobs = batch_reads.batch_jobs(
            db, batch_id, limit=_PAGE_SIZE, offset=(page - 1) * _PAGE_SIZE
        )
        if page > 1 and not jobs:
            abort(404, description="Halaman pekerjaan tidak tersedia.")
        logs = batch_reads.batch_logs(
            db, batch_id, after=after, limit=_LOG_LIMIT, kinds=kinds
        )
        cursor = batch_reads.latest_log_id(db, batch_id) if kinds else None
    return {
        "batch": _batch_view(batch),
        "jobs": [{**job, "status_label": _job_status(job)} for job in jobs],
        "has_next": batch["total"] > page * _PAGE_SIZE,
        "logs": logs,
        "after": max(cursor or "0", logs[-1]["id"] if logs else str(after), key=int),
    }


def _job_status(job: dict) -> str:
    if job["status"] == "running":
        if job.get("waiting_for") == "repository":
            return "Menunggu lock repositori"
        if job.get("waiting_for") == "slot":
            return "Menunggu slot worker"
    return _STATUS[job["status"]]


def _batch_view(row: dict) -> dict:
    if row["finished_at"] is not None:
        label = "Selesai dengan kegagalan" if row["failed"] else _STATUS["completed"]
    elif row["started_at"] is not None:
        label = _STATUS["running"]
    else:
        label = _STATUS["queued"]
    return {**row, "status_label": label, "done": row["completed"] + row["failed"]}


@bp.get("/dashboard/dataset")
def dataset():
    repository, version_id, dates = _dataset_args(paginated=True)
    page = _page_number()
    offset = (page - 1) * _PAGE_SIZE
    with connect() as db:
        db.read_only = True
        repositories = dashboard_exports.dataset_repositories(db)
        versions = dataset_reads.list_versions(db, repository, limit=50, offset=0)
        anchor = _anchor(db, version_id, repository, versions)
        included = (
            dashboard_exports.selected_versions(db, anchor, repository)
            if anchor
            else []
        )
        rows = (
            dashboard_exports.read_export(
                db, included, **dates, limit=_PAGE_SIZE + 1, offset=offset
            )
            if included
            else []
        )
    if page > 1 and not rows:
        abort(404, description="Halaman dataset tidak tersedia.")
    return render_template(
        "dashboard/dataset.html",
        repositories=repositories,
        repository=repository,
        versions=versions,
        anchor=anchor,
        included=included,
        dates=dates,
        rows=rows[:_PAGE_SIZE],
        page=page,
        offset=offset,
        has_next=len(rows) > _PAGE_SIZE,
    )


@bp.get("/dashboard/dataset.csv")
def export():
    repository, version_id, dates = _dataset_args(export=True)
    export_format = request.args.get("format", "compact")
    if export_format not in {"compact", "full"}:
        abort(400, description="Format CSV tidak valid.")
    if version_id is None:
        abort(400, description="Pilih versi dataset untuk mengunduh CSV.")
    with connect() as db:
        db.read_only = True
        anchor = _anchor(db, version_id, repository, [])
        included = dashboard_exports.selected_versions(db, anchor, repository)
        rows = dashboard_exports.read_export(db, included, **dates)
    if not rows:
        abort(404, description="Tidak ada baris untuk diunduh.")
    return dataset_csv.download(rows, full=export_format == "full")


def _page_number():
    value = request.args.get("page", "1")
    if not re.fullmatch(r"[1-9][0-9]{0,8}", value):
        abort(400, description="Nomor halaman tidak valid.")
    return int(value)


def _dataset_args(*, paginated=False, export=False):
    allowed = {"repo", "version", "from", "to"}
    if paginated:
        allowed.add("page")
    if export:
        allowed.add("format")
    filters.check_keys(request.args, allowed)
    args = request.args.copy()
    for key in list(args):
        if not args[key]:
            del args[key]
    value = args.get("version")
    try:
        version = UUID(value) if value is not None else None
    except ValueError:
        abort(400, description="Versi dataset tidak valid.")
    return filters.repository_filter(args), version, filters.month_range(args)


def _anchor(db, version_id, repository, versions):
    if version_id is None:
        return (
            dataset_reads.read_version(db, versions[0]["dataset_version_id"])
            if versions
            else None
        )
    row = dataset_reads.read_version(db, version_id)
    if row is None or (
        repository and (row["repository"] or "").lower() != repository.lower()
    ):
        abort(404, description="Versi dataset tidak tersedia untuk pilihan ini.")
    return row
