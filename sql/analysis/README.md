# Query studi longitudinal

Jalankan lewat PostgreSQL `psql`. Semua query membaca hasil beku, tidak mengambil data dan tidak mengubah database. Isi `STUDY_ID`, `TRANSFORM_VERSION`, dan `AS_OF` dari manifest rilis lokal. `AS_OF` adalah stempel build versi terbaru dalam rilis, bukan tanggal studi. Pakai snapshot database rilis yang sama dan cocokkan UUID hasil `version_manifest.sql` sebelum membandingkan hasil.

```bash
set -euo pipefail
# RELEASE harus direktori baru; DB_CONTAINER harus berisi snapshot rilis.
mkdir -m 700 "$RELEASE"
for query in version_manifest frozen_months churn_outcomes churn_groups; do
  podman exec -i "$DB_CONTAINER" psql -X -U "$PGUSER" -d "$PGDATABASE" \
    -v ON_ERROR_STOP=1 -v study_id="$STUDY_ID" \
    -v transform_version="$TRANSFORM_VERSION" -v as_of="$AS_OF" \
    --csv -f - < "sql/analysis/$query.sql" > "$RELEASE/$query.csv"
done
```

`frozen_months` memuat fitur dan provenance lengkap; `churn_outcomes` memuat seri untuk analisis, termasuk total tahunan sebagai window function; `churn_groups` membandingkan grup dalam repo. `--csv` menyajikan `NULL` sebagai kosong, berbeda dari nol. Lanjutkan ke [kompilasi laporan](../../docs/README.md).

`verified_bug_labeled_issues_opened` menghitung issue berlabel yang terlacak pada bulan dasar. `next_month_bug_labeled_issues` adalah outcome bulan berikutnya, bukan hitungan pada bulan dasar. Kedua kolom bergantung pada kecocokan ID, bukan klasifikasi audit. `next_month_bug_reports` hanya terisi dari audit eksternal. `observed_year_churn` menjumlahkan bulan yang tersedia, jadi baca bersama `observed_year_churn_months`.

`high_minus_low_mean` hanya terisi jika kedua grup punya sedikitnya dua outcome terverifikasi. Bandingkan arah, besaran, dan cakupan, bukan klaim kausal atau hasil uji signifikansi.
