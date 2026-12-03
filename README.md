# K4 Longitudinal Pipeline

Proyek Kelompok 4. Pipeline untuk mempelajari hubungan perubahan source TypeScript dengan laporan bug bulan berikutnya.

## Konfigurasi penelitian

- Sampel saat ini: `honojs/hono`, `elysiajs/elysia`, `prisma/orm`, `nestjs/nest`, dan `remix-run/react-router`. Elysia tetap repo pilot; cakupan repo lain belum diverifikasi.
- Periode bersama: Januari 2023–Desember 2025, UTC.
- Riwayat kode mengikuti branch utama **pada akhir periode studi**, bukan otomatis branch default GitHub hari ini. Untuk run 2023–2025, salin SHA repo dari [`config/study-refs.toml`](config/study-refs.toml) ke `--ref`. Manifest mencatat pin studi; CLI tidak memuatnya otomatis. Jangan menyambung lini kode yang berbeda untuk mengisi bulan kosong.
- Python CLI + `requests` untuk GitHub + psycopg/PostgreSQL + Git/static analysis + Podman.
- Respons mentah disimpan di PostgreSQL, bukan object storage.
- Ringkasan repo–bulan pilot tersedia di `analytics.repository_month_features`. `code-dataset` membuat versi baru dan me-refresh materialized view. API baca belum dibuat.
- Notebook, Kafka, Airflow belum diperlukan.
- Catatan perubahan dan kelanjutan lokal: [handoff terbaru](artefact/handoff/README.md).

Research questions:

1. Bagaimana tren bulanan perubahan kode dan laporan bug pada masing-masing repositori?
2. Bagaimana jumlah laporan bug bulan berikutnya berbeda antara bulan dengan churn rendah dan tinggi dalam repositori yang sama?
3. Bagaimana pola tersebut berbeda antarrepositori?

Churn bukan otomatis perubahan untuk memperbaiki bug. Laporan bug bukan seluruh cacat aktual; hubungan observasional bukan bukti sebab-akibat.

## Struktur

```text
app/
  config.py
  helpers/
  ingestion/         # transport/, issues/, pulls/, releases/
  code_analysis/     # Git, snapshot, churn, metrik
  database/          # github/, code_analysis/, datasets/; koneksi dan SQL bersama
  pipeline/          # __main__.py; cli/, runs/, code_analysis/, datasets/
config/              # Konfigurasi studi dan aturan analisis
sql/
  migrations/        # foundation/, github/, code_analysis/, datasets/
  analytics/         # Disiapkan untuk query penelitian
tests/
  code_analysis/
  database/
  ingestion/
  pipeline/          # runs/, github/, code_analysis/, datasets/
docs/                # Khusus persiapan/sumber LaTeX; dilacak Git
data/                # Workspace dan state; diabaikan Git
artefact/            # Desain, handoff per bulan, laporan per topik; lokal
Makefile             # make smoke: uji pilot PostgreSQL/GitHub
```

`migrate` menemukan file di semua subfolder, lalu menjalankannya menurut nomor global. Identitas dan checksum tetap berdasarkan nama dan isi file, bukan lokasi folder.

## Status implementasi

Pilot metadata repo dan issue memakai `requests.Session` untuk fetch GitHub. Worker menyimpan respons utuh di `raw.api_responses`, membaca dan menyaringnya, lalu langsung upsert ke `operational`. Upsert, status raw, dan checkpoint commit bersama; tidak ada loading ke staging. PR tidak dihitung sebagai issue. `resume` melanjutkan run yang sama.

`incremental` mengambil issue berdasarkan waktu pembaruan (`since`). Per repositori dan konfigurasi studi, batasnya adalah waktu mulai run issue terakhir yang `completed`, dikurangi lima menit. Overlap ini membaca ulang perubahan dekat batas; upsert berdasarkan ID mencegah duplikasi issue. Run `paused` atau `failed` tidak memajukan batas, dan `resume` memakai nilai `since` yang sudah tersimpan. Overlap tidak menjamin pagination lengkap jika daftar GitHub berubah saat dibaca.

