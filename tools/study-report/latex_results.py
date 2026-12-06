from decimal import Decimal


def annual_table(report):
    yield r"\begin{table}[ht]"
    yield r"\centering\small"
    yield r"\caption{Churn (baris) dan issue berlabel bug (issue) menurut tahun.}"
    yield r"\label{tab:annual}"
    yield r"\begin{tabular}{lrrrrr}\toprule"
    yield r"Repositori & Tahun & Churn & Bulan churn & Label bug & Bulan issue \\\midrule"
    for repo, result in report.items():
        for year, row in result["years"].items():
            churn = row["churn"] if row["churn_months"] else "n/a"
            labels = row["bug_labels"] if row["verified_months"] else "n/a"
            yield (
                f"{repo} & {year} & {churn} & {row['churn_months']}/12 & "
                f"{labels} & {row['verified_months']}/12 " + r"\\"
            )
    yield r"\bottomrule\end{tabular}"
    yield r"\end{table}"


def group_table(report):
    yield r"\begin{table}[ht]"
    yield r"\centering\small"
    yield r"\caption{Issue berlabel bug pada bulan berikutnya, menurut grup churn. Selisih: tinggi dikurangi rendah.}"
    yield r"\label{tab:groups}"
    yield r"\begin{tabular}{lrrrrr}\toprule"
    yield r"Repositori & $n$ rendah & Rerata rendah & $n$ tinggi & Rerata tinggi & Selisih \\\midrule"
    for repo, result in report.items():
        group = result["groups"]
        fields = (
            (
                f"{group['low_verified']}/{group['low_months']}",
                group["low_mean"] or "n/a",
                f"{group['high_verified']}/{group['high_months']}",
                group["high_mean"] or "n/a",
                group["high_minus_low_mean"] or "n/a",
            )
            if group
            else ("n/a",) * 5
        )
        yield " & ".join((repo, *fields)) + r" \\"
    yield r"\bottomrule\end{tabular}"
    yield r"\end{table}"


def comparison(report):
    differences = {
        repo: Decimal(row["groups"]["high_minus_low_mean"])
        for repo, row in report.items()
        if row["groups"] and row["groups"]["high_minus_low_mean"]
    }
    yield "Arah selisih rerata (churn tinggi dikurangi rendah):"
    yield r"\begin{itemize}"
    for predicate, label in (
        (lambda v: v > 0, "Positif"),
        (lambda v: v < 0, "Negatif"),
        (lambda v: v == 0, "Nol setelah pembulatan"),
    ):
        repos = [repo for repo, value in differences.items() if predicate(value)]
        if repos:
            names = ", ".join(r"\path{" + repo + "}" for repo in repos)
            yield rf"\item {label}: {names}."
    if not differences:
        yield r"\item Tidak ada selisih yang dapat dilaporkan."
    yield r"\end{itemize}"
    missing = sorted(set(report) - set(differences))
    if missing:
        names = ", ".join(r"\path{" + repo + "}" for repo in missing)
        yield f"Selisih tidak dilaporkan pada {names} karena jumlah bulan yang memenuhi syarat tidak mencukupi."
    yield "Perbedaan skala proyek dan aturan label membatasi perbandingan besaran lintas repo."


def latex_results(report):
    return (
        "\n".join(
            (
                r"\section{Hasil}",
                r"\subsection{Tren dalam repositori}",
                r"Tabel~\ref{tab:annual} merangkum seri bulanan. Hitungan label hanya menjumlahkan bulan dengan ID terverifikasi; bukan estimasi untuk bulan yang tidak tersedia.",
                *annual_table(report),
                "",
                *(
                    f"Puncak churn {repo}: {row['churn_peak']['value']} baris pada {', '.join(row['churn_peak']['months'])}."
                    for repo, row in report.items()
                    if row["churn_peak"]
                ),
                r"\subsection{Churn rendah dan tinggi}",
                r"Pada Tabel~\ref{tab:groups}, $n$ adalah jumlah outcome yang lolos verifikasi dibanding jumlah bulan dalam grup. \textit{n/a} berarti tidak tersedia, bukan nol.",
                *group_table(report),
                r"\subsection{Perbandingan antarrepositori}",
                *comparison(report),
            )
        )
        + "\n"
    )
