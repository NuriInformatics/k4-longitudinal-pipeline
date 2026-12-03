# K4 Longitudinal Pipeline

Proyek Kelompok 4 untuk melihat hubungan antara churn kode TypeScript dan jumlah issue berlabel bug pada bulan berikutnya. Periode studi: Januari 2023–Desember 2025 (UTC), dengan Elysia sebagai repo pilot.

Pipeline mengambil issue dari GitHub, menghitung churn dari riwayat Git, dan menyimpan dataset bulanan di PostgreSQL. Label bug dicocokkan per repo; hasilnya bukan sensus bug atau bukti sebab-akibat.

## Mulai

Siapkan Podman Compose dan isi `.env` berdasarkan [`.env.example`](.env.example). Jangan timpa `.env` yang sudah ada atau memasukkannya ke Git.

```bash
podman compose build worker
podman compose up -d db
podman compose run --rm worker migrate
podman compose run --rm worker --help
```

Entrypoint Python: `python -m app.pipeline`. Daftar repo studi ada di [`config/study.toml`](config/study.toml), SHA historis di [`config/study-refs.toml`](config/study-refs.toml).