Worker menolak Link yang mengubah filter issue. Respons itu tetap disimpan sebagai `rejected`, tanpa upsert atau perubahan checkpoint. `resume` melewatinya dan mengambil ulang halaman yang sama. Jalankan `migrate` untuk menerapkan `002_rejected_responses.sql` sebelum memakai worker baru.

Worker memegang satu lock repositori dan satu dari dua slot global. Worker lain untuk repo yang sama atau slot yang penuh ditolak dan dapat di-`resume` dengan run ID yang sama. Cooldown rate limit credential disimpan di `pipeline.github_rate_limit`, ditunggu sebelum request, dan hanya diperpanjang saat GitHub membalas rate limit. Jalankan `migrate` untuk `003_github_rate_limit.sql`.

Worker menyimpan akun pembuka issue dan menormalkan label dari respons issue terbaru. `issue-events` menyimpan `labeled`, `unlabeled`, `closed`, dan `reopened` secara terpisah, dengan ID event, waktu kejadian, aktor jika tersedia, dan referensi raw. Jalankan `migrate` sebelum memakai worker baru; `006_issue_events.sql` juga menambah kolom yang dibaca `status` dan `resume`.

Cakupan pilot **bukan** data historis lengkap. `initial` dan `resume` lulus smoke test GitHub live dengan Hono. Baseline Elysia selesai, lalu incremental live selesai dengan respons kosong. Dua worker live bersamaan pada repo berbeda sudah terverifikasi lewat `pg_locks`. Upsert incremental live nonkosong terverifikasi pada n8n: 43 entri, 42 PR disaring, 1 issue terhubung ke raw incremental. Rollback dan pemulihan Link yang ditolak diuji dengan respons simulasi. Pagination GitHub bukan snapshot konsisten. [Pilot Elysia](artefact/reports/datasets/m6-elysia-unified-coverage-2026-12-03.json) menghasilkan satu versi 36 bulan dan 35 pasangan kalender dengan kecocokan ID REST–Search di `analytics.monthly_churn_bug_pairs`. Pilot memakai replay pada PostgreSQL sekali pakai: 1.167 issue publik, 686 berlabel persis `bug`. Hitungan audit eksternal tetap `NULL` tanpa dokumen audit; outcome label bukan hasil audit.

## Menjalankan lokal

`python -m app.pipeline` masuk lewat [`__main__.py`](app/pipeline/__main__.py). [`cli/parser.py`](app/pipeline/cli/parser.py) mendefinisikan argumen; [`cli/main.py`](app/pipeline/cli/main.py) memanggil service sesuai perintah. Jalankan `python -m app.pipeline --help` untuk melihat perintah yang tersedia.

Python >=3.11:

```bash
python3.11 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m app.pipeline validate
```

`validate` tidak mengakses GitHub atau DB. Perintah lain membaca `PG*` dan `GITHUB_TOKEN` dari environment; CLI lokal juga membaca `.env` sederhana tanpa evaluasi shell. Environment proses diutamakan.

Tes unit berjalan tanpa PostgreSQL. Untuk tes integrasi, siapkan database uji kosong bernama `pipeline_incremental_test`, arahkan `PG*` ke database itu, lalu jalankan perintah tes dengan `PIPELINE_TEST_POSTGRES=1`. Suite menerapkan migrasi dan mengisi data uji; gunakan database kosong lagi pada rerun. Tes memakai respons GitHub simulasi.

### Dataset bulanan Elysia

Jalankan `code-dataset` di host dengan Python, Git, Node.js, dan PostgreSQL. Image worker Compose saat ini hanya untuk ingestion, bukan analisis kode. Gunakan bare clone penuh Elysia dan SHA tip yang dipin. Arahkan `PG*` ke database yang memang disiapkan untuk pilot sebelum menjalankan migrasi.

