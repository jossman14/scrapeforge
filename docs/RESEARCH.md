# Riset proyek pembanding (29 Desember 2026)

Fokus: arsitektur layanan, pertahanan SSRF, antrean, dan desain API. Teknik melewati anti-bot
di luar lingkup dan tidak diteliti. Data lisensi dari GitHub API; temuan berasal dari berkas
yang disebut (dibaca sebagian, bukan seluruh repo). Tidak ada kode yang disalin.

Keputusan: **Dipakai** = mengubah kode di repo ini; **Ide** = menjadi pembanding atau
mengonfirmasi desain; **Tidak** = tidak diterapkan.

## Pertahanan SSRF

| Repo | Lisensi | Berkas dan temuan | Keputusan |
|------|---------|-------------------|-----------|
| [stripe/smokescreen](https://github.com/stripe/smokescreen) | MIT | `pkg/smokescreen/smokescreen.go`: proxy egress yang me-resolve, mengklasifikasi alamat, lalu men-dial | Ide: desain proxy `egress` |
| [JordanMilne/Advocate](https://github.com/JordanMilne/Advocate) (diarsipkan) | NOASSERTION | `advocate/addrvalidator.py`: juga memeriksa IPv4-mapped, 6to4, Teredo, prefiks DNS64 | Ide: daftar periksa rentang IPv6 |
| [azu/request-filtering-agent](https://github.com/azu/request-filtering-agent) | MIT | `src/request-filtering-agent.ts`: tolak bila salah satu jawaban DNS ditolak | Ide: perilaku kita sama |
| [arkadiyt/ssrf_filter](https://github.com/arkadiyt/ssrf_filter) | MIT | `lib/ssrf_filter/ssrf_filter.rb`: daftar rentang panjang termasuk NAT64 lokal; redirect manual | Dipakai: daftar jadi bahan uji; uji lanjutan menemukan `fec0::/10` lolos |
| [doyensec/safeurl](https://github.com/doyensec/safeurl) | Apache-2.0 | `client.go`: validasi di `Dialer.Control` saat koneksi, plus daftar port | Ide: pembatasan port belum diterapkan |
| [IncludeSecurity/safeurl-python](https://github.com/IncludeSecurity/safeurl-python) (diarsipkan) | MIT | `safeurl/safeurl.py`: loop redirect manual yang memvalidasi tiap lompatan | Ide: sama dengan `safe_http` |
| [hakobe/paranoidhttp](https://github.com/hakobe/paranoidhttp) | MIT | `client.go`: tolak bila ada IP terlarang, lalu dial IP yang dipilih | Ide: konfirmasi IP pinning |
| [daenney/ssrf](https://github.com/daenney/ssrf) | MIT | `ssrf.go`: catatan risiko `64:ff9b::7f00:1` (NAT64) | Ide: mendukung pembukaan bentuk tertanam |
| [y-mehta/ssrf-req-filter](https://github.com/y-mehta/ssrf-req-filter) | MIT | `lib/index.js`: hanya memeriksa `range() === 'unicast'` saat lookup | Tidak: lebih lemah dari yang ada |
| [fin1te/safecurl](https://github.com/fin1te/safecurl) | tidak ada | `SafeCurl.php`: `FOLLOWLOCATION` dimatikan, redirect diikuti manual | Tidak: tanpa lisensi; polanya sudah ada |
| [OWASP/CheatSheetSeries](https://github.com/OWASP/CheatSheetSeries) | CC-BY-SA-4.0 | SSRF Prevention: validasi IP hasil resolusi, matikan redirect, kontrol lapisan jaringan | Dipakai: daftar periksa audit |
| [gotenberg/gotenberg](https://github.com/gotenberg/gotenberg) | MIT | `pkg/gotenberg/outbound.go`: kebijakan keluar dengan resolve, cek publik, dial terkunci, dan perlakuan khusus proxy environment | Ide |

## Antrean dan worker

| Repo | Lisensi | Berkas dan temuan | Keputusan |
|------|---------|-------------------|-----------|
| [python-arq/arq](https://github.com/python-arq/arq) | MIT | `arq/worker.py`: `retry_jobs=True`, `max_tries=5`, job yang dibatalkan diulang; `health_check_interval` default 3600 | Dipakai: tugas dibuat idempoten; heartbeat 30 detik |
| [celery/celery](https://github.com/celery/celery) | NOASSERTION | `docs/userguide/tasks.rst`: tugas sebaiknya idempoten sebelum diizinkan diulang | Dipakai: hasil percobaan lama dibuang |
| [rq/rq](https://github.com/rq/rq) | NOASSERTION | `rq/worker/base.py`: `clean_registries` dengan lock pemeliharaan | Tidak: arq sudah mengulang job yang terputus |
| [Bogdanp/dramatiq](https://github.com/Bogdanp/dramatiq) | LGPL-3.0 | `middleware/retries.py`: batas retry dan backoff maksimum | Tidak: tidak menambah retry otomatis |
| [taskiq-python/taskiq](https://github.com/taskiq-python/taskiq) | MIT | `smart_retry_middleware.py`: backoff eksponensial dengan jitter | Tidak: sama alasannya |
| [procrastinate-org/procrastinate](https://github.com/procrastinate-org/procrastinate) | MIT | `manager.py`: deteksi job macet lewat heartbeat worker | Ide |
| [coleifer/huey](https://github.com/coleifer/huey) | MIT | `huey/api.py`: tugas punya masa berlaku (`expires`) | Ide |

## Layanan scraping dan crawling

| Repo | Lisensi | Berkas dan temuan | Keputusan |
|------|---------|-------------------|-----------|
| [firecrawl/firecrawl](https://github.com/firecrawl/firecrawl) | AGPL-3.0 | `engines/utils/safeFetch.ts`: cek literal sebelum kirim dan cek `remoteAddress` setelah konek | Ide saja (AGPL) |
| [unclecode/crawl4ai](https://github.com/unclecode/crawl4ai) | Apache-2.0 | `deploy/docker/egress_broker.py`: satu aturan untuk semua egress, IP dikunci, galat tidak membocorkan alamat | Ide: konfirmasi desain dan pesan galat |
| [D4Vinci/Scrapling](https://github.com/D4Vinci/Scrapling) | BSD-3-Clause | `spiders/robotstxt.py`: 5xx atau galat jaringan berarti dilarang | Dipakai: galat jaringan kini berarti dilarang |
| [scrapy/scrapy](https://github.com/scrapy/scrapy) | BSD-3-Clause | `downloadermiddlewares/robotstxt.py`: robots sebagai middleware dengan parser per origin | Tidak: cache Redis per origin sudah cukup |
| [apify/crawlee](https://github.com/apify/crawlee) | Apache-2.0 | `utils/src/internals/robots.ts`: merujuk RFC 9309, 4xx izinkan, 5xx larang | Ide: konfirmasi |
| [apify/crawlee-python](https://github.com/apify/crawlee-python) | Apache-2.0 | `_basic_crawler.py`: opsi robots, default mati; `autoscaled_pool.py`: batas tugas per menit | Tidak: default kita tetap menghormati robots |
| [spider-rs/spider](https://github.com/spider-rs/spider) | MIT | `configuration.rs`: batas redirect, ukuran halaman, konkurensi | Ide: pembanding batas |
| [adbar/trafilatura](https://github.com/adbar/trafilatura) | Apache-2.0 | `settings.cfg`: ukuran maks 20 MB, redirect 2, timeout 30 | Ide: batas 10 MB dan 5 redirect dipertahankan |
| [scrapinghub/splash](https://github.com/scrapinghub/splash) | BSD-3-Clause | `request_middleware.py`: buang permintaan ke domain di luar daftar | Ide: daftar domain izin belum dibuat |
| [browserless/browserless](https://github.com/browserless/browserless) | NOASSERTION | `src/limiter.ts`: antrean konkurensi dengan penolakan saat penuh | Ide: pembanding batas halaman di renderer |
| [google/robotstxt](https://github.com/google/robotstxt) | Apache-2.0 | `README.md`: parser acuan (C++) | Tidak: `urllib.robotparser` cukup |
| [encode/httpx](https://github.com/encode/httpx) | BSD-3-Clause | `docs/advanced/timeouts.md`: timeout berlaku per operasi, tidak ada total | Dipakai: tenggat total memakai `asyncio.wait_for` |

## Desain API

| Repo | Lisensi | Berkas dan temuan | Keputusan |
|------|---------|-------------------|-----------|
| [laurentS/slowapi](https://github.com/laurentS/slowapi) | MIT | `extension.py`: header `X-RateLimit-*` dan `Retry-After` | Ide: `Retry-After` saja |
| [long2ice/fastapi-limiter](https://github.com/long2ice/fastapi-limiter) | NOASSERTION | `depends.py`: identifier dan callback yang bisa diganti | Tidak: limiter Lua yang ada cukup |
| [fastapi/full-stack-fastapi-template](https://github.com/fastapi/full-stack-fastapi-template) | MIT | `core/config.py`: menolak rahasia bernilai contoh di luar mode pengembangan | Ide: konfirmasi penolakan sandi contoh |
| [zalando/restful-api-guidelines](https://github.com/zalando/restful-api-guidelines) | CC-BY-4.0 | 202 untuk asinkron, 429 dengan `Retry-After`, `Idempotency-Key` | Dipakai: `Retry-After` pada kuota job. `Idempotency-Key` belum |
| [microsoft/api-guidelines](https://github.com/microsoft/api-guidelines) | NOASSERTION | `azure/Guidelines.md`: pola operasi panjang dan idempotensi | Tidak: mengubah kontrak `jobId` |
