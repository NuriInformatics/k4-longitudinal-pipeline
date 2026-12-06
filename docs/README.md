# Laporan LaTeX

`main.tex` memuat metode dan batas interpretasi. Tabel dan narasi hasil dibuat dari CSV versi beku, bukan disunting manual. Hasil kompilasi tanpa CSV ditandai sebagai draf tanpa hasil. Seluruh laporan tetap draf hingga ditinjau penulis.

1. Ekspor empat CSV sesuai [petunjuk query studi](../sql/analysis/README.md).
2. Tambahkan `study-refs.toml` yang dipakai untuk rilis ke direktori CSV. Jalankan dari akar proyek, dengan `RELEASE` berupa path absolut:

   ```bash
   python3 tools/study-report/render_results.py "$RELEASE"
   ```

3. Kompilasi memakai LaTeX lokal. `TEXINPUTS` menambah lokasi hasil tanpa menyalinnya ke `docs/`:

   ```bash
   cd docs
   TEXINPUTS="$RELEASE:" latexmk -pdf -interaction=nonstopmode -halt-on-error \
     -outdir="$RELEASE" main.tex
   ```

Generator memeriksa pin, versi, kalender, pasangan t+1, dan agregat grup. Hasil `summary.json` dan `results.tex` tidak ditimpa; gunakan direktori rilis baru untuk build lain. Jangan unggah data mentah atau manuskrip tanpa persetujuan.
