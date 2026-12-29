# ScrapeForge

API pengambilan data web yang di-host sendiri, dengan bentuk request mirip Firecrawl
(`/v1/scrape`, `/v1/crawl`, `/v1/map`, `/v1/extract`, `/v1/batch/scrape`). Kompatibilitas
penuh dengan Firecrawl tidak diuji. Referensi lengkap: [docs/API.md](docs/API.md).

## Arsitektur

```mermaid
graph TD
    Client -->|HTTP :3002| API[api: FastAPI + dashboard admin]
    API --> Redis[(redis: antrean, cache, rate limit, sesi)]
    API --> Postgres[(postgres: job, hasil, kunci API)]
    Redis --> Worker[worker: arq]
    Worker --> Postgres
    API -->|HTTP statis| Web((Internet publik))
    Worker -->|HTTP statis| Web
    API --> Renderer[playwright: Chromium]
    Worker --> Renderer
    Renderer --> Egress[egress: proxy penjaga SSRF]
    Egress --> Web
```

Pengambilan halaman dicoba bertingkat:

1. HTTP biasa (httpx) dengan alamat IP yang sudah divalidasi dan dikunci.
2. Browser in-process dari Scrapling. **Catatan:** pada instalasi bersih dengan
   `scrapling==0.2.9` tingkat ini gagal diimpor (modul `browserforge` tidak ikut terpasang),
   jadi dilewati.
3. Layanan `playwright`, untuk halaman yang butuh JavaScript. Seluruh lalu lintas browser
   wajib lewat layanan `egress`; tanpa `EGRESS_PROXY` layanan ini menolak merender (503).

## Menjalankan dengan Docker Compose

Butuh Docker 24+ dan Compose v2.

```bash
git clone https://github.com/jossman14/scrapeforge.git
cd scrapeforge
cp .env.example .env
# isi dua rahasia ini di .env:
python3 -c "import secrets; print(secrets.token_hex(32))"      # KEY_HASH_SECRET
python3 -c "import secrets; print(secrets.token_urlsafe(24))"  # ADMIN_KEY
docker compose up -d --build
```

Buka `http://localhost:3002/admin`, masuk dengan `ADMIN_KEY`, buat kunci API, lalu:

```bash
export SCRAPEFORGE_KEY=sf_kunci_anda
curl -X POST http://localhost:3002/v1/scrape \
  -H "Authorization: Bearer $SCRAPEFORGE_KEY" -H "Content-Type: application/json" \
  -d '{"url": "https://example.com"}'
```

Migrasi database dijalankan otomatis saat kontainer `api` mulai (`make migrate` untuk manual).

| Layanan | Batas RAM | Port host | Fungsi |
|---------|-----------|-----------|--------|
| `api` | 256 MB | 3002 (semua antarmuka) | API, dashboard, `/health`, `/ready`, `/metrics` |
| `worker` | 256 MB | - | job crawl dan batch |
| `playwright` | 512 MB | - | render halaman ber-JavaScript |
| `egress` | 64 MB | - | proxy keluar untuk browser |
| `redis` | 128 MB | - | antrean, cache, penghitung, sesi |
| `postgres` | 256 MB | - | job, hasil, kunci API |

Untuk produksi, letakkan reverse proxy HTTPS di depan port 3002, set `ADMIN_COOKIE_SECURE=1`,
dan jangan buka `/metrics` serta `/docs` ke publik.

## Menjalankan tanpa Docker

`start.sh` hanya menjalankan API (dipakai dengan pm2; membaca `.env`, port default 4222).
Job crawl dan batch tetap `queued` sampai worker dijalankan terpisah.

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r api/requirements.txt -r worker/requirements.txt
# set DATABASE_URL, REDIS_URL, KEY_HASH_SECRET, ADMIN_KEY (mis. di .env)
python -m alembic -c api/alembic.ini upgrade head
./start.sh                                   # API
python -m arq worker.main.WorkerSettings     # worker (terminal lain, env yang sama)
```

## Variabel lingkungan

| Variabel | Default | Keterangan |
|----------|---------|------------|
| `DATABASE_URL` | postgres di compose | `postgresql+asyncpg://...` |
| `REDIS_URL` | `redis://redis:6379/0` | boleh memuat sandi |
| `KEY_HASH_SECRET` | kosong | rahasia HMAC untuk hash kunci API. Wajib diisi. Menggantinya membatalkan semua kunci (kunci lama yang di-hash tanpa rahasia di-hash ulang otomatis saat dipakai) |
| `ADMIN_KEY` | kosong | sandi dashboard, minimal 12 karakter. Kosong atau nilai contoh: dashboard mati |
| `ADMIN_COOKIE_SECURE` | kosong | `1` bila TLS diakhiri di proxy |
| `MAX_ACTIVE_JOBS_PER_KEY` | `50` | batas job belum selesai per kunci |
| `USER_AGENT` | `ScrapeForge/1.0 (+repo)` | identitas ke situs tujuan |
| `BROWSER_HEADERS` | kosong | `true` untuk header mirip browser (opt-in) |
| `PER_HOST_CONCURRENCY` | `2` | pengambilan bersamaan per host, per proses |
| `PLAYWRIGHT_URL` | `http://playwright:3000/render` | layanan render |
| `EGRESS_PROXY` | di-set compose | khusus layanan `playwright` |
| `EGRESS_HOST`, `EGRESS_PORT` | `127.0.0.1`, `3128` | khusus layanan `egress` |
| `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL` | kosong, OpenAI, `gpt-4o-mini` | untuk `/v1/extract` |
| `POSTGRES_PASSWORD` | `postgres` | hanya berlaku untuk volume baru |
| `PORT`, `HOST`, `WORKERS` | - | dibaca `start.sh`; image Docker memakai 3002 dan 2 worker |
| `LOG_LEVEL` | `INFO` | |

## Tes

```bash
pip install -r requirements-test.txt
pytest                                   # unit + regresi
```

- Tes regresi butuh PostgreSQL dan Redis **sekali pakai** (isinya dihapus):
  `TEST_DATABASE_URL` dan `TEST_REDIS_URL`. Tanpa itu tes tersebut dilewati.
  Targetnya server HTTP lokal; tidak ada permintaan ke internet.
- `tests/regression/test_renderer.py` jalan bila `CHROMIUM_EXECUTABLE_PATH` dan
  `RENDERER_NODE_PATH` (folder `node_modules` berisi `playwright-core`) diisi.
- Tes integrasi (`tests/integration`, `tests/test_scrape.py`) butuh stack yang hidup
  (`SCRAPEFORGE_BASE_URL`) dan sebagian mengakses situs sungguhan.

## Etika dan batasan

`robots.txt` dihormati secara default (galat server atau jaringan saat mengambilnya berarti
"jangan"), User-Agent jujur, dan pengambilan per host dibatasi. Pastikan Anda berhak
mengambil data dari situs tujuan.

Belum ada: screenshot, pembatalan job, penghapusan otomatis data lama, paginasi hasil job.

## Dokumen

- [docs/API.md](docs/API.md) - referensi API
- [docs/SECURITY_AUDIT.md](docs/SECURITY_AUDIT.md) - hasil audit keamanan dan risiko sisa
- [docs/RESEARCH.md](docs/RESEARCH.md) - proyek pembanding
- [LICENSE](LICENSE)
