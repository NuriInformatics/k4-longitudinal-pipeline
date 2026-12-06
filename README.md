# K4 Longitudinal Pipeline

Proyek Kelompok 4 untuk melihat hubungan antara churn kode TypeScript dan jumlah issue berlabel bug pada bulan berikutnya. Periode studi: Januari 2023–Desember 2025 (UTC), dengan Elysia sebagai repo pilot.

Pipeline mengambil issue dari GitHub, menghitung churn dari riwayat Git, dan menyimpan dataset bulanan di PostgreSQL. Label bug dicocokkan per repo; hasilnya bukan sensus bug atau bukti sebab-akibat.

## Mulai

Siapkan Podman Compose dan isi `.env` berdasarkan [`.env.example`](.env.example). Jangan timpa `.env` yang sudah ada atau memasukkannya ke Git.

```bash
podman compose build worker
podman compose up -d db
./pipeline migrate
./pipeline list
./pipeline add --repo elysiajs/elysia
./pipeline initial --repo elysiajs/elysia --max-pages 1
./pipeline runs --repo elysiajs/elysia
```

Registri mulai kosong. `add --repo` menerima beberapa nama dipisah spasi; `remove --repo` menonaktifkan sumber hanya jika tidak ada run yang masih terbuka. Gunakan `resume --run-id RUN_ID` untuk melanjutkan run, atau `./pipeline --help` untuk melihat opsi lain.

Entrypoint Python: `python -m app.pipeline`. Sampel studi tetap di [`config/study.toml`](config/study.toml), SHA historis di [`config/study-refs.toml`](config/study-refs.toml).

## Dashboard lokal

Isi `DASHBOARD_DB_PASSWORD` di `.env`, berbeda dari `POSTGRES_PASSWORD`.

```bash
podman compose up -d --build api
```

Buka [dashboard](http://127.0.0.1:8000/dashboard). Startup menyiapkan skema dan role baca, tanpa menjalankan ingestion. Menu **Dataset** mengekspor CSV fitur bulanan dan outcome untuk satu atau semua repo pada studi dan transformasi yang sama. Kosongkan rentang bulan untuk seluruh periode. API JSON tetap tersedia di `/v1/datasets`.