```bash
npm --prefix tools/typescript-metrics ci --ignore-scripts --no-audit --no-fund
.venv/bin/python -m app.pipeline migrate
.venv/bin/python -m app.pipeline git-history --repo elysiajs/elysia --path PATH --ref SHA
.venv/bin/python -m app.pipeline code-dataset --repo elysiajs/elysia --path PATH --ref SHA
```

Metadata repo harus sudah terintegrasi dengan `initial`. Ganti `PATH` dan `SHA` dengan clone dan tip lokal. `git-history` menyediakan hitungan commit dan author Git; keduanya `NULL` tanpa scan yang cocok.

Untuk menempelkan beberapa audit pada versi yang sama, ulangi `--issue-audit` dengan satu file per bulan:

```bash
.venv/bin/python -m app.pipeline code-dataset --repo elysiajs/elysia --path PATH --ref SHA \
  --issue-audit februari.json --issue-audit maret.json
```

Satu file tetap bisa dipakai. Bulan tanpa audit tetap `NULL`. Jika satu file tidak cocok dengan input beku, seluruh versi ditolak. Lihat [kontrak audit dan cakupan pilot](artefact/planning/steps/06-dataset-bulanan.md).

## Podman

Jika `.env` sudah ada, **jangan timpa dengan `.env.example`**. Isi `POSTGRES_PASSWORD` lokal yang kuat dan `GITHUB_TOKEN` untuk akses GitHub. Jangan mengganti password database yang sudah diinisialisasi hanya dengan mengedit `.env`.

Untuk uji live singkat dari root proyek, gunakan Make, Python 3, dan Podman Compose yang mendukung `up --wait`:

```bash
make smoke
```

Jika Compose tidak bisa terhubung ke Podman rootless, jalankan `systemctl --user start podman.socket` dulu.

Target memakai proyek Compose `longitudinal-manual`, terpisah dari proyek utama. Target membangun worker, memvalidasi studi, menunggu PostgreSQL siap, menjalankan migrasi, lalu mengambil satu halaman issue Hono (maksimal lima entri). Jika run `paused`, target memakai ID yang sama untuk `resume` satu halaman lagi. `paused` pada akhir uji normal; ini bukan pengambilan riwayat lengkap atau tes incremental. Untuk berhenti tanpa menghapus volume uji: `podman compose -p longitudinal-manual down`.

Untuk menjalankan langkah satu per satu pada proyek utama:

```bash
podman compose build worker
podman compose up -d db
podman compose run --rm worker migrate
podman compose run --rm worker initial --repo honojs/hono --page-size 5 --max-pages 1
```

`initial` mencetak run ID. Status `paused` normal jika batas halaman tercapai. Ganti `RUN_ID` dengan UUID tersebut:

```bash
podman compose run --rm worker status --run-id RUN_ID
podman compose run --rm worker resume --run-id RUN_ID --max-pages 1
```

Setelah `initial` berstatus `completed`, jalankan sinkronisasi baru:

```bash
podman compose run --rm worker incremental --repo honojs/hono --page-size 5 --max-pages 1
```

Jika hasilnya `paused` atau `failed`, gunakan `resume` dengan UUID run tersebut. Pakai `--max-pages 0` untuk berjalan sampai halaman terakhir.

### Riwayat event issue

Setelah baseline issue selesai untuk repo dan studi yang sama:

```bash
podman compose run --rm worker issue-events --repo honojs/hono --page-size 10 --max-pages 1
```

Lanjutkan dengan `resume` dan run ID yang sama. Run baru memindai ulang endpoint event repo dari awal, tanpa filter `since` atau jendela studi. Event dideduplikasi berdasarkan ID; nama label disimpan seperti pada respons pertama yang terintegrasi. Event PR dan tipe lain hanya tersimpan di raw. `tasks[].unmatched_events` menghitung entri event yang tidak dapat ditautkan ke issue lokal. Sinkronkan issue lalu mulai run event baru untuk mencoba menautkannya. Run event tidak mengubah label terkini atau cursor incremental issue.

