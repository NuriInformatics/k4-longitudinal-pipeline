# K4 Longitudinal Pipeline

Pipeline GitHub untuk membuat dataset bulanan churn TypeScript, issue berlabel bug, dan aktivitas repo. Periode studi: Januari 2023 sampai Desember 2025 (UTC).

## 1. Nyalakan stack

Butuh Podman, `podman-compose`, dan Make. Jika belum punya `.env`:

```bash
cp .env.example .env
```

Isi `GITHUB_TOKEN`, `POSTGRES_PASSWORD`, dan `DASHBOARD_DB_PASSWORD`. Pakai password berbeda untuk database dan dashboard. Jangan commit `.env`.

```bash
make up
```

Untuk memasang `pipeline` ke PATH, gunakan `make up INSTALL_PIPELINE=true`. Secara default, gunakan `./pipeline`.

## 2. Daftarkan repo

Pilih salah satu cara pendaftaran. `add` belum mengambil data GitHub untuk dataset.

```bash
./pipeline add                             # daftar dari config/target.toml
./pipeline add --file config/target.txt     # daftar dari TXT, pisah dengan koma atau baris
./pipeline add --repo elysiajs/elysia      # satu repo
./pipeline list                            # cek repo terdaftar
```

Repo yang akan diproses harus ada di [target studi](config/target.toml) dan memiliki [aturan label bug](config/bug-report-labels.toml).

## 3. Jalankan dan unduh dataset

```bash
./pipeline run all                         # semua repo aktif
./pipeline run --repo elysiajs/elysia      # satu repo saja
```

Perintah langsung mengembalikan ID batch dan `dashboard_url`. Worker berjalan di Podman, maksimal lima repo paralel. Jatah retry bawaan 600 detik dimulai saat kegagalan sementara pertama, bukan saat job mulai.

Buka [Dashboard](http://127.0.0.1:8000/dashboard). **Runs** menampilkan progres dan error. **Dataset** menyediakan CSV ringkas (33 kolom) dan lengkap (53 kolom). Keduanya mencakup semua baris sesuai filter, bukan hanya halaman yang terlihat.

## 4. Ulangi job yang gagal

Setelah batch selesai, ambil ID-nya dari **Runs**. Retry membuat batch baru, tidak mengulang repo yang sukses, dan memakai checkpoint jika tersedia.

```bash
./pipeline retry --batch BATCH_ID
./pipeline retry --batch BATCH_ID --repo OWNER/REPO
```

## Perintah lain

```bash
./pipeline --help
./pipeline runs --repo OWNER/REPO
./pipeline resume --run-id RUN_ID           # lanjutkan ingestion, bukan batch
podman-compose -p longitudinal ps
podman-compose -p longitudinal logs -f worker
podman-compose -p longitudinal up -d --build --no-deps --force-recreate api  # update dashboard saja
make down                                  # hentikan stack, data tetap tersimpan
```

**Hindari `make down db` kecuali memang ingin reset.** Perintah ini menghapus registri, checkpoint, log, dan dataset PostgreSQL.

[Query analisis](sql/analysis/README.md) · [Sumber laporan LaTeX](docs/main.tex)
