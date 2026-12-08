import argparse
from datetime import date
from pathlib import Path
from uuid import UUID

from app.helpers import constants


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Pipeline dataset longitudinal GitHub")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("validate")
    commands.add_parser("migrate")
    add = commands.add_parser(
        "add",
        help="Daftarkan repo publik (default: repositories di config/target.toml)",
        epilog="Dari launcher host: pipeline add --file PATH",
    )
    add_input = add.add_mutually_exclusive_group()
    add_input.add_argument("--repo", nargs="+", metavar="OWNER/REPO")
    add_input.add_argument(
        "--stdin",
        action="store_true",
        help="Baca daftar repo dipisah koma atau baris baru",
    )
    commands.add_parser("list", help="Lihat sumber aktif dan nonaktif")
    run = commands.add_parser("run", help="Antrekan build dataset di worker background")
    commands.add_parser("worker", help="Proses antrean batch (layanan Podman)")
    selection = run.add_mutually_exclusive_group(required=True)
    selection.add_argument("scope", nargs="?", choices=["all"])
    selection.add_argument("--repo", metavar="OWNER/REPO")
    run.add_argument("--ref", help="SHA atau ref Git untuk satu repo")
    run.add_argument(
        "--workers",
        type=int,
        choices=range(1, constants.WORKER_SLOTS + 1),
        default=constants.WORKER_SLOTS,
    )
    run.add_argument(
        "--retry-timeout",
        "--timeout",
        dest="timeout",
        type=int,
        default=constants.DEFAULT_RUN_TIMEOUT,
        metavar="SECONDS",
        help=f"Jatah retry sejak error sementara pertama (default: {constants.DEFAULT_RUN_TIMEOUT} detik)",
    )
    retry = commands.add_parser(
        "retry", help="Antrekan ulang job yang gagal dalam batch"
    )
    retry.add_argument("--batch", type=UUID, required=True, metavar="ID")
    retry.add_argument("--repo", metavar="OWNER/REPO", help="Ulangi hanya repo ini")
    runs = commands.add_parser("runs", help="Lihat riwayat run satu repo")
    runs.add_argument("--repo", required=True, metavar="OWNER/REPO")
    remove = commands.add_parser(
        "remove", help="Nonaktifkan sumber tanpa menghapus data"
    )
    remove.add_argument("--repo", required=True, metavar="OWNER/REPO")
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
            default=page_sizes[-1]
            if command in (initial, incremental)
            else constants.DEFAULT_ISSUE_PAGE_SIZE,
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
            default=0,
            help="Batas halaman resource (default: 0, tanpa batas)",
        )
        command.add_argument(
            "--fail-after-raw", action="store_true", help=argparse.SUPPRESS
        )

    return parser
