const http = require('http');
const { chromium } = require('playwright-core');

const PORT = parseInt(process.env.PORT || '3000', 10);
// Every connection the browser opens goes through this SSRF-filtering proxy
// (api/engine/egress_proxy.py). Without it the service refuses to render.
const EGRESS_PROXY = process.env.EGRESS_PROXY || '';
const USER_AGENT = process.env.USER_AGENT || 'ScrapeForge/1.0 (+https://github.com/jossman14/scrapeforge)';
const MAX_PAGES = parseInt(process.env.MAX_PAGES || '4', 10);
const MAX_BODY_BYTES = 64 * 1024;
const MAX_HTML_CHARS = 10 * 1024 * 1024;
const MAX_WAIT_MS = 30000;

const BROWSER_ARGS = [
  '--disable-dev-shm-usage',
  '--no-sandbox',
  '--disable-gpu',
  '--disable-setuid-sandbox',
  '--disable-background-timer-throttling',
  '--disable-backgrounding-occluded-windows',
  '--disable-renderer-backgrounding',
  // UDP paths would bypass the proxy.
  '--disable-quic',
  '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
];

let launching;
let active = 0;

async function getBrowser() {
  const current = launching && (await launching.catch(() => null));
  if (current && current.isConnected()) return current;
  launching = chromium.launch({
    args: BROWSER_ARGS,
    // Playwright also forces loopback addresses through the proxy.
    proxy: { server: EGRESS_PROXY },
    executablePath: process.env.CHROMIUM_EXECUTABLE_PATH || undefined,
  });
  return launching;
}

function parseBody(req) {
  return new Promise((resolve, reject) => {
    let data = '';
    req.on('data', chunk => {
      data += chunk;
      if (data.length > MAX_BODY_BYTES) {
        reject(new Error('Body too large'));
        req.destroy();
      }
    });
    req.on('end', () => {
      try { resolve(JSON.parse(data || '{}')); }
      catch (e) { reject(new Error('Invalid JSON')); }
    });
    req.on('error', reject);
  });
}

function send(res, status, body) {
  const payload = JSON.stringify(body);
  res.writeHead(status, {
    'Content-Type': 'application/json',
    'Content-Length': Buffer.byteLength(payload),
  });
  res.end(payload);
}

function isWebUrl(value) {
  try { return ['http:', 'https:'].includes(new URL(value).protocol); }
  catch { return false; }
}

async function render({ url, waitFor, userAgent }) {
  const browser = await getBrowser();
  // newPage() on the browser gives an isolated context, closed with the page.
  const page = await browser.newPage({ userAgent: userAgent || USER_AGENT, serviceWorkers: 'block' });
  try {
    const waitUntil = waitFor === 'networkidle' ? 'networkidle' : 'load';
    const response = await page.goto(url, { waitUntil, timeout: 30000 });
    if (response && response.headers()['x-egress-blocked']) {
      return [403, { error: 'Target is not allowed' }];
    }
    if (Number.isInteger(waitFor) && waitFor > 0) {
      await page.waitForTimeout(Math.min(waitFor, MAX_WAIT_MS));
    }
    const html = (await page.content()).slice(0, MAX_HTML_CHARS);
    return [200, { html, status: response ? response.status() : 200 }];
  } finally {
    await page.close().catch(() => {});
  }
}

const server = http.createServer(async (req, res) => {
  if (req.method === 'GET' && req.url === '/health') {
    return send(res, 200, { status: 'ok' });
  }

  if (req.method !== 'POST' || req.url !== '/render') {
    return send(res, 404, { error: 'Not found' });
  }

  let body;
  try {
    body = await parseBody(req);
  } catch {
    return send(res, 400, { error: 'Invalid JSON body' });
  }

  if (!body || !isWebUrl(body.url)) return send(res, 400, { error: '`url` must be an http(s) URL' });
  if (!EGRESS_PROXY) return send(res, 503, { error: 'EGRESS_PROXY is not configured' });
  if (active >= MAX_PAGES) return send(res, 503, { error: 'Renderer is busy' });

  active += 1;
  try {
    const [status, payload] = await render(body);
    return send(res, status, payload);
  } catch (err) {
    console.error('render failed:', err.message);
    return send(res, 502, { error: 'Render failed' });
  } finally {
    active -= 1;
  }
});

server.listen(PORT, process.env.HOST || '0.0.0.0', () => {
  console.log(`Playwright service listening on :${PORT}`);
});

async function shutdown() {
  const browser = launching && (await launching.catch(() => null));
  if (browser) await browser.close().catch(() => {});
  server.close(() => process.exit(0));
}

process.on('SIGTERM', shutdown);
process.on('SIGINT', shutdown);