**Jangan pakai `completed` sebagai bukti riwayat lengkap.** Probe dengan `per_page=100` pada 1 Desember 2026 menemukan halaman 300 sebagai batas pada Hono, n8n, dan Prisma; halaman 301 ditolak HTTP 422. Sampel endpoint per issue mengembalikan event lebih lama. Uji live Elysia memverifikasi dua halaman via `issue-events` dan `resume`, bukan cakupan studi.

### Rekonsiliasi issue terpilih

Terapkan migrasi `007_issue_event_reconciliation.sql` sebelum menjalankan worker baru, termasuk `status` dan `resume`. Setelah baseline issue selesai, pilih nomor issue yang sudah terintegrasi. Ulangi `--issue` untuk memilih lebih dari satu:

```bash
podman compose run --rm worker reconcile-issue-events --repo elysiajs/elysia --issue 6 --page-size 100 --max-pages 1
```

`--max-pages` membatasi halaman yang diproses per pemanggilan, bukan per issue. Retry HTTP tidak termasuk dalam batas ini. Lanjutkan dengan `resume --run-id RUN_ID`. Tiap issue punya checkpoint dan status sendiri. `completed` dengan `observed_events=0` berarti tidak ada entri dari empat tipe target pada halaman yang diproses; `unavailable` berarti HTTP 404/410, bukan nol. Gangguan lain menghentikan run agar bisa di-`resume`. Run `completed` berarti seluruh issue terpilih mencapai status akhir, termasuk `unavailable`. Counter menghitung entri mentah tipe target; tabel riwayat tetap deduplikasi berdasarkan ID. Rekonsiliasi seluruh repo belum dijalankan.

### Pull request

Terapkan migrasi `008_pull_requests.sql` sebelum mengambil PR. Tidak perlu baseline issue. Worker mengambil metadata repo terlebih dahulu, lalu halaman `/pulls`:

```bash
podman compose run --rm worker pull-requests --repo elysiajs/elysia --page-size 100 --max-pages 1
```

Gunakan `resume --run-id RUN_ID` untuk melanjutkan. PR tertutup hanya dihitung merged jika `merged_at` terisi. `merge_sha` menyimpan SHA yang dilaporkan GitHub setelah merge, bukan SHA merge percobaan pada PR terbuka. Run baru memindai ulang dari awal tanpa `since` atau filter periode. Uji terbatas tidak membuktikan cakupan historis.

### Review PR terpilih

Terapkan `009_pull_request_reviews.sql` sebelum memakai worker baru, termasuk `status` dan `resume`. Pilih nomor PR yang sudah tersimpan dari run `pull-requests`. Ulangi `--pull` untuk memilih beberapa PR:

```bash
podman compose run --rm worker reviews --repo elysiajs/elysia --pull 9 --pull 31 --page-size 10 --max-pages 1
```

Tiap PR punya checkpoint sendiri. Batas halaman berlaku untuk seluruh pemanggilan; `resume --run-id RUN_ID` melanjutkan run yang sama. Task `completed` dengan `observed_reviews=0` berbeda dari `unavailable` (HTTP 404/410). Counter menghitung entri yang diproses, termasuk duplikat; tabel `operational.reviews` menyimpan observasi terbaru per ID. Waktu submit dan akun reviewer bisa kosong. Run ini tidak mengubah cursor issue. Sampel dua PR bukan bukti cakupan historis.

### Relasi PR–issue

Terapkan migrasi `010_pull_request_issue_links.sql` sebelum memakai worker baru, termasuk `status` dan `resume`. Ambil issue dan PR dengan `initial` dan `pull-requests`, lalu pilih nomor issue yang sudah tersimpan. Ulangi `--issue` untuk memilih beberapa issue:

```bash
podman compose run --rm worker link-pr-issues --repo elysiajs/elysia --issue 59 --page-size 2 --max-pages 1
```

Lanjutkan dengan `resume --run-id RUN_ID`. Worker hanya membuat relasi dengan PR lokal dalam repo yang sama:

