import argparse
import csv
import json
import tomllib
from collections import Counter, defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from statistics import median

from latex_results import latex_results

PROVENANCE = (
    "dataset_version_id",
    "study_id",
    "transform_version",
    "built_at",
    "tip_sha",
    "source_scope_version",
    "analysis_config_sha256",
)


def read_rows(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def by_year(rows):
    years = defaultdict(list)
    for row in rows:
        years[row["month"][:4]].append(row)
    return {
        year: {
            "churn": sum(int(row["churn"] or 0) for row in subset),
            "churn_months": sum(bool(row["churn"]) for row in subset),
            "bug_labels": sum(
                int(row["verified_bug_labeled_issues_opened"] or 0) for row in subset
            ),
            "verified_months": sum(
                bool(row["verified_bug_labeled_issues_opened"]) for row in subset
            ),
        }
        for year, subset in sorted(years.items())
    }


def churn_peak(rows):
    available = {row["month"]: int(row["churn"]) for row in rows if row["churn"]}
    if not available:
        return None
    peak = max(available.values())
    return {
        "value": peak,
        "months": [month for month, value in available.items() if value == peak],
    }


def study_calendar(study):
    start, end = study["start"], study["end_exclusive"]
    return [
        month.isoformat()
        for year in range(start.year, end.year + 1)
        for number in range(1, 13)
        if start <= (month := date(year, number, 1)) < end
    ]


def summarize(study, manifest, rows, groups):
    expected = {row["repo"]: row for row in manifest}
    pins = {row["repo"]: row["tip_sha"] for row in manifest}
    require(pins == study["refs"] and len(pins) == len(manifest), "Wrong study pins")
    for key in (
        "study_id",
        "transform_version",
        "source_scope_version",
        "analysis_config_sha256",
    ):
        values = {row[key] for row in manifest}
        require(len(values) == 1 and "" not in values, f"Invalid {key}")
    require(all(row["label_rule_sha256"] for row in manifest), "Missing label rule")
    by_repo = defaultdict(list)
    for row in rows:
        repo = row["repo"]
        require(repo in expected, f"Unexpected repository: {repo}")
        require(
            all(row[key] == expected[repo][key] for key in PROVENANCE),
            f"{repo}: provenance mismatch",
        )
        by_repo[repo].append(row)
    require(set(by_repo) == set(expected), "Missing repositories in month export")
    group_rows = {row["repo"]: row for row in groups}
    require(
        len(group_rows) == len(groups) and set(group_rows) <= set(expected),
        "Unexpected group rows",
    )
    calendar = study_calendar(study)
    reports = {}
    for repo, subset in sorted(by_repo.items()):
        require([row["month"] for row in subset] == calendar, f"{repo}: wrong calendar")
        verify_outcomes(subset)
        group = group_rows.get(repo)
        verify_groups(group, subset, expected[repo]["dataset_version_id"])
        reports[repo] = {
            "version": expected[repo]["dataset_version_id"],
            "years": by_year(subset),
            "churn_peak": churn_peak(subset),
            "metrics_statuses": dict(Counter(row["metrics_status"] for row in subset)),
            "verified_pairs": sum(
                bool(row["next_month_bug_labeled_issues"]) for row in subset
            ),
            "groups": group,
        }
    return reports


def verify_outcomes(rows):
    for index, row in enumerate(rows):
        key = f"{row['repo']} {row['month']}"
        coverage = row["verified_issues_opened"]
        labels = row["verified_bug_labeled_issues_opened"]
        require(bool(coverage) == bool(labels), f"{key}: missing coverage or count")
        if coverage:
            require(
                0 <= int(labels) <= int(coverage) == int(row["observed_issues_opened"]),
                f"{key}: invalid coverage",
            )
            require(
                labels == row["observed_bug_labeled_issues_opened"],
                f"{key}: invalid labels",
            )
        if row["churn"]:
            require(
                int(row["churn"]) == int(row["additions"]) + int(row["deletions"]),
                f"{key}: invalid churn",
            )
        following = rows[index + 1] if index + 1 < len(rows) else None
        require(
            row["outcome_month"] == (following["month"] if following else ""),
            f"{key}: wrong outcome month",
        )
        next_labels = (
            following["verified_bug_labeled_issues_opened"] if following else ""
        )
        require(
            row["next_month_bug_labeled_issues"] == next_labels,
            f"{key}: wrong next-month count",
        )
        require(
            row["outcome_issue_ids_verified"] == ("t" if next_labels else "f"),
            f"{key}: wrong verification flag",
        )


def expected_groups(rows):
    churn = sorted(
        int(row["churn"]) for row in rows if row["churn"] and row["outcome_month"]
    )
    if len(churn) < 4:
        return [""] * len(rows)
    threshold = churn[(len(churn) - 1) // 2]
    if sum(value > threshold for value in churn) < 2:
        return [""] * len(rows)
    return [
        ("low" if int(row["churn"]) <= threshold else "high")
        if row["churn"] and row["outcome_month"]
        else ""
        for row in rows
    ]


def rounded(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def verify_groups(group, rows, version):
    assignments = expected_groups(rows)
    require(
        [row["churn_group"] for row in rows] == assignments,
        f"{version}: wrong churn assignments",
    )
    require(
        bool(group) == bool(set(assignments) - {""}),
        f"{version}: missing or unexpected group summary",
    )
    if not group:
        return
    require(group["dataset_version_id"] == version, f"{version}: wrong group version")
    means = {}
    for name in ("low", "high"):
        subset = [row for row in rows if row["churn_group"] == name]
        observed = [
            int(row["next_month_bug_labeled_issues"])
            for row in subset
            if row["next_month_bug_labeled_issues"]
        ]
        require(
            int(group[f"{name}_months"]) == len(subset),
            f"{version}: wrong {name} group size",
        )
        require(
            int(group[f"{name}_verified"]) == len(observed),
            f"{version}: wrong {name} verified count",
        )
        mean = group[f"{name}_mean"]
        middle = group[f"{name}_median"]
        if observed:
            calculated = Decimal(sum(observed)) / Decimal(len(observed))
            require(
                Decimal(mean) == rounded(calculated), f"{version}: wrong {name} mean"
            )
            require(
                Decimal(middle) == median(observed), f"{version}: wrong {name} median"
            )
            if len(observed) >= 2:
                means[name] = calculated
        else:
            require(not mean and not middle, f"{version}: unexpected {name} summary")
    difference = group["high_minus_low_mean"]
    if len(means) == 2:
        require(
            Decimal(difference) == rounded(means["high"] - means["low"]),
            f"{version}: wrong difference",
        )
    else:
        require(not difference, f"{version}: difference without verified outcomes")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("release", type=Path)
    args = parser.parse_args()
    root = args.release
    with (root / "study-refs.toml").open("rb") as stream:
        study = tomllib.load(stream)
    report = summarize(
        study,
        *(
            read_rows(root / name)
            for name in (
                "version_manifest.csv",
                "frozen_months.csv",
                "churn_groups.csv",
            )
        ),
    )
    tex = latex_results(report)
    with (root / "summary.json").open("x", encoding="utf-8") as out:
        json.dump(report, out, indent=2)
        out.write("\n")
    with (root / "results.tex").open("x", encoding="utf-8") as out:
        out.write(tex)


if __name__ == "__main__":
    main()
