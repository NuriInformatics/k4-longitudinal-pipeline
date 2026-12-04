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

## API baca lokal

Arahkan `PG*` ke PostgreSQL yang dapat diakses dari host, dengan role baca. PostgreSQL Compose di atas tidak membuka port host. API tidak memerlukan token GitHub.

```bash
python -m pip install '.[api]'
python -m flask --app app.api.main:create_app run --host 127.0.0.1
curl 'http://127.0.0.1:5000/v1/datasets?repo=elysiajs/elysia'
```

Pakai ID versi dari daftar untuk membaca `/v1/datasets/{id}`, `/months`, atau `/churn-bug-pairs`. API hanya membaca dataset yang sudah dibuat.
