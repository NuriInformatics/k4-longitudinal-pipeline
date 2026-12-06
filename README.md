# K4 Longitudinal Pipeline

Proyek Kelompok 4 untuk membandingkan churn TypeScript dan jumlah issue berlabel bug pada bulan berikutnya. Periode: Januari 2023–Desember 2025 (UTC). Sampel: Hono, Elysia, Prisma ORM, NestJS, dan React Router.

Pipeline mengambil issue dari GitHub, menghitung churn dari riwayat Git, dan menyimpan dataset bulanan di PostgreSQL. Label bug dicocokkan per repo; hasilnya bukan sensus bug atau bukti sebab-akibat.

## Mulai

Siapkan Podman Compose dan isi `.env` berdasarkan [`.env.example`](.env.example). Jangan timpa `.env` yang sudah ada atau memasukkannya ke Git.

```bash
podman compose up -d --build
./pipeline list
./pipeline add --repo elysiajs/elysia
./pipeline initial --repo elysiajs/elysia --max-pages 1
./pipeline runs --repo elysiajs/elysia
```

Registri mulai kosong. `add --repo` menerima beberapa nama dipisah spasi; `remove --repo` menonaktifkan sumber hanya jika tidak ada run yang masih terbuka. Gunakan `resume --run-id RUN_ID` untuk melanjutkan run, atau `./pipeline --help` untuk melihat opsi lain.

Entrypoint Python: `python -m app.pipeline`. Sampel studi tetap di [`config/study.toml`](config/study.toml), SHA historis di [`config/study-refs.toml`](config/study-refs.toml).

## Dashboard lokal

Tetapkan `DASHBOARD_DB_PASSWORD` di `.env`, berbeda dari `POSTGRES_PASSWORD`. Satu `compose up` membangun API dan worker. Worker berjalan saat dipanggil lewat CLI, bukan sebagai daemon.

Buka [dashboard](http://127.0.0.1:8000/dashboard). Startup menyiapkan skema dan role baca, tanpa menjalankan ingestion. Menu **Dataset** mengekspor CSV fitur bulanan dan outcome untuk satu atau semua repo pada studi dan transformasi yang sama. Kosongkan rentang bulan untuk seluruh periode. API JSON tetap tersedia di `/v1/datasets`.

## Pemulihan dan reproduksi

Jika `initial` berhenti karena batas halaman atau error yang dapat dipulihkan, cek `./pipeline runs --repo OWNER/REPO`, lalu lanjutkan ID yang sama dengan `./pipeline resume --run-id RUN_ID --max-pages 25`. Jalankan `./pipeline incremental --repo OWNER/REPO` setelah baseline selesai. Data kosong bukan bukti bahwa resource sudah diperiksa; outcome label hanya terisi bila ID issue cocok dengan Search.

Untuk dataset beku, gunakan [query analisis](sql/analysis/README.md) dan [build laporan lokal](docs/README.md). Hasil dapat diulang dari snapshot rilis yang sama, bukan dengan mengandalkan keadaan GitHub saat ini.
