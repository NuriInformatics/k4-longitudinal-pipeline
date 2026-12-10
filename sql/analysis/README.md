# Query Analisis

Jalankan dari akar proyek. Siapkan `DB_CONTAINER`, `PGUSER`, `PGDATABASE`, dan `RELEASE` (direktori baru untuk hasil). Ambil `STUDY_ID`, `TRANSFORM_VERSION`, dan `AS_OF` dari manifest rilis. `AS_OF` adalah waktu build, bukan akhir periode studi.

```bash
set -euo pipefail
mkdir -m 700 "$RELEASE"
for query in version_manifest frozen_months churn_outcomes churn_groups; do
  podman exec -i "$DB_CONTAINER" psql -X -U "$PGUSER" -d "$PGDATABASE" \
    -v ON_ERROR_STOP=1 -v study_id="$STUDY_ID" \
    -v transform_version="$TRANSFORM_VERSION" -v as_of="$AS_OF" \
    --csv -f - < "sql/analysis/$query.sql" > "$RELEASE/$query.csv"
done
```

- `version_manifest.csv`: versi dataset per repo. Cocokkan UUID dengan manifest rilis sebelum membandingkan hasil.
- `frozen_months.csv`: fitur bulanan dan asal data.
- `churn_outcomes.csv`: tren churn dan issue berlabel bug.
- `churn_groups.csv`: perbandingan outcome bulan berikutnya antara churn rendah dan tinggi dalam repo yang sama.

Query tidak mengubah database. Sel kosong bukan nol, dan perbedaan antarkelompok bukan bukti sebab-akibat.
