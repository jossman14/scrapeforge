/* ScrapeForge console. Everything from the server is inserted with textContent. */
'use strict';

const $ = (id) => document.getElementById(id);
const POLL_MS = 5000;
const DASH = '—';

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  Object.assign(node, props);
  node.append(...children);
  return node;
}

function fmtDuration(s) {
  if (s === null || s === undefined) return DASH;
  return s < 60 ? `${s.toFixed(1)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
}

function fmtUptime(s) {
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  if (d) return `${d} d ${h} h`;
  return h ? `${h} h ${m} min` : `${m} min`;
}

function fmtDate(iso) {
  return iso ? new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : DASH;
}

async function api(url, options) {
  const res = await fetch(url, options);
  if (res.status === 401) {
    location.href = '/admin/login';
    throw new Error('Signed out.');
  }
  if (!res.ok) throw new Error(`The server answered with status ${res.status}.`);
  return res.json();
}

/* ── Rendering ───────────────────────────────────────── */

function figure(label, value, tone) {
  return el('div', { className: tone || '' }, el('dt', { textContent: label }), el('dd', { textContent: value }));
}

function renderStats({ health, queue }) {
  const service = (name, ok, good, bad) => figure(name, ok ? good : bad, ok ? 'ok' : 'bad');
  $('health').replaceChildren(
    service('Redis', health.redis.connected, `Connected, ${health.redis.used_memory}`, 'Down'),
    service('Postgres', health.postgres.connected, 'Connected', 'Down'),
    service('Worker', health.workers > 0, 'Running', 'No heartbeat'),
    figure('API uptime', fmtUptime(health.uptime_seconds)),
  );
  $('queue').replaceChildren(
    figure('Queued', queue.queued),
    figure('Running', queue.running),
    figure('Completed, 24 h', queue.completed_24h),
    figure('Failed, 24 h', queue.failed_24h, queue.failed_24h ? 'bad' : ''),
    figure('Average duration, 24 h', fmtDuration(queue.avg_duration_seconds)),
    figure('Jobs per minute, 1 h', queue.jobs_per_minute ?? DASH),
  );
}

function cell(label, content, className) {
  const td = el('td', { className: className || '' }, content);
  td.dataset.label = label;
  return td;
}

function emptyRow(columns, text) {
  return el('tr', {}, el('td', { colSpan: columns, className: 'empty', textContent: text }));
}

const lastRendered = {};

/* Re-render only on change, and give focus back to the same button afterwards. */
function renderRows(id, items, columns, emptyText, toRow) {
  const snapshot = JSON.stringify(items);
  if (lastRendered[id] === snapshot) return;
  lastRendered[id] = snapshot;
  const focused = document.activeElement?.dataset?.id;
  $(id).replaceChildren(...(items.length ? items.map(toRow) : [emptyRow(columns, emptyText)]));
  if (focused) $(id).querySelector(`[data-id="${CSS.escape(focused)}"]`)?.focus();
}

function rowButton(text, label, id, onClick, className = 'btn') {
  const button = el('button', { type: 'button', textContent: text, className });
  button.setAttribute('aria-label', label);
  button.dataset.id = id;
  button.addEventListener('click', onClick);
  return button;
}

function renderJobs(jobs) {
  renderRows('jobs', jobs, 6, 'No jobs yet. Queue one with POST /v1/crawl or /v1/batch/scrape.', (job) =>
    el('tr', {},
      cell('Status', el('span', { className: `state state-${job.status}`, textContent: job.status })),
      cell('Type', job.type),
      cell('URL', job.url || DASH, 'url'),
      cell('Duration', fmtDuration(job.duration_seconds)),
      cell('Created', fmtDate(job.created_at)),
      cell('', rowButton('Details', `Details of ${job.type} job for ${job.url || 'no URL'}`, job.id,
        () => showJob(job)), 'action'),
    ));
}

function renderKeys(keys) {
  renderRows('keys', keys, 5, 'No active keys. Create one to start calling the API.', (key) =>
    el('tr', {},
      cell('Name', el('span', {}, el('strong', { textContent: key.name }), ' ',
        el('code', { textContent: key.id.slice(0, 8) }))),
      cell('Limit', `${key.rate_limit_per_minute} per minute`),
      cell('Last used', key.last_used_at ? fmtDate(key.last_used_at) : 'Never'),
      cell('Created', fmtDate(key.created_at)),
      cell('', rowButton('Revoke', `Revoke key ${key.name}`, key.id, () => askRevoke(key), 'btn btn-danger'), 'action'),
    ));
}

/* ── Polling ─────────────────────────────────────────── */

let timer;

async function refresh() {
  clearTimeout(timer);
  try {
    const [stats, jobs, keys] = await Promise.all(
      ['stats', 'jobs', 'keys'].map((name) => api(`/admin/api/${name}`)));
    renderStats(stats);
    renderJobs(jobs);
    renderKeys(keys);
    $('load-error').hidden = true;
    $('last-updated').textContent = `Updated ${new Date().toLocaleTimeString()}`;
  } catch (err) {
    // Only rewrite the message when it changes, so screen readers hear it once.
    const text = `Could not refresh. ${err.message} Figures below may be out of date.`;
    if ($('load-error').hidden || $('load-error-text').textContent !== text) {
      $('load-error-text').textContent = text;
      $('load-error').hidden = false;
    }
  }
  timer = setTimeout(refresh, POLL_MS);
}

/* ── Dialogs ─────────────────────────────────────────── */

function announce(message) {
  $('status').textContent = message;
  setTimeout(() => { if ($('status').textContent === message) $('status').textContent = ''; }, 5000);
}

function showJob(job) {
  const row = (label, value, className) =>
    [el('dt', { textContent: label }), el('dd', { textContent: value, className: className || '' })];
  $('job-detail').replaceChildren(
    ...row('Status', job.status),
    ...row('Type', job.type),
    ...row('URL', job.url || DASH, 'mono'),
    ...row('Job ID', job.id, 'mono'),
    ...row('Created', fmtDate(job.created_at)),
    ...row('Duration', fmtDuration(job.duration_seconds)),
    ...(job.error_message ? row('Message', job.error_message, 'mono') : []),
  );
  $('job-dialog').showModal();
}

$('new-key').addEventListener('click', () => {
  $('create-form').reset();
  $('create-error').hidden = true;
  $('create-dialog').showModal();
});

$('create-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  $('create-submit').disabled = true;
  $('create-submit').textContent = 'Creating…';
  try {
    const data = await api('/admin/api/keys', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: $('key-name').value.trim(), rate_limit_per_minute: Number($('key-rate').value) }),
    });
    $('create-dialog').close();
    $('key-value').value = data.key;
    $('copy-result').textContent = '';
    $('reveal-dialog').showModal();
    $('key-value').select();
    announce('API key created.');
    refresh();
  } catch (err) {
    $('create-error').textContent = `Key not created. ${err.message}`;
    $('create-error').hidden = false;
  } finally {
    $('create-submit').disabled = false;
    $('create-submit').textContent = 'Create key';
  }
});

$('copy-key').addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText($('key-value').value);
    $('copy-result').textContent = 'Copied.';
  } catch {
    $('key-value').select();
    $('copy-result').textContent = 'Copying is blocked here. The key is selected; copy it manually.';
  }
});

// Do not leave the secret in the page once the dialog is gone.
$('reveal-dialog').addEventListener('close', () => { $('key-value').value = ''; });

let revokeId = null;

function askRevoke(key) {
  revokeId = key.id;
  $('revoke-name').textContent = key.name;
  $('revoke-error').hidden = true;
  $('revoke-dialog').showModal();
}

$('revoke-confirm').addEventListener('click', async () => {
  $('revoke-confirm').disabled = true;
  try {
    await api(`/admin/api/keys/${encodeURIComponent(revokeId)}`, { method: 'DELETE' });
    $('revoke-dialog').close();
    announce('Key revoked.');
    await refresh();
    $('new-key').focus();
  } catch (err) {
    $('revoke-error').textContent = `Key not revoked. ${err.message}`;
    $('revoke-error').hidden = false;
  } finally {
    $('revoke-confirm').disabled = false;
  }
});

for (const button of document.querySelectorAll('[data-close]')) {
  button.addEventListener('click', () => button.closest('dialog').close());
}

$('retry').addEventListener('click', refresh);
refresh();
