# K4 Longitudinal Pipeline

Proyek Kelompok 4 untuk membandingkan churn TypeScript dan jumlah issue berlabel bug pada bulan berikutnya. Periode: Januari 2023–Desember 2025 (UTC). Sampel: Hono, Elysia, Prisma ORM, NestJS, dan React Router.

Pipeline mengambil issue dari GitHub, menghitung churn dari riwayat Git, dan menyimpan dataset bulanan di PostgreSQL. Label bug dicocokkan per repo; hasilnya bukan sensus bug atau bukti sebab-akibat.

## Mulai

1. Dari folder proyek, cek `podman --version`, `podman-compose version`, dan `make --version`. Siapkan `.env` berdasarkan [`.env.example`](.env.example) bila belum ada. Isi `GITHUB_TOKEN`, `POSTGRES_PASSWORD`, dan `DASHBOARD_DB_PASSWORD` yang berbeda dari password database. Jangan commit `.env`.
2. Jalankan `make up` untuk membangun image dan menyalakan stack. `INSTALL_PIPELINE=false` adalah default. Untuk memanggil `pipeline` tanpa `./`, set `INSTALL_PIPELINE=true` di `.env` atau jalankan `make up INSTALL_PIPELINE=true` untuk sekali jalan. Make memasang symlink ke `~/.local/bin/pipeline` **sebelum** Compose dimulai. Direktori itu harus sudah ada di `PATH`; shell tidak diedit dan command yang sudah ada tidak ditimpa. `false` tidak melepas symlink lama.
3. Daftarkan repo dari `config/target.toml`:

   ```bash
   ./pipeline add
   ./pipeline list
   ```

   `add` tanpa opsi membaca daftar `repositories` di `config/target.toml`. Gunakan `--repo OWNER/REPO OWNER/REPO` untuk daftar pilihan, atau impor [contoh TXT](config/repos-example.txt) dari host:

   ```bash
   ./pipeline add --file config/repos-example.txt
   ```

   `--file` menerima path absolut atau relatif terhadap direktori shell. Pisahkan nama repo dengan koma atau baris baru. Daftar TXT hanya dipakai untuk pemanggilan itu; `target.toml` tidak diubah. `add` hanya mendaftarkan sumber, tidak mengambil issue atau menjalankan build.
4. Bangun dataset untuk semua sumber aktif atau untuk satu repo:

   ```bash
   ./pipeline run all
   ./pipeline run --repo OWNER/REPO
   ```

   `run` menyiapkan mirror Git, memeriksa pin, mengambil issue tanpa batas halaman, mencocokkan ID REST–Search tiap bulan, lalu membekukan churn, metrik, dan outcome. Repo harus ada di `target.toml` dan punya aturan di `bug-report-labels.toml`. Pin studi yang cocok dengan periode didahulukan, lalu `--ref` (satu repo), lalu aturan tanggal. Jika pin tidak valid atau coverage tidak cocok, dataset baru tidak diterbitkan.

   Antrean berjalan selama CLI hidup. Default maksimal lima worker; `--workers 1` menurunkan paralelisme. Batas 600 detik per repo mulai saat worker dijalankan, bukan saat masuk antrean. Jika satu repo gagal atau timeout, repo lain tetap berjalan. Hasil JSON memuat status, tahap terakhir, error atau ID dataset; exit code 1 berarti ada repo yang tidak selesai. GitHub Search membatasi 1.000 hasil per bulan; kecocokan ID bukan jaminan sensus historis.

   Ulangi repo yang gagal dengan `./pipeline run --repo OWNER/REPO`. Checkpoint issue yang belum selesai dipakai kembali; bila baseline selesai, ingestion berikutnya incremental. Jika repo besar memang butuh waktu lebih lama, gunakan misalnya `--timeout 1200`. Bulan dengan churn atau metrik parsial tercantum di `partial_code_months`, bukan dianggap nol.

Registri baru kosong. `initial` dan `incremental` mengambil hingga 100 entri per halaman secara default; CLI tidak membatasi jumlah halaman kecuali `--max-pages` diberikan. Ini mengikuti halaman yang disediakan GitHub, bukan jaminan cakupan historis. Setelah `make up`, `./pipeline` dan `pipeline` menjalankan worker yang sama lewat `podman-compose -p longitudinal run --rm -T --no-deps worker`. Pemanggilan CLI tidak memulai ulang layanan; data tetap di volume PostgreSQL.

`./pipeline remove --repo OWNER/REPO` menonaktifkan sumber tanpa menghapus data, hanya bila tidak ada run yang masih terbuka. Lihat perintah lain dengan `./pipeline --help`.

Entrypoint Python: `python -m app.pipeline`. Target dan sampel studi ada di [`config/target.toml`](config/target.toml), SHA historis di [`config/study-refs.toml`](config/study-refs.toml).

Untuk menghentikan stack, jalankan `make down`. Container proyek dihapus; volume, data PostgreSQL, dan image tetap ada. Jalankan `make up` untuk menyalakannya kembali.

**Reset permanen:** `make down db` menghentikan stack lalu menghapus hanya volume PostgreSQL proyek, termasuk registri sumber, hasil ingestion, dan dataset. Image beserta paketnya, `.env`, serta volume `pipeline_data` dan `pipeline_artefact` tetap ada. Jalankan `make up`, lalu `./pipeline add` untuk mengisi ulang registri.

## Dashboard lokal

Tetapkan `DASHBOARD_DB_PASSWORD` di `.env`, berbeda dari `POSTGRES_PASSWORD`. Satu `compose up` membangun API dan worker. Worker berjalan saat dipanggil lewat CLI, bukan sebagai daemon.

Buka [dashboard](http://127.0.0.1:8000/dashboard). Startup menyiapkan skema dan role baca, tanpa menjalankan ingestion. Menu **Dataset** mengekspor CSV fitur bulanan dan outcome untuk satu atau semua repo pada studi dan transformasi yang sama. Kosongkan rentang bulan untuk seluruh periode. API JSON tetap tersedia di `/v1/datasets`.

## Pemulihan dan reproduksi

Jika run berhenti, cek `./pipeline runs --repo OWNER/REPO`, lalu lanjutkan ID yang sama dengan `./pipeline resume --run-id RUN_ID`. Jalankan `./pipeline incremental --repo OWNER/REPO` setelah baseline selesai. Data kosong bukan bukti bahwa resource sudah diperiksa; outcome label hanya terisi bila ID issue cocok dengan Search.

Untuk dataset beku, gunakan [query analisis](sql/analysis/README.md) dan [build laporan lokal](docs/README.md). Hasil dapat diulang dari snapshot rilis yang sama, bukan dengan mengandalkan keadaan GitHub saat ini.
