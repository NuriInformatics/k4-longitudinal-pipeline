import csv
import io
import re
from uuid import UUID

from flask import Blueprint, abort, make_response, render_template, request

from app.api import filters
from app.database import dashboard as reads
from app.database.connection import connect
from app.database.datasets import dashboard_exports, dataset_reads
from app.helpers import constants

bp = Blueprint("dashboard", __name__)
_PAGE_SIZE = 50
_STATUS = {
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
_RESOURCE = {"repository": "Metadata repo", "issues": "Issue"}


@bp.get("/dashboard")
def repositories():
    filters.check_keys(request.args, {"repo"})
    repository = filters.repository_filter(request.args)
    with connect() as db:
        db.read_only = True
        items = reads.repository_overview(db)
        selected = _selected_repo(items, repository)
        detail = _repo_detail(db, selected["repository"]) if selected else None
    return render_template(
        "dashboard/repositories.html",
        items=items,
        selected=selected,
        detail=detail,
        status=_STATUS,
        resource=_RESOURCE,
        capacity=constants.WORKER_SLOTS,
    )


def _selected_repo(items, repository):
    if repository is None:
        return None
    for item in items:
        if item["repository"].lower() == repository.lower():
            return item
    abort(404, description="Repositori tidak ditemukan.")


def _repo_detail(db, repository):
    runs = reads.recent_runs(db, repository)
    return {
        "runs": runs,
        "tasks": reads.run_tasks(db, runs[0]["id"]) if runs else [],
        "worker": reads.worker_status(db, repository),
        "snapshots": reads.recent_snapshots(db, repository),
        "analysis": reads.recent_analysis(db, repository),
    }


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
    repository, version_id, dates = _dataset_args()
    if version_id is None:
        abort(400, description="Pilih versi dataset untuk mengunduh CSV.")
    with connect() as db:
        db.read_only = True
        anchor = _anchor(db, version_id, repository, [])
        included = dashboard_exports.selected_versions(db, anchor, repository)
        rows = dashboard_exports.read_export(db, included, **dates)
    if not rows:
        abort(404, description="Tidak ada baris untuk diunduh.")
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(rows[0].keys())
    for row in rows:
        writer.writerow(_csv_cell(value) for value in row.values())
    response = make_response(out.getvalue())
    response.mimetype = "text/csv"
    response.headers["Content-Disposition"] = 'attachment; filename="k4-bulanan.csv"'
    return response


def _csv_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(
        ("=", "+", "-", "@", "\t", "\r", "\n")
    ):
        return "'" + value
    return value


def _page_number():
    value = request.args.get("page", "1")
    if not re.fullmatch(r"[1-9][0-9]{0,8}", value):
        abort(400, description="Nomor halaman tidak valid.")
    return int(value)


def _dataset_args(*, paginated=False):
    allowed = {"repo", "version", "from", "to"}
    filters.check_keys(request.args, allowed | {"page"} if paginated else allowed)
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
