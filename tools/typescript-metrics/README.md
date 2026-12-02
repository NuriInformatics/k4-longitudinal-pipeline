# Pilot metrik TypeScript

Tool ini membaca JSON dari stdin, bukan file konfigurasi atau dependency repositori sampel. TypeScript 5.9.3 mem-parse sintaks tanpa type checking, resolving import, compile, atau menjalankan source.

```bash
npm --prefix tools/typescript-metrics ci --ignore-scripts --no-audit --no-fund
npm --prefix tools/typescript-metrics test
printf '%s\n' '[{"path":"example.ts","source":"const pick = (flag: boolean) => flag ? 1 : 0;"}]' \
  | node tools/typescript-metrics/analyze.mjs
```

- **LOC:** jumlah baris fisik tidak kosong yang berisi token source. Komentar dan baris kosong tidak dihitung. Deklarasi tipe dalam file yang masuk scope tetap dihitung. Baris tidak kosong di dalam token multiline dihitung.
- **Kompleksitas:** per fungsi dengan body, mulai dari 1. Tambah 1 untuk `if`, loop `for`/`for-in`/`for-of`/`while`/`do`, `catch`, tiap `case` non-default, ternary runtime, serta `&&`, `||`, `??` dan assignment pendeknya. Tidak menghitung default parameter, optional chaining, branching pada tipe, atau branch dari fungsi bersarang ke fungsi luarnya. Ini definisi pilot, bukan klaim setara ESLint atau McCabe pada seluruh konstruksi TypeScript.
- `parse_error` dan `unsupported` menghasilkan `loc: null` dan `functions: null`, bukan nol. File valid tanpa token atau tanpa fungsi bisa menghasilkan LOC 0 atau daftar fungsi kosong.

Runner snapshot memakai scope Elysia yang sama untuk churn dan metrik. `metrics --store` menyimpan hasil di PostgreSQL dan memakai ulang hasil lengkap dengan SHA serta konfigurasi yang sama. `code-dataset` membekukan referensi hasil per versi. Lihat [cara menjalankan pilot](../../README.md#dataset-bulanan-elysia).
