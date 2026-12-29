# Audit keamanan (Desember 2026)

Lingkup: rekayasa defensif atas layanan ini sendiri. Metode: tinjauan kode manual (mengacu pada
kelas serangan skill audit keamanan Cloudflare), gitleaks seluruh riwayat, semgrep, osv-scanner,
dan uji lokal terhadap server HTTP di loopback. Tidak ada pengujian ke sistem pihak ketiga atau
produksi. Ini bukan penetration test penuh.

## Ringkasan

| Tingkat | Ditemukan | Diperbaiki | Sisa |
|---------|-----------|------------|------|
| Critical | 2 | 2 | 0 |
| High | 2 | 2 | 0 |
| Medium | 6 | 6 | 0 |
| Low | 5 | 5 | 0 |

Sisa risiko yang diterima atau belum bisa diverifikasi ada di bagian bawah.

## Temuan dan perbaikan

Tes regresi ada di `tests/regression/`.

| Tingkat | Temuan (sebelum) | Sesudah | Tes |
|---------|------------------|---------|-----|
| Critical | Compose memberi sandi admin bawaan yang tertulis di repo, pada port yang terbuka | Kosong, terlalu pendek, atau nilai contoh mematikan dashboard | `test_admin.py`, `test_deploy.py` |
| Critical | Pemeriksaan SSRF hanya pada URL awal untuk tingkat browser; pengalihan dan permintaan dalam halaman bisa mencapai jaringan internal | Semua lalu lintas browser lewat proxy yang memvalidasi dan mengunci IP per koneksi | `test_ssrf.py`, `test_renderer.py` |
| High | XSS tersimpan di dashboard lewat data job yang dikendalikan pengguna API | Tampilan dibangun dengan `textContent`; CSP tanpa skrip inline | `test_admin.py` |
| High | Satu halaman berisi markup rusak dapat membekukan seluruh proses API (biaya CPU kuadratik) | Ekspresi reguler dibuat linear | `test_availability.py` |
| Medium | Cookie sesi admin berisi sandi admin itu sendiri; tanpa pembatasan percobaan login; logout tidak mencabut sesi | Sesi acak di sisi server, throttle login, cek Origin | `test_admin.py` |
| Medium | Body request tanpa batas, dibaca sebelum autentikasi | Batas 1 MiB | `test_availability.py` |
| Medium | Tidak ada tenggat total pengambilan; server lambat menahan thread worker | Satu tenggat untuk seluruh pengambilan | `test_ssrf.py`, `test_availability.py` |
| Medium | Job per kunci tak terbatas; job di-antre sebelum di-commit; antrean bisa terusir oleh kebijakan memori Redis | Kuota, commit dulu, `volatile-lru` | `test_api.py`, `test_deploy.py` |
| Medium | `KEY_HASH_SECRET` tidak pernah sampai ke kontainer, sehingga hash dibuat dengan rahasia kosong | Diteruskan; kunci lama di-hash ulang saat dipakai | `test_admin.py`, `test_api.py`, `test_deploy.py` |
| Medium | Dependensi dengan advisori (Jinja2, python-multipart, Starlette) | Dinaikkan | osv-scanner |
| Low | Celah rentang IPv6 (bentuk NAT64/6to4 dan site-local) | Ditolak | `test_ssrf.py` |
| Low | Pesan galat membocorkan IP hasil resolusi dan teks eksepsi internal | Pesan generik; detail hanya di log | `test_ssrf.py` |
| Low | Kredensial di dalam URL tercatat di log | Disamarkan | `test_api.py` |
| Low | Dashboard tanpa header keamanan | CSP, nosniff, anti-framing, no-store | `test_admin.py` |
| Low | Cache dapat melewati `robots.txt` | `robots.txt` diperiksa lebih dulu | `test_api.py` |

Selama audit ulang, penyamar log yang ditambahkan pada perbaikan pertama ternyata juga berbiaya
kuadratik. Sudah diperbaiki dan diberi tes sebelum hasil ini diserahkan.

## Pemindai

- gitleaks: 6 hit, semuanya contoh `curl` berisi placeholder di riwayat `docs/API.md`
  (positif palsu). Tidak ada temuan pada commit baru.
- semgrep: 3 hit. Dua "kredensial di log" hanya mencatat ID kunci dan alamat klien; satu CORS
  `*` dibiarkan (lihat di bawah).
- osv-scanner: tersisa advisori `orjson` 3.13.0 (dependensi tidak langsung dari Scrapling),
  belum ada versi perbaikan saat audit.

## Risiko sisa

- **Konversi halaman besar mahal.** Mengubah halaman beberapa MB ke Markdown bisa memakan
  puluhan detik CPU. Sudah tidak memblokir event loop dan dibatasi rate limit, tetapi pemegang
  kunci masih bisa membebani layanan.
- Tingkat browser in-process (Scrapling) tidak bisa diuji: gagal diimpor pada instalasi bersih.
  Bila dihidupkan, verifikasi dulu bahwa browsernya benar-benar memakai proxy, termasuk untuk
  alamat loopback.
- Image Docker tidak dibangun dan stack Compose tidak dijalankan.
- `/metrics` dan `/docs` tanpa autentikasi; CORS `*` (autentikasi API memakai header Bearer,
  bukan cookie).
- Chromium dijalankan dengan `--no-sandbox` di dalam kontainer non-root.
- Redis tanpa sandi dan sandi PostgreSQL bawaan, keduanya hanya di jaringan internal Compose.
- Proxy `egress` mengizinkan port apa pun pada alamat publik.
- Batas konkurensi per host berlaku per proses; kuota job tidak atomik (bisa terlampaui
  sedikit oleh permintaan bersamaan).
- `GET /v1/jobs/{id}` tanpa rate limit dan tanpa paginasi.
- Throttle login memakai IP klien; di belakang reverse proxy semua klien tampak satu IP.

## Yang perlu dilakukan pemilik

1. Set `ADMIN_KEY` baru (minimal 12 karakter). Jika sandi bawaan lama pernah dipakai pada
   instalasi yang bisa dijangkau orang lain, anggap bocor: periksa dan cabut kunci API yang
   tidak dikenal.
2. Set `KEY_HASH_SECRET`, lalu pertimbangkan membuat ulang kunci API lama.
