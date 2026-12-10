import csv
import io

from flask import make_response

COMPACT_COLUMNS = (
    "repo",
    "month",
    "dataset_version_id",
    "commit_sha",
    "snapshot_status",
    "commits",
    "active_git_authors",
    "top_3_git_author_share",
    "churn_status",
    "additions",
    "deletions",
    "churn",
    "observed_issues_opened",
    "observed_issues_closed",
    "observed_median_issue_close_seconds",
    "observed_pulls_opened",
    "observed_pulls_merged",
    "observed_median_first_review_seconds",
    "observed_median_merge_seconds",
    "metrics_status",
    "file_count",
    "loc",
    "function_count",
    "complexity_mean",
    "complexity_median",
    "complexity_p90",
    "complexity_max",
    "loc_delta",
    "observed_bug_labeled_issues_opened",
    "churn_group",
    "outcome_month",
    "outcome_issue_ids_verified",
    "next_month_bug_labeled_issues",
)


def download(rows: list[dict], *, full: bool):
    columns = tuple(rows[0]) if full else COMPACT_COLUMNS
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(columns)
    for row in rows:
        writer.writerow(_csv_cell(row[column]) for column in columns)
    response = make_response(out.getvalue())
    response.mimetype = "text/csv"
    filename = "k4-bulanan-lengkap.csv" if full else "k4-bulanan.csv"
    response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def _csv_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(
        ("=", "+", "-", "@", "\t", "\r", "\n")
    ):
        return "'" + value
    return value