- `references`: timeline issue mencatat `cross-referenced` dari PR. Bukan bukti penutupan.
- `closing_commit_match`: event `closed` menyebut commit di repo yang sama; SHA cocok dengan tepat satu PR lokal yang sudah merged saat event terjadi. Ini kecocokan commit, bukan atribusi penutupan langsung ke PR.

Tiap relasi menyimpan respons raw timeline dan respons raw PR yang dipakai. `matched_link_events` dan `unmatched_link_events` menghitung kandidat yang berhasil atau gagal dicocokkan, bukan jumlah relasi unik. Kandidat tanpa PR lokal atau dengan beberapa kecocokan tidak dipaksakan menjadi relasi. Setelah menambah data PR, mulai run baru untuk mencocokkan ulang. `unavailable` (HTTP 404/410) bukan hasil kosong. Referensi lintas repo dan closure tanpa `commit_id` tetap hanya di raw; tidak adanya relasi bukan berarti tidak pernah ada referensi atau penutupan.

### Release dan tag

Jalankan `migrate` untuk menerapkan `011_releases.sql`, lalu ambil satu halaman release:

```bash
podman compose run --rm worker releases --repo elysiajs/elysia --page-size 5 --max-pages 1
```

Lanjutkan dengan `resume --run-id RUN_ID`. Worker mencari `refs/tags/<tag>` secara persis dan mengikuti annotated tag hingga commit. Tag yang tidak tersedia (HTTP 404/410) atau menunjuk objek non-commit menghasilkan SHA `NULL` dengan status terpisah. `target_commitish` tidak dipakai sebagai pengganti. SHA mencerminkan tag saat lookup, bukan jaminan isi tag saat release dibuat.

`--max-pages` hanya menghitung halaman daftar release. Tiap tag unik per halaman menambah satu lookup; annotated tag dapat menambah hingga delapan lookup objek. Pakai `--page-size` kecil untuk membatasi request. Metadata, retry, dan lookup tag tidak terhitung sebagai halaman. Respons lookup yang sudah tersimpan dipakai kembali saat `resume`.

PostgreSQL tidak mengekspos port host. Volume database tetap dipertahankan. Skema atau tabel staging lama, jika ada, tidak dihapus dan tidak dipakai worker baru. Mengganti environment tidak mengganti password role pada volume yang sudah diinisialisasi.

Untuk berhenti tanpa menghapus volume:

```bash
podman compose down
```

Worker memakai `PG*` untuk PostgreSQL melalui psycopg. Image worker belum memasang Git atau tool TypeScript; jalankan impor Git dari host dengan akses ke DB. Lock dependensi transitif dan digest image belum ditambahkan. `*.egg-info` diabaikan Git.

## Riwayat Git lokal

Jalankan `migrate` untuk menerapkan `012_git_history.sql`. Metadata repo harus sudah tersimpan dari run GitHub, tetapi run itu tidak harus selesai. Arahkan `PG*` ke DB yang dapat diakses dari host. Dengan Git yang mendukung `--no-lazy-fetch` (diuji pada 2.56):

```bash
.venv/bin/python -m app.pipeline git-history --repo elysiajs/elysia \
  --path data/repositories/elysia.git --ref refs/heads/main
```

`--path` menunjuk bare clone atau clone biasa non-shallow yang sudah ada, dengan `origin` sesuai repo studi. Sesuaikan `--ref` dengan ref lokal yang tersedia. Worker membaca objek lokal tanpa fetch, checkout, atau menjalankan kode sampel. Git history tidak membutuhkan token GitHub setelah metadata repo tersedia.

Worker mencatat SHA tip dan semua commit yang dapat dijangkau dari tip dengan waktu **committer** dalam periode studi, termasuk commit dari cabang yang dimerge. Parent disimpan sesuai urutan asli, meski SHA parent tidak berada dalam periode. Ini bukan hitungan churn first-parent. Nama dan email Git disimpan lokal sebagai metadata identitas, tanpa menebak akun GitHub.

Satu scan diintegrasikan dalam satu transaksi. Jika gagal, ulangi perintah; tidak ada checkpoint halaman. Scan dengan studi, repo, ref, dan tip yang sama dipakai ulang. Jika ref berpindah, scan baru tidak menimpa keanggotaan scan lama.

## Pilot snapshot bulanan

Dengan clone lokal yang sama, pilih SHA akhir bulan tanpa mengakses DB atau GitHub:

```bash
.venv/bin/python -m app.pipeline snapshots --repo elysiajs/elysia \
  --path data/repositories/elysia.git --ref refs/heads/main
```

Untuk setiap bulan studi, worker memilih commit pertama saat menelusuri jalur first-parent dari tip yang waktu committernya sebelum pukul 00:00 UTC tanggal 1 bulan berikutnya. Urutan jalur menentukan pilihan saat timestamp seri atau tidak monoton. Tanpa commit yang memenuhi batas, hasilnya `no_eligible_commit` dengan SHA `null`. CLI hanya menghasilkan JSON; belum menulis snapshot ke DB.

## Pilot churn TypeScript

```bash
.venv/bin/python -m app.pipeline churn --repo elysiajs/elysia \
  --path data/repositories/elysia.git --ref refs/heads/main
```

Churn adalah jumlah baris ditambah dan dihapus. Setiap commit di jalur first-parent dibandingkan dengan parent pertamanya (commit root dengan tree kosong), lalu dikelompokkan menurut bulan UTC dari waktu committer. Ini bukan diff antar-snapshot atau hitungan perbaikan bug.

Churn dan metrik snapshot memakai pathspec Git yang sama dari `config/analysis.toml`. Atur `[source_roots]` dan, jika perlu, `[source_exclude_patterns]` per repo tanpa mengubah kode. Scope versi 3 memakai `src/` untuk Elysia dan Hono, `packages/` untuk NestJS, Prisma ORM, dan React Router. Paket yang dikirim, termasuk CLI, adapter, dan helper testing publik, tetap dihitung. Tes internal, contoh, benchmark, dan tooling build yang teridentifikasi dikecualikan. Repo tanpa root khusus memakai filter umum, bukan scope produksi yang terverifikasi.

Untuk `prisma/orm`, pakai `--ref fd479fdcb26b48c6014d13f1c7caee6a2b7e4946`. Commit ini [masuk ke `main` pada 31 Desember 2025](https://github.com/prisma/orm/pull/28976). Riwayat `main` saat itu sekarang berada di `v7` setelah [pertukaran branch](https://github.com/prisma/orm/pull/29826). [Audit Git lokal](artefact/reports/code_analysis/m8-prisma-historical-main-2026-12-03.json) menemukan snapshot first-parent untuk 36/36 bulan; churn dan cakupan issue belum diuji pada pin ini. Issue tetap dihitung di tingkat repo, bukan per branch.

Tanpa commit yang memenuhi syarat untuk snapshot, bulan berstatus `no_eligible_commit` dan churn `NULL`, bukan nol.

Filter diterapkan sebelum deteksi rename 50%. Rename tanpa edit dalam scope tidak menambah churn; file yang masuk atau keluar scope dihitung sebagai penambahan atau penghapusan. Bulan dengan binary atau diff gagal berstatus `partial` dan churn `null`, bukan nol. JSON mencatat SHA tip, versi Git, versi scope, root, dan hash konfigurasi. Tidak ada checkout, akses DB, atau request API.

## Pilot metrik TypeScript

Siapkan Node.js dan [tool TypeScript yang dipin](tools/typescript-metrics/README.md), lalu jalankan:

```bash
.venv/bin/python -m app.pipeline metrics --repo elysiajs/elysia \
  --path data/repositories/elysia.git --ref refs/heads/main
```

Runner membaca blob Git lokal tanpa checkout atau menjalankan source. `snapshots` memetakan bulan ke SHA; `snapshot_metrics` menyimpan LOC per file dan kompleksitas per fungsi sekali per SHA dalam satu pemanggilan. Untuk membandingkan dengan churn, pakai SHA tip yang sama, serta cocokkan versi dan hash konfigurasi scope.

`no_eligible_commit` berarti tidak ada SHA. `empty` berarti tidak ada file dalam scope; file valid bisa ber-LOC nol. Parse gagal, blob tidak terbaca, dan source yang tidak didukung menghasilkan `partial` dengan LOC total `null`. Symlink tidak diikuti; blob non-UTF-8 atau berisi byte NUL tidak diparse. Kegagalan tool menghentikan perintah.

Tanpa `--store`, perintah tidak mengakses DB. Untuk menyimpan hasil, arahkan `PG*` ke DB tujuan, terapkan `013_snapshot_metrics.sql` lewat `migrate`, lalu tambahkan `--store`. Metadata repo harus sudah tersimpan, tetapi `git-history` tidak wajib. Commit snapshot yang belum ada diimpor saat diperlukan, termasuk commit sebelum periode yang dipakai ulang.

`--store` mengembalikan ID hasil, status, LOC total, dan `reused` per SHA. Hasil `complete`/`empty` dipakai ulang untuk repo, SHA, tool, versi, dan konfigurasi yang sama. Hasil `partial` disimpan tetapi dianalisis ulang pada pemanggilan berikutnya. Satu snapshot disimpan dalam satu transaksi; kegagalan tidak membatalkan snapshot sebelumnya.

## Pilot dataset kode bulanan

Setelah `migrate` menerapkan migrasi hingga `021_verified_label_pairs.sql`, jalankan di host dengan Node.js dan akses ke PostgreSQL:

```bash
.venv/bin/python -m app.pipeline code-dataset --repo elysiajs/elysia \
  --path data/repositories/elysia.git --ref refs/heads/main
```

Perintah ini memakai penyimpanan dan cache metrik yang sama, lalu membuat ID versi baru dan mengunci referensi bulan, SHA, serta hasil analisis untuk versi itu. `analytics.snapshot_code_features` menghitung LOC per file secara terpisah dari jumlah dan kompleksitas fungsi. Median dan P90 memakai `percentile_cont` (interpolasi linear). Tanpa fungsi, statistik kompleksitas `null`; snapshot kosong punya LOC dan jumlah fungsi nol. Hasil parsial atau snapshot tanpa SHA tidak diisi nol. Delta LOC hanya dihitung untuk dua bulan kalender berurutan dengan LOC tersedia.

`code_features` juga memuat churn first-parent yang disimpan bersama versi, dari SHA tip dan scope yang sama. Issue, event, PR, dan review memakai observasi per respons dari run studi yang sama, bukan pointer terkini yang dibagi antarestudi. Manifest mencatat run yang memiliki halaman terproses.

Migrasi `020` tidak mengubah raw atau versi dataset lama. Build baru menolak repo/studi yang masih memiliki halaman terproses tanpa observasi per respons agar data lama tidak terbaca sebagai nol. Untuk pilot baru gunakan konfigurasi studi terpisah dan ambil ulang data. Pemulihan observasi lama belum diotomatisasi; jangan mengganti status halaman secara manual.

`issue_coverage` adalah `unverified` jika ada halaman terproses dan `unavailable` jika tidak ada. Manifest mencatat jumlah halaman terproses per run, bukan bukti cakupan per bulan. `observed_issues_opened` hanya menghitung issue yang tertangkap; nol berarti tidak ada observasi.

`code-dataset` membaca [registri label laporan bug](config/bug-report-labels.toml), terpisah dari daftar sampel `config/study.toml`. Ingestion tidak berubah: issue open dan closed disimpan tanpa filter label, PR disaring. Setelah itu, `observed_bug_labeled_issues_opened` menghitung setiap issue sekali jika salah satu nama label persis cocok, menurut bulan pembuatan UTC. Judul dan isi issue tidak dipakai. Ini label saat diobservasi, bukan saat issue dibuka. Manifest menyimpan aturan terpilih dan hash; revisi TOML berlaku untuk versi dataset baru.

Repo tanpa aturan atau tanpa input issue menghasilkan `null`. Nol berarti tidak ada kecocokan dalam observasi yang tersedia, bukan tidak ada laporan bug. `issues_opened`, `bug_reports`, dan `next_month_bug_reports` tetap memakai hasil audit eksternal jika tersedia, bukan proxy label. [Bukti pemetaan](artefact/reports/labels/bug-report-label-registry-2026-12-03.md) tersedia di catatan lokal.

### Outcome label bulan berikutnya

Setelah REST issue terintegrasi, gunakan konfigurasi studi dan DB yang sama untuk mencocokkan ID per bulan dengan GitHub Search:

```bash
.venv/bin/python -m app.pipeline verify-issue-coverage \
  --repo elysiajs/elysia --month 2024-02-01 > cakupan-2024-02.json
```

Output JSON hanya ditulis ke stdout jika himpunan ID sama. Periksa exit code sebelum memakai file; shell dapat membuat file kosong saat perintah gagal. Respons Search tidak lengkap, duplikat, perbedaan ID, kegagalan API, dan hasil di atas batas 1.000 tidak diterima. Search hanya pembanding, bukan pengganti ingestion REST, dan pencocokan bukan bukti sensus historis.

Tambahkan `--issue-coverage cakupan-2024-02.json` pada `code-dataset`; ulangi opsi untuk bulan lain. Bentuk file:

```json
{
  "repository": "elysiajs/elysia",
  "month": "2023-02-01",
  "evidence": "Sumber, waktu pengambilan, dan metode pemeriksaan daftar ID",
  "issue_ids": [1571288583, 1579109019, 1590402896, 1590403140]
}
```

Pipeline memeriksa kesetaraan himpunan ID dengan input beku; tidak menilai apakah sumber pembanding lengkap. Cantumkan `[]` hanya bila bukti menunjukkan tidak ada issue publik pada bulan itu. Bulan atau ID duplikat dan bukti yang tidak cocok membatalkan versi. `churn_bug_pairs` memisahkan `next_month_bug_labeled_issues` dari `next_month_bug_reports` (audit). Hitungan label `null` untuk bulan berikutnya yang tidak diverifikasi, aturan tidak tersedia, atau tidak ada bulan berikutnya. `outcome_issue_ids_verified` hanya menyatakan pencocokan daftar ID, bukan sensus historis atau validasi makna label.

## Dokumentasi desain lokal

- [Struktur proyek](artefact/design/project-structure.md)
- [ERD dan database](artefact/design/erd.md)
- [Alur pipeline](artefact/design/pipeline-flow.md)

Dokumen di `artefact/` diabaikan Git, sehingga tautan hanya tersedia jika folder lokalnya ada. Diagram memakai Mermaid. Dokumen merupakan rancangan target; status implementasi aktual tercatat di README ini.

## Langkah berikutnya

`resume` setelah restart PostgreSQL saat run `paused`, dua worker live bersamaan, cooldown bersama, serta incremental kosong dan nonkosong sudah terverifikasi. Lock lepas setelah proses pemegang lock dibunuh diuji simulasi. M4 menambah event issue. Rekonsiliasi issue terpilih sudah diuji. [Audit sampel empat repo](artefact/reports/github/m4-audit.md#sampel-rekonsiliasi-dan-biaya-request) mengukur biaya request dan mencocokkan ID event antar-endpoint. Backfill penuh menunggu daftar issue lokal dan kuota. Ingestion PR, review terpilih, referensi PR–issue, serta release dan resolusi tag sudah lulus uji live terbatas. Elysia adalah pilot pengembangan; React Router memakai pipeline yang sama untuk uji terbatas lintas repo. `code-dataset` menyimpan snapshot, churn, dan observasi issue per versi. Berikutnya: siapkan scope sumber dan verifikasi ID issue untuk repo lain sebelum eksekusi lintas repo. Audit manual tetap terpisah. Observasi kontributor API tetap di M4. Baca [catatan proyek](artefact/README.md) untuk roadmap dan hasil pilot.
