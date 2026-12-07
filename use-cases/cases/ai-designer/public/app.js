// AI document assistant, a three-step wizard: the user describes the communication → Claude generates the data form
// (sample data the user can change) → Claude builds the WFD in Designer (live log)

const $ = id => document.getElementById(id);
const escapeHtml = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

let status = null;        // last api/status answer
let current = null;       // { job, source: EventSource, timer }
let lastDone = null;      // the done/failed event, redrawn on language change
let sample = null;        // the data of the form (step 2)
let step = 1;             // step shown
let reached = 1;          // furthest step the user got to
let libraryId = null;     // the saved form being edited
let libraryText = '';     // its description: another description is another form
let baseSample = null;    // the data the design was built with ("Reset sample data")
let formSpec = null;      // how Claude presents that data: { currency, sections, fields }, or null
let design = null;        // ICM location of the WFD built for this form, which "Edit the design" changes
let designBuilt = null;   // when it was built or last changed (ISO date), for the step 3 heading
let newDesign = false;    // step 2 of a form with a WFD: the user chose to build a new WFD instead
let saveTimer = null;
let designUrl = null;     // cloud mode: the Content Author editor link of that template
let designVertical = '';  // cloud mode: its base template

// Cloud mode (Quadient Cloud · Content Author) instead of Designer, as the Studio is configured
const isCloud = () => !!(status && status.mode === 'cloud');

// The template's preview in Content Author, from its location ("LATAM/Demo/AI/carta"): forms saved earlier keep an
// older link, so it is always worked out again
function templateUrl(location, fallback = null) {
  if (!isCloud() || !location || !status.cloudUrl) return fallback;
  const parts = location.split('/').filter(Boolean);
  parts[parts.length - 1] += '.jld';
  return `${status.cloudUrl}/authoring/?view=interactiveTemplate:${parts.map(encodeURIComponent).join(':')}&namespace=templates`;
}

// Texts that differ in cloud mode carry their cloud key in data-i18n-cloud
function applyMode() {
  const cloud = isCloud();
  document.querySelectorAll('[data-i18n-cloud]').forEach(el => {
    if (!el.dataset.i18nDesigner) el.dataset.i18nDesigner = el.dataset.i18n;
    el.dataset.i18n = cloud ? el.dataset.i18nCloud : el.dataset.i18nDesigner;
    el.textContent = t(el.dataset.i18n);
  });
  $('name-ext').hidden = cloud;
  document.body.classList.toggle('cloud-mode', cloud);
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) }
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(data.error || res.statusText), { data });
  return data;
}

function setBusy(button, busy) {
  button.disabled = busy;
  button.classList.toggle('busy', busy);
}

// ── Connections ──
// A business user only needs to know whether everything is ready: the header shows it, and the details (Designer,
// ICM, Claude, sample folder, fonts, Scaler) open in a side panel
function renderStatusPill() {
  const pill = $('status-pill');
  let state = 'pending';
  if (status) {
    const blocking = !(status.mcp.ok && status.icm.ok && status.claude);
    const missing = isCloud() ? !!(status.pending || []).length
      : (!status.sampleDir || (status.pdfEngine === 'scaler' && !status.scalerEndpoint) || !(status.fonts || []).length);
    state = blocking ? 'fail' : (missing ? 'warn' : 'ok');
  }
  pill.className = `status-pill ${state}`;
  $('status-pill-text').textContent = t({ pending: 'ai.status.checking', ok: 'ai.status.pillOk', warn: 'ai.status.pillWarn',
    fail: 'ai.status.pillFail' }[state]);
}

function openStatus() {
  const drawer = $('status-drawer');
  if (!drawer.open) drawer.showModal();
}
function renderStatus() {
  const list = $('checks');
  if (!status) return;
  const item = (state, title, text) => `<li class="check ${state}"><span class="check-icon">${
    { ok: '✓', warn: '!', fail: '✕' }[state]}</span><span><strong>${escapeHtml(title)}:</strong> ${escapeHtml(text)}</span></li>`;
  applyMode();
  if (isCloud()) return renderCloudStatus(item);
  list.innerHTML = [
    item(status.mcp.ok ? 'ok' : 'fail', t('ai.status.designer'), status.mcp.message || t('ai.status.unreachable')),
    status.mcp.ok ? item(status.icm.ok ? 'ok' : 'fail', 'ICM', status.icm.message) : '',
    item(status.claude ? 'ok' : 'fail', 'Claude', status.claude ? t('ai.status.claudeOk', { model: status.model })
      : t('ai.status.claudeMissing')),
    item(status.sampleDir ? 'ok' : 'warn', t('ai.status.samples'), status.sampleDir
      ? t('ai.status.samplesOk', { dir: status.sampleDir }) : t('ai.status.samplesMissing')),
    status.icm.ok ? fontsItem(item) : '',
    item(status.pdfEngine === 'scaler' && !status.scalerEndpoint ? 'warn' : 'ok', t('ai.status.pdf'),
      status.pdfEngine === 'scaler' ? t('ai.status.pdfScaler') : t('ai.status.pdfDesigner')),
    item(status.scalerEndpoint ? 'ok' : 'warn', t('ai.status.scaler'), status.scalerEndpoint
      ? status.scalerEndpoint : t('ai.status.scalerMissing'))
      .replace('</span></li>', ` <button type="button" class="link-btn" id="scaler-open">${escapeHtml(t('ai.status.scalerConfigure'))}</button></span></li>`)
  ].join('');
  $('scaler-open').onclick = openScalerForm;
  renderStatusPill();
  // The same Designer and ICM checks, next to the reminder before the build
  $('designer-checks').innerHTML = [
    item(status.mcp.ok ? 'ok' : 'fail', t('ai.status.designer'), status.mcp.message || t('ai.status.unreachable')),
    status.mcp.ok ? item(status.icm.ok ? 'ok' : 'fail', 'ICM', status.icm.message) : ''
  ].join('');
  $('designer-reminder').classList.toggle('ready', !!(status.mcp.ok && status.icm.ok));
  $('folder').textContent = status.folder;
  updateButtons();
}

// Cloud mode: the Quadient Cloud session, the verticals (base templates) and Claude
function renderCloudStatus(item) {
  // A session that can no longer be renewed is restored from here: the tenant's login in a pop-up
  const restore = `<button type="button" class="link-btn" data-cloud-restore>${escapeHtml(t('ai.cloud.restore'))}</button>`;
  const cloudItem = item(status.mcp.ok ? 'ok' : 'fail', 'Quadient Cloud', status.mcp.message || t('ai.status.unreachable'));
  const checks = [
    status.sessionExpired ? cloudItem.replace('</span></li>', ` ${restore}</span></li>`) : cloudItem,
    status.mcp.ok ? item(status.icm.ok ? 'ok' : 'fail', t('ai.cloud.verticals'), status.icm.message) : ''
  ];
  const pending = status.pending || [];
  $('checks').innerHTML = [
    ...checks,
    status.mcp.ok && pending.length ? item('warn', t('ai.cloud.pending'), t('ai.cloud.pendingText', { names: pending.join(', ') })) : '',
    item(status.claude ? 'ok' : 'fail', 'Claude', status.claude ? t('ai.status.claudeOk', { model: status.model })
      : t('ai.status.claudeMissing'))
  ].join('');
  renderStatusPill();
  $('designer-checks').innerHTML = checks.join('');
  $('designer-reminder').classList.toggle('ready', !!(status.mcp.ok && status.icm.ok));
  document.querySelectorAll('[data-cloud-restore]').forEach(b => { b.onclick = restoreCloudSession; });
  $('folder').textContent = `${status.folder}/`;
  updateButtons();
}

// Signs in to Quadient Cloud again; the pop-up's page tells this one when it is done
function restoreCloudSession() {
  const popup = window.open('api/cloud/connect', 'quadient-cloud-login', 'width=520,height=720');
  if (!popup) alert(t('ai.cloud.popupBlocked'));
}

window.addEventListener('message', e => {
  if (e.origin !== window.location.origin || !e.data || e.data.type !== 'ai-cloud-session') return;
  if (!e.data.ok) alert(e.data.message);
  loadStatus();
});

// The fonts can be dozens of files: a count, and the names folded away in columns
function fontsItem(item) {
  const fonts = status.fonts || [];
  const folder = `${status.folder}fonts/`;
  if (!fonts.length) return item('warn', t('ai.status.fonts'), t('ai.status.fontsMissing', { folder }));
  const names = fonts.map(f => f.split('/').pop()).sort((a, b) => a.localeCompare(b));
  const list = `<details class="font-list"><summary>${escapeHtml(t('ai.status.fontsShow'))}</summary><ul>${
    names.map(n => `<li>${escapeHtml(n)}</li>`).join('')}</ul></details>`;
  return item('ok', t('ai.status.fonts'), t('ai.status.fontsCount', { count: names.length, folder }))
    .replace('</span></li>', `${list}</span></li>`);
}

// ── Scaler endpoint ──
async function openScalerForm() {
  const form = $('scaler-form');
  form.hidden = false;
  $('scaler-result').hidden = true;
  try {
    const { scaler, pdfEngine } = await api('api/settings');
    for (const radio of document.querySelectorAll('input[name="pdf-engine"]')) radio.checked = radio.value === pdfEngine;
    $('scaler-endpoint').value = scaler.endpoint;
    $('scaler-user').value = scaler.user;
    $('scaler-password').value = '';
    $('scaler-password').placeholder = scaler.hasPassword ? t('ai.scaler.passwordKept') : '';
  } catch (err) {
    scalerResult(false, err.message);
  }
  $('scaler-endpoint').focus();
}

function scalerResult(ok, text) {
  const el = $('scaler-result');
  el.textContent = text;
  el.className = ok ? 'hint ok-text' : 'field-error';
  el.hidden = false;
}

function scalerValues() {
  return { endpoint: $('scaler-endpoint').value.trim(), user: $('scaler-user').value.trim(), password: $('scaler-password').value };
}

async function saveScaler(e) {
  e.preventDefault();
  const button = $('scaler-save');
  setBusy(button, true);
  try {
    const engine = (document.querySelector('input[name="pdf-engine"]:checked') || {}).value || 'designer';
    const { message } = await api('api/settings', { method: 'PUT', body: JSON.stringify({ pdfEngine: engine, scaler: scalerValues() }) });
    scalerResult(true, message);
    loadStatus();
    await loadStatus();
  } catch (err) {
    scalerResult(false, err.message);
  } finally {
    setBusy(button, false);
  }
}

async function testScaler() {
  const button = $('scaler-test');
  setBusy(button, true);
  try {
    const { message } = await api('api/settings/test', { method: 'POST', body: JSON.stringify(scalerValues()) });
    scalerResult(true, message);
  } catch (err) {
    scalerResult(false, err.message);
  } finally {
    setBusy(button, false);
  }
}

async function loadStatus() {
  const button = $('status-refresh');
  setBusy(button, true);
  try {
    status = await api('api/status');
  } catch (err) {
    status = { mcp: { ok: false, message: err.message }, icm: { ok: false }, claude: false, sampleDir: '', folder: $('folder').textContent, scalerEndpoint: '' };
  } finally {
    setBusy(button, false);
  }
  renderStatus();
}

function updateButtons() {
  const running = !!(current && current.job.status === 'running');
  const claude = !!(status && status.claude);
  $('propose').disabled = running || !claude;
  $('repropose').disabled = running || !claude;
  $('build').disabled = running || !(claude && status.mcp.ok && status.icm.ok);
  $('edit-apply').disabled = running || !claude;
  $('to-pdf').disabled = running;
  $('to-edit').disabled = running || !claude;
  renderStepper();
}

// ── Wizard ──
function showStep(n, scroll = true) {
  step = n;
  reached = Math.max(reached, n);
  [1, 2, 3].forEach(i => { $(`step-${i}`).hidden = i !== n; });
  renderBuildSetup();
  placeForm();
  renderStepper();
  if (scroll) document.querySelector('.wizard').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

// The data form lives in step 2; once the WFD is built it also shows in step 3, where new data produces new PDFs
function placeForm() {
  const body = $('form-body');
  const built = !!(lastDone && lastDone.type === 'done');
  $('pdf-data').hidden = !built;
  $('form-hint').hidden = step === 3;
  if (step === 3 && built) $('pdf-form-slot').appendChild(body);
  else $('step-2').insertBefore(body, $('step-2').querySelector('.build-setup'));
}

// Earlier steps can be revisited, except while Designer is building
function renderStepper() {
  const running = !!(current && current.job.status === 'running');
  document.querySelectorAll('#stepper li').forEach(li => {
    const n = Number(li.dataset.step);
    li.classList.toggle('active', n === step);
    li.classList.toggle('done', n < reached && n !== step);
    li.querySelector('button').disabled = n === step || n > reached || (running && n < 3) || (n === 3 && !current && !lastDone);
  });
}

// ── 1. Describe ──
async function propose(button) {
  const description = $('doc-description').value.trim();
  if (!description) return $('doc-description').focus();
  setBusy(button, true);
  showStep(2);
  $('form-loading').hidden = false;
  $('form-body').hidden = true;
  $('build').disabled = true;
  try {
    const answer = await api('api/sample', { method: 'POST', body: JSON.stringify({ description }) });
    formSpec = answer.form || null;
    // Cloud mode: the document belongs to a vertical whose base template is not committed yet
    if (answer.notice) alert(answer.notice);
    setSample(answer.sample);
    baseSample = structuredClone(answer.sample);
    await saveToLibrary(description, answer.sample, formSpec);
  } catch (err) {
    alert(err.message);
    if (!sample) showStep(1);
  } finally {
    $('form-loading').hidden = true;
    $('form-body').hidden = !sample;
    setBusy(button, false);
    updateButtons();
  }
}

// ── Library ──
// "Carta de bienvenida de un banco a un cliente nuevo, en español..." → "Carta de bienvenida de un banco a un cliente nuevo"
function titleOf(description) {
  const first = description.split(/[.\n]/)[0].split(',')[0].trim();
  return first.length > 80 ? `${first.slice(0, 77)}...` : first;
}

// A new form is a new entry; regenerating the same description replaces the data of the current one
async function saveToLibrary(description, data, form) {
  if (description !== libraryText) libraryId = null;
  libraryText = description;
  try {
    const body = JSON.stringify({ title: titleOf(description), description, sample: data, form });
    const { item } = libraryId
      ? await api(`api/library/${libraryId}`, { method: 'PUT', body })
      : await api('api/library', { method: 'POST', body });
    libraryId = item.id;
  } catch (err) {
    console.warn('Library:', err.message);
  }
  loadLibrary();
}

// Edits in step 2 are saved a moment after the last change; the data tried in step 3 is not
function scheduleSave() {
  if (!libraryId || step !== 2) return;
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => {
    api(`api/library/${libraryId}`, { method: 'PUT', body: JSON.stringify({ sample }) }).catch(() => {});
  }, 800);
}

const fmtDate = iso => new Date(iso).toLocaleString(currentLang, { dateStyle: 'medium', timeStyle: 'short' });

async function loadLibrary() {
  let items = [];
  try {
    ({ items } = await api('api/library'));
  } catch (_) { /* no library */ }
  $('library-box').hidden = !items.length;
  $('library').innerHTML = items.map(i => `<li class="library-item">
    <div class="library-info">
      <span class="library-name">${escapeHtml(i.title || t('ai.library.untitled'))}</span>
      <span class="library-meta">${escapeHtml(fmtDate(i.updated))}${i.wfd
        ? ` · <span class="wfd-badge">${escapeHtml(i.wfd.location)}</span>` : ` · ${escapeHtml(t('ai.library.noWfd'))}`}</span>
    </div>
    <div class="library-actions">
      <button type="button" class="btn btn-ghost btn-sm" data-delete="${escapeHtml(i.id)}"${i.wfd && !isCloud()
        ? ` data-wfd="${escapeHtml(i.wfd.location)}"` : ''}>${escapeHtml(t('ai.library.delete'))}</button>
      ${i.wfd ? `<button type="button" class="btn btn-secondary btn-sm" data-open="${escapeHtml(i.id)}" data-to="2">${escapeHtml(t('ai.library.edit'))}</button>` : ''}
      <button type="button" class="btn btn-primary btn-sm" data-open="${escapeHtml(i.id)}" data-to="${i.wfd ? 3 : 2}">${escapeHtml(t(i.wfd ? 'ai.library.pdf' : 'ai.library.open'))}</button>
    </div>
  </li>`).join('');
}

async function onLibraryClick(e) {
  const open = e.target.closest('[data-open]');
  const del = e.target.closest('[data-delete]');
  if (del) {
    // In Designer mode the WFD goes too (ICM keeps it as deleted, recoverable); if ICM refuses, the form alone can go
    const wfd = del.dataset.wfd;
    if (!confirm(wfd ? t('ai.library.deleteWfdConfirm', { location: wfd }) : t('ai.library.deleteConfirm'))) return;
    const id = del.dataset.delete;
    try {
      try {
        await api(`api/library/${id}`, { method: 'DELETE' });
      } catch (err) {
        if (!(err.data && err.data.wfd) || !confirm(t('ai.library.deleteKeep', { error: err.message }))) throw err;
        await api(`api/library/${id}?wfd=keep`, { method: 'DELETE' });
      }
      if (libraryId === id) libraryId = null;
    } catch (err) {
      alert(err.message);
    }
    return loadLibrary();
  }
  if (!open) return;
  if (current && current.job.status === 'running') return alert(t('ai.library.busy'));
  try {
    const { item } = await api(`api/library/${open.dataset.open}`);
    openFromLibrary(item, Number(open.dataset.to));
  } catch (err) {
    alert(err.message);
  }
}

// Step 2 to change the data and design it again; step 3 (when it has a WFD) to produce PDFs with it
function openFromLibrary(item, to) {
  if (current && current.source) current.source.close();
  current = null;
  libraryId = item.id;
  libraryText = item.description || '';
  $('doc-description').value = item.description || '';
  $('doc-name').value = '';
  formSpec = item.form || null;
  design = item.wfd ? item.wfd.location : null;
  designBuilt = item.wfd ? item.wfd.built : null;
  designUrl = item.wfd ? item.wfd.url || null : null;
  designVertical = item.wfd ? item.wfd.vertical || '' : '';
  newDesign = false;
  setSample(structuredClone(item.sample));
  baseSample = structuredClone(item.sample);
  lastDone = null;
  if (to === 3 && item.wfd) {
    showDesign(false);
  } else {
    $('result').hidden = true;
    reached = 2;
    showStep(2);
  }
}

// Step 3 for the WFD this form already has, without a build to show: PDFs with the form's data and, with edit,
// the "Edit the design" panel open. After a build of this session, its log stays
function showDesign(edit) {
  if (!design) return;
  const sameBuild = lastDone && lastDone.type === 'done' && lastDone.location === design && current;
  if (!sameBuild) {
    if (current && current.source) current.source.close();
    current = null;
    lastDone = { type: 'done', location: design, url: designUrl, vertical: designVertical, text: '', library: true };
    $('log').innerHTML = '';
    document.querySelector('.build-grid').hidden = true;
    $('build-hint').hidden = true;
    $('cancel').hidden = true;
    $('restart').hidden = false;
    $('build-meta').textContent = designBuilt ? t('ai.library.builtOn', { date: fmtDate(designBuilt) }) : '';
    renderResult();
  }
  baseSample = structuredClone(sample);
  renderEdit();
  openEdit(false);
  reached = 3;
  showStep(3);
  updateButtons();
  if (edit) openEdit(true);
}

// Step 2 of a form with a WFD offers that WFD (PDF or changes with AI); a new WFD only when the user asks for it
function renderBuildSetup() {
  const existing = !!design && !newDesign;
  $('existing-design').hidden = !existing;
  $('new-design-setup').hidden = existing;
  $('build').hidden = existing;
  $('to-pdf').hidden = !existing;
  $('to-edit').hidden = !existing;
  if (design) $('existing-design-title').textContent = t('ai.existing.title', { location: design });
  // Cloud mode: the template in Content Author (its draft, or its preview once committed)
  const link = $('existing-design-link');
  const href = templateUrl(design, designUrl);
  link.hidden = !(existing && isCloud() && href);
  if (href) link.href = href;
}

// ── 2. Data form ──
// The form is drawn from the sample JSON: objects become groups, arrays of objects become tables (or cards when
// their rows nest objects), and values become inputs of their type. Editing it keeps the JSON view in sync.
function setSample(value) {
  sample = value;
  $('sample-error').hidden = true;
  renderForm();
  syncJson();
}

function syncJson() {
  $('sample').value = JSON.stringify(sample, null, 2);
}

// "nombreCompleto" / "fecha_inicio" → "Nombre completo" / "Fecha inicio"
function humanize(key) {
  const words = String(key).replace(/([a-z0-9])([A-Z])/g, '$1 $2').replace(/[_-]+/g, ' ').trim().toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

const isObject = v => v !== null && typeof v === 'object' && !Array.isArray(v);
const pathAttr = path => escapeHtml(JSON.stringify(path));

function getAt(path) {
  return path.reduce((node, key) => node[key], sample);
}

function setAt(path, value) {
  const parent = getAt(path.slice(0, -1));
  parent[path[path.length - 1]] = value;
}

// A new row is a copy of the last one with its values emptied
function blank(value) {
  if (Array.isArray(value)) return [];
  if (isObject(value)) return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, blank(v)]));
  if (typeof value === 'number') return 0;
  if (typeof value === 'boolean') return false;
  return '';
}

// ── Field types ──
// Claude describes the form next to the data (form.fields by path, form.sections by top-level key); a field it does
// not describe, or a form saved before that existed, gets its type from its name and value.
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const DATETIME_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/;
const NUMERIC = ['number', 'integer', 'currency', 'percent'];

// ["movimientos", 0, "monto"] → "movimientos[].monto"
const fieldPattern = path => path.map(k => (typeof k === 'number' ? '[]' : k)).join('.').replace(/\.\[\]/g, '[]');
const lastKey = path => [...path].reverse().find(k => typeof k === 'string') ?? '';

function inferType(key, value) {
  const k = String(key).normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase();
  if (typeof value === 'boolean') return 'boolean';
  if (typeof value === 'number') {
    if (/porcentaje|percent|tasa|rate|interes|descuento|discount/.test(k)) return 'percent';
    if (/monto|importe|total|saldo|precio|pago|cargo|abono|amount|price|balance|valor|costo|cost|subtotal|iva|impuesto|tax|fee|comision|deuda|limite|limit|credito|credit|cuota|prima|mensualidad|adeudo/.test(k)) return 'currency';
    return Number.isInteger(value) ? 'integer' : 'number';
  }
  const v = String(value ?? '');
  if (DATE_RE.test(v)) return 'date';
  if (DATETIME_RE.test(v)) return 'datetime';
  if (/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v) || /email|correo/.test(k)) return 'email';
  if (/telefono|phone|celular|movil|mobile|^tel/.test(k)) return 'tel';
  return v.length > 70 ? 'longtext' : 'text';
}

// { type, label, options } of a value; a declared type the value does not fit gives way to the inferred one
function fieldSpec(path, value) {
  const given = ((formSpec || {}).fields || {})[fieldPattern(path)] || {};
  const inferred = inferType(lastKey(path), value);
  let type = given.type || inferred;
  const empty = value === '' || value === null;
  if (NUMERIC.includes(type) && typeof value !== 'number') type = inferred;
  if (type === 'boolean' && typeof value !== 'boolean') type = inferred;
  if (type === 'date' && !empty && !DATE_RE.test(String(value))) type = 'text';
  if (type === 'datetime' && !empty && !DATETIME_RE.test(String(value))) type = 'text';
  if (type === 'select' && !Array.isArray(given.options)) type = 'text';
  if (typeof value === 'number' && !NUMERIC.includes(type)) type = Number.isInteger(value) ? 'integer' : 'number';
  return { type, label: given.label, options: given.options || [] };
}

function currencyParts() {
  const code = String((formSpec || {}).currency || '').toUpperCase();
  if (!/^[A-Z]{3}$/.test(code)) return { symbol: '$', code: '' };
  try {
    const parts = new Intl.NumberFormat(currentLang, { style: 'currency', currency: code, currencyDisplay: 'narrowSymbol' }).formatToParts(0);
    return { symbol: parts.find(p => p.type === 'currency').value, code };
  } catch (_) {
    return { symbol: '$', code };
  }
}

const affix = (input, before, after) => `<div class="affix">${before ? `<span class="affix-text">${escapeHtml(before)}</span>` : ''}${
  input}${after ? `<span class="affix-text">${escapeHtml(after)}</span>` : ''}</div>`;

function inputHtml(value, path, label, spec = fieldSpec(path, value)) {
  const attrs = `data-path="${pathAttr(path)}" aria-label="${escapeHtml(spec.label || label)}"`;
  const text = escapeHtml(value ?? '');
  switch (spec.type) {
    case 'boolean':
      return `<input type="checkbox" ${attrs} data-type="boolean"${value ? ' checked' : ''}>`;
    case 'currency': {
      const { symbol, code } = currencyParts();
      return affix(`<input type="number" step="0.01" inputmode="decimal" ${attrs} data-type="number" value="${text}">`, symbol, code);
    }
    case 'percent':
      return affix(`<input type="number" step="any" inputmode="decimal" ${attrs} data-type="number" value="${text}">`, '', '%');
    case 'integer':
      return `<input type="number" step="1" inputmode="numeric" ${attrs} data-type="number" value="${text}">`;
    case 'number':
      return `<input type="number" step="any" inputmode="decimal" ${attrs} data-type="number" value="${text}">`;
    case 'date':
      return `<input type="date" ${attrs} data-type="string" value="${text}">`;
    case 'datetime':
      return `<input type="datetime-local" ${attrs} data-type="string" value="${escapeHtml(String(value ?? '').slice(0, 16))}">`;
    case 'email':
      return `<input type="email" ${attrs} data-type="string" value="${text}">`;
    case 'tel':
      return `<input type="tel" ${attrs} data-type="string" value="${text}">`;
    case 'select': {
      const options = [...new Set([...spec.options.map(String), ...(value ? [String(value)] : [])])];
      return `<select ${attrs} data-type="string">${options.map(o =>
        `<option value="${escapeHtml(o)}"${o === String(value ?? '') ? ' selected' : ''}>${escapeHtml(o)}</option>`).join('')}</select>`;
    }
    case 'longtext':
      return `<textarea rows="3" ${attrs} data-type="string">${text}</textarea>`;
    default:
      return `<input type="text" ${attrs} data-type="string" value="${text}">`;
  }
}

function fieldHtml(value, path, label) {
  const spec = fieldSpec(path, value);
  const wide = spec.type === 'longtext' ? ' wide' : '';
  const check = spec.type === 'boolean' ? ' check-field' : '';
  const name = spec.label || label;
  return `<label class="form-field${wide}${check}"><span class="label">${escapeHtml(name)}</span>${inputHtml(value, path, name, spec)}</label>`;
}

function objectHtml(obj, path) {
  const fields = [];
  const groups = [];
  for (const [key, value] of Object.entries(obj)) {
    const label = humanize(key);
    if (isObject(value)) groups.push(groupHtml(label, objectHtml(value, [...path, key])));
    else if (Array.isArray(value)) groups.push(groupHtml(label, ...arrayParts(value, [...path, key], label)));
    else fields.push(fieldHtml(value, [...path, key], label));
  }
  return (fields.length ? `<div class="form-grid">${fields.join('')}</div>` : '') + groups.join('');
}

function groupHtml(label, body, extra = '') {
  return `<fieldset class="form-group"><legend>${escapeHtml(label)}${extra}</legend>${body}</fieldset>`;
}

// [body, count badge] of an array: a table when its rows are flat, a list of values, or one card per row
function arrayParts(list, path, label) {
  const add = `<button type="button" class="btn btn-ghost btn-sm" data-add="${pathAttr(path)}">${escapeHtml(t('ai.form.add'))}</button>`;
  const remove = i => `<button type="button" class="btn btn-ghost btn-sm row-remove" data-remove="${pathAttr([...path, i])}"
    title="${escapeHtml(t('ai.form.remove'))}" aria-label="${escapeHtml(t('ai.form.remove'))}">✕</button>`;
  const count = ` <span class="count">${list.length}</span>`;
  if (!list.length) return [`<p class="hint">${escapeHtml(t('ai.form.empty'))}</p>`, count];

  const flat = list.every(row => isObject(row) && Object.values(row).every(v => !isObject(v) && !Array.isArray(v)));
  if (flat) {
    const keys = [...new Set(list.flatMap(row => Object.keys(row)))];
    const specs = keys.map(k => fieldSpec([...path, 0, k], list.find(row => k in row)[k]));
    const head = keys.map((k, c) => `<th class="${NUMERIC.includes(specs[c].type) ? 'num' : ''}">${
      escapeHtml(specs[c].label || humanize(k))}</th>`).join('');
    const rows = list.map((row, i) => `<tr>${keys.map(k =>
      `<td>${inputHtml(row[k] ?? '', [...path, i, k], humanize(k))}</td>`).join('')}<td class="row-actions">${remove(i)}</td></tr>`).join('');
    return [`<div class="table-wrap"><table class="form-table"><thead><tr>${head}<th></th></tr></thead>
      <tbody>${rows}</tbody></table></div><div class="group-actions">${add}</div>`, count];
  }
  if (list.every(v => !isObject(v) && !Array.isArray(v))) {
    const items = list.map((v, i) => `<div class="list-item">${inputHtml(v, [...path, i], `${label} ${i + 1}`)}${remove(i)}</div>`).join('');
    return [`<div class="form-list">${items}</div><div class="group-actions">${add}</div>`, count];
  }
  const cards = list.map((row, i) => `<div class="form-card"><div class="form-card-head"><span>${escapeHtml(
    t('ai.form.item', { label, n: i + 1 }))}</span>${remove(i)}</div>${isObject(row)
    ? objectHtml(row, [...path, i]) : fieldHtml(row, [...path, i], label)}</div>`).join('');
  return [cards + `<div class="group-actions">${add}</div>`, count];
}

// An emoji for a section Claude did not describe, from its name
const SECTION_ICONS = [
  [/client|customer|titular|asegurad|paciente|benefici|destinat|recipient|usuario|user|persona/, '👤'],
  [/direcc|domicil|address|endereco/, '📍'],
  [/empresa|company|emisor|compania|organiza|negocio|business|remitente|sender/, '🏢'],
  [/cuenta|account|banco|bank|tarjeta|card/, '🏦'],
  [/pago|payment|factura|invoice|cobro|recibo/, '💳'],
  [/movim|transac|concept|linea|items|producto|detalle|cargos|line/, '🧾'],
  [/poliza|seguro|policy|cobertura|coverage|insurance/, '🛡️'],
  [/contact|telefono|phone/, '☎️'],
  [/fecha|periodo|period|date|vigencia/, '📅'],
  [/resumen|summary|totales|totals/, '📊']
];
function sectionIcon(key, fallback) {
  const k = String(key).normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase();
  return (SECTION_ICONS.find(([re]) => re.test(k)) || [, fallback])[1];
}

// The top level of the data as cards: plain values in a general card, then one card per object or array, each with
// one of the environment's colors in turn
function renderForm() {
  if (!sample) return void ($('data-form').innerHTML = '');
  const sections = (formSpec || {}).sections || {};
  const cards = [];
  const card = (key, fallbackLabel, fallbackIcon, body, extra = '', wide = false) => {
    const meta = sections[key] || {};
    cards.push(`<section class="form-section accent-${cards.length % 3}${wide ? ' wide' : ''}">
      <header class="form-section-head"><span class="form-section-icon" aria-hidden="true">${escapeHtml(meta.icon || fallbackIcon)}</span>
        <h3>${escapeHtml(meta.label || fallbackLabel)}</h3>${extra}</header>
      <div class="form-section-body">${body}</div></section>`);
  };
  const plain = Object.entries(sample).filter(([, v]) => !isObject(v) && !Array.isArray(v));
  if (plain.length) {
    card('_general', t('ai.form.general'), '📝', `<div class="form-grid">${plain.map(([k, v]) => fieldHtml(v, [k], humanize(k))).join('')}</div>`);
  }
  for (const [key, value] of Object.entries(sample)) {
    if (isObject(value)) card(key, humanize(key), sectionIcon(key, '📁'), objectHtml(value, [key]));
    else if (Array.isArray(value)) {
      const [body, count] = arrayParts(value, [key], humanize(key));
      card(key, humanize(key), sectionIcon(key, '📋'), body, count, true);
    }
  }
  $('data-form').innerHTML = cards.join('');
}

function onFormInput(e) {
  const el = e.target;
  if (!el.dataset.path) return;
  const path = JSON.parse(el.dataset.path);
  let value = el.value;
  if (el.dataset.type === 'boolean') value = el.checked;
  else if (el.dataset.type === 'number') value = el.value === '' ? 0 : Number(el.value);
  setAt(path, value);
  syncJson();
  scheduleSave();
}

function onFormClick(e) {
  const add = e.target.closest('[data-add]');
  const remove = e.target.closest('[data-remove]');
  if (add) {
    const list = getAt(JSON.parse(add.dataset.add));
    list.push(list.length ? blank(list[list.length - 1]) : '');
  } else if (remove) {
    const path = JSON.parse(remove.dataset.remove);
    getAt(path.slice(0, -1)).splice(path[path.length - 1], 1);
  } else {
    return;
  }
  renderForm();
  syncJson();
  scheduleSave();
}

// Edits made in the JSON view redraw the form once the JSON is valid
function onJsonInput() {
  try {
    const value = JSON.parse($('sample').value);
    if (!isObject(value)) throw new Error(t('ai.sample.notObject'));
    sample = value;
    $('sample-error').hidden = true;
    renderForm();
    scheduleSave();
  } catch (err) {
    $('sample-error').textContent = t('ai.sample.invalid', { detail: err.message });
    $('sample-error').hidden = false;
  }
}

// ── 3. Build ──
async function build() {
  const name = $('doc-name').value.trim();
  if (!name) {
    $('doc-name').focus();
    return;
  }
  if (!$('sample-error').hidden || !sample) {
    $('json-view').open = true;
    return;
  }
  const button = $('build');
  setBusy(button, true);
  try {
    // Designer may have been closed since the last check
    await loadStatus();
    if (!(status.mcp.ok && status.icm.ok)) {
      const reminder = $('designer-reminder');
      reminder.classList.remove('attention');
      void reminder.offsetWidth;
      reminder.classList.add('attention');
      reminder.scrollIntoView({ behavior: 'smooth', block: 'center' });
      return;
    }
    clearTimeout(saveTimer);
    if (libraryId) await api(`api/library/${libraryId}`, { method: 'PUT', body: JSON.stringify({ sample }) }).catch(() => {});
    baseSample = structuredClone(sample);
    const { job } = await api('api/build', {
      method: 'POST', body: JSON.stringify({ name, description: $('doc-description').value.trim(), sample, form: formSpec, libraryId })
    });
    follow(job);
  } catch (err) {
    alert(err.message);
  } finally {
    setBusy(button, false);
    updateButtons();
  }
}

const fmtTime = ms => {
  const s = Math.max(0, Math.round(ms / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
};

function logLine(cls, time, html) {
  const log = $('log');
  const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  log.insertAdjacentHTML('beforeend', `<div class="log-line ${cls}"><time>${time}</time><span>${html}</span></div>`);
  if (atBottom) log.scrollTop = log.scrollHeight;
}

function follow(job) {
  if (current && current.source) current.source.close();
  if (current && current.timer) clearInterval(current.timer);
  current = { job, calls: 0, lastT: 0 };
  lastDone = null;
  $('log').innerHTML = '';
  $('preview').hidden = true;
  document.querySelector('.build-grid').hidden = false;
  document.querySelector('.build-grid').classList.remove('with-preview');
  $('result').hidden = true;
  $('cancel').hidden = false;
  $('restart').hidden = true;
  $('build-hint').hidden = false;
  renderEdit();
  showStep(3);
  updateMeta();
  current.timer = setInterval(updateMeta, 1000);
  updateButtons();

  const source = new EventSource(`api/jobs/${encodeURIComponent(job.id)}/events`);
  current.source = source;
  source.onmessage = e => onEvent(JSON.parse(e.data));
  source.onerror = () => {
    // The stream ends after done/failed; otherwise the browser reconnects and the server replays every event
    if (current && current.job.status !== 'running') source.close();
    else { source.close(); setTimeout(() => current && current.job.id === job.id && follow(job), 2000); }
  };
}

function updateMeta() {
  if (!current) return;
  const running = current.job.status === 'running';
  const elapsed = running ? Date.now() - current.job.started : current.lastT;
  $('build-meta').textContent = t('ai.build.meta', { time: fmtTime(elapsed), calls: current.calls,
    name: isCloud() ? current.job.name : `${current.job.name}.wfd` });
}

function onEvent(e) {
  if (!current) return;
  const time = e.t !== undefined ? fmtTime(e.t) : '';
  if (e.t !== undefined) current.lastT = e.t;
  switch (e.type) {
    case 'tool':
      current.calls++;
      logLine('', time, `<code>${escapeHtml(e.name)}</code>`);
      break;
    case 'error':
      logLine('err', '', `✕ <code>${escapeHtml(e.name)}</code> ${escapeHtml(e.text)}`);
      break;
    case 'text':
      logLine('msg', '', escapeHtml(e.text));
      break;
    case 'checkin':
      logLine('msg', time, escapeHtml(t(current.job.edit ? 'ai.log.checkinEdit' : 'ai.log.checkin')));
      break;
    case 'fields':
      logLine('msg', '', escapeHtml(t('ai.edit.fieldsAdded', { fields: e.fields.join(', ') })));
      break;
    case 'validating':
      logLine('msg', time, escapeHtml(t('ai.log.validating')));
      break;
    case 'validation':
      logLine(e.errors ? 'err' : 'msg', time, escapeHtml(validationText(e)));
      (e.findings || []).forEach(f => logLine(f.severity === 'error' ? 'err' : 'msg', '',
        `${f.severity === 'error' ? '✕' : '⚠'} ${f.module ? `<code>${escapeHtml(f.module)}</code> ` : ''}${escapeHtml(f.text)}`));
      break;
    case 'image':
      $('preview-img').src = e.src;
      $('preview').hidden = false;
      document.querySelector('.build-grid').classList.add('with-preview');
      break;
    case 'done':
    case 'failed':
      current.job.status = e.type === 'done' ? 'done' : 'failed';
      if (e.seconds) current.lastT = e.seconds * 1000;
      lastDone = e;
      if (e.type === 'done') {
        design = e.location;
        designUrl = e.url || null;
        designVertical = e.vertical || '';
        designBuilt = new Date().toISOString();
        newDesign = false;
      }
      finish();
      break;
  }
  updateMeta();
}

// One line for the Studio's dry run of the WFD (validate_workflow) before the check-in
function validationText(v) {
  if (v.errors) return t('ai.validation.errors', { errors: v.errors, warnings: v.warnings || 0 });
  if (v.warnings) return t('ai.validation.warnings', { warnings: v.warnings });
  return t('ai.validation.ok');
}

function finish() {
  clearInterval(current.timer);
  if (current.source) current.source.close();
  $('cancel').hidden = true;
  $('restart').hidden = false;
  $('build-hint').hidden = true;
  renderResult();
  renderEdit();
  placeForm();
  updateMeta();
  updateButtons();
  loadLibrary();
}

// The agent's summary is Markdown: paragraphs, **bold**, `code` and "- " lists are enough
function markdown(text) {
  const inline = s => escapeHtml(s).replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/`([^`]+)`/g, '<code>$1</code>');
  const out = [];
  let list = false;
  for (const raw of String(text).split('\n')) {
    const line = raw.trim();
    const item = line.match(/^[-*]\s+(.*)/);
    if (item) {
      if (!list) { out.push('<ul>'); list = true; }
      out.push(`<li>${inline(item[1])}</li>`);
      continue;
    }
    if (list) { out.push('</ul>'); list = false; }
    if (line) out.push(`<p>${inline(line.replace(/^#+\s*/, ''))}</p>`);
  }
  if (list) out.push('</ul>');
  return out.join('');
}

function renderResult() {
  const box = $('result');
  if (!lastDone) return;
  box.hidden = false;
  if (lastDone.type === 'failed') {
    box.className = 'result fail';
    box.innerHTML = `<h3>${escapeHtml(t(lastDone.edit ? 'ai.result.editFailed' : 'ai.result.failed'))}</h3><p>${escapeHtml(lastDone.error)}</p>`;
    return;
  }
  box.className = 'result ok';
  if (isCloud()) {
    const href = templateUrl(lastDone.location, lastDone.url);
    const link = href ? `<p><a class="btn btn-primary" href="${escapeHtml(href)}" target="_blank" rel="noopener">${
      escapeHtml(t('ai.cloud.open'))}</a></p>` : '';
    const title = lastDone.library ? t('ai.cloud.design', { location: lastDone.location })
      : t(lastDone.edit ? 'ai.cloud.edited' : 'ai.cloud.done', { location: lastDone.location });
    box.innerHTML = `<h3>${escapeHtml(title)}</h3>
      <div class="checkin">${t('ai.cloud.draft', { vertical: escapeHtml(lastDone.vertical || '') })}</div>${link}`;
    return;
  }
  if (lastDone.library) {
    box.innerHTML = `<h3>${escapeHtml(t('ai.library.design', { location: lastDone.location }))}</h3>
      <p class="summary">${escapeHtml(t('ai.library.designHint'))}</p>`;
    return;
  }
  box.innerHTML = `
    <h3>${escapeHtml(t(lastDone.edit ? 'ai.result.edited' : 'ai.result.done', { location: lastDone.location }))}</h3>
    <div class="checkin">${t(lastDone.edit ? 'ai.result.checkinEdit' : 'ai.result.checkin',
      { location: escapeHtml(lastDone.location), version: escapeHtml(lastDone.version ?? '—') })}</div>${validationNote(lastDone.validation)}
    <div class="summary">${markdown(lastDone.text)}</div>`;
}

// Under the check-in: what the dry run found (nothing when it was clean or could not run)
function validationNote(v) {
  if (!v || (!v.errors && !v.warnings)) return '';
  const items = (v.findings || []).map(f => `<li>${f.module ? `<code>${escapeHtml(f.module)}</code> ` : ''}${escapeHtml(f.text)}</li>`).join('');
  return `<div class="validation ${v.errors ? 'has-errors' : ''}"><strong>${escapeHtml(validationText(v))}</strong>` +
    `${v.errors ? `<p>${escapeHtml(t('ai.validation.errorsHint'))}</p>` : ''}${items ? `<ul>${items}</ul>` : ''}</div>`;
}

// ── Edit the design ──
// The server checks the WFD out in ICM before Claude edits it and checks it in afterwards
function renderEdit() {
  const running = !!(current && current.job.status === 'running');
  $('edit-design').hidden = !design || running;
}

function openEdit(open) {
  $('edit-form').hidden = !open;
  $('edit-open').hidden = open;
  if (!open) return;
  updateButtons();
  $('edit-form').scrollIntoView({ behavior: 'smooth', block: 'center' });
  $('edit-changes').focus({ preventScroll: true });
}

async function applyEdit(e) {
  e.preventDefault();
  const changes = $('edit-changes').value.trim();
  if (!changes) return $('edit-changes').focus();
  if (!design || !sample) return;
  const button = $('edit-apply');
  setBusy(button, true);
  try {
    await loadStatus();
    if (!(status.mcp.ok && status.icm.ok)) return alert(t(isCloud() ? 'ai.cloud.down' : 'ai.edit.designerDown'));
    clearTimeout(saveTimer);
    if (libraryId) await api(`api/library/${libraryId}`, { method: 'PUT', body: JSON.stringify({ sample }) }).catch(() => {});
    baseSample = structuredClone(sample);
    // Claude first adds to the form the fields the change needs (this takes a moment), then edits the WFD
    $('edit-status').hidden = false;
    const answer = await api('api/edit', {
      method: 'POST',
      body: JSON.stringify({ location: design, changes, description: $('doc-description').value.trim(), sample, form: formSpec, libraryId })
    });
    if (answer.sample) {
      formSpec = answer.form || formSpec;
      setSample(answer.sample);
      baseSample = structuredClone(answer.sample);
    }
    const { job } = answer;
    $('edit-changes').value = '';
    openEdit(false);
    follow(job);
  } catch (err) {
    alert(err.message);
  } finally {
    $('edit-status').hidden = true;
    button.classList.remove('busy');
    updateButtons();
  }
}

// The PDF comes from Designer (or the Scaler endpoint, as set in the connections) with the data of the form, as
// edited; the WFD must be checked in to ICM first
async function generatePdf(button) {
  const error = $('pdf-error');
  error.hidden = true;
  if (!$('sample-error').hidden) {
    $('json-view').open = true;
    return;
  }
  const data = sample;
  setBusy(button, true);
  // Opened right away so the browser doesn't block it as a pop-up
  const win = window.open('', '_blank');
  try {
    const res = await fetch('api/pdf', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ location: lastDone.location, data, vertical: (formSpec && formSpec.vertical) || designVertical })
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || res.statusText);
    const url = URL.createObjectURL(await res.blob());
    if (win) win.location = url; else window.open(url, '_blank');
  } catch (err) {
    if (win) win.close();
    error.textContent = err.message;
    error.hidden = false;
  } finally {
    setBusy(button, false);
  }
}

async function cancel(button) {
  if (!current || !confirm(t('ai.build.cancelConfirm'))) return;
  setBusy(button, true);
  try {
    await api(`api/jobs/${encodeURIComponent(current.job.id)}/cancel`, { method: 'POST' });
  } catch (err) {
    alert(err.message);
  } finally {
    setBusy(button, false);
  }
}

function restart() {
  if (current && current.source) current.source.close();
  current = null;
  lastDone = null;
  sample = null;
  baseSample = null;
  formSpec = null;
  design = null;
  designBuilt = null;
  designUrl = null;
  newDesign = false;
  openEdit(false);
  libraryId = null;
  libraryText = '';
  reached = 1;
  $('doc-name').value = '';
  $('doc-description').value = '';
  $('data-form').innerHTML = '';
  $('sample').value = '';
  $('json-view').open = false;
  showStep(1);
  $('doc-description').focus();
  loadStatus();
  loadLibrary();
}

// ── Language ──
function renderLangSelect() {
  const slot = $('lang-slot');
  slot.innerHTML = langSelectHtml('lang-select');
  applyI18n(slot);
  $('back-to-portal').href = `../?lang=${encodeURIComponent(currentLang)}`;
}

window.addEventListener('studio:languagechange', () => {
  renderLangSelect();
  renderStatus();
  renderForm();
  renderResult();
  renderEdit();
  renderBuildSetup();
  updateMeta();
  loadLibrary();
});

document.addEventListener('DOMContentLoaded', async () => {
  renderLangSelect();
  $('status-refresh').onclick = loadStatus;
  $('status-pill').onclick = openStatus;
  $('status-close').onclick = () => $('status-drawer').close();
  // A click on the backdrop (outside the panel) closes it
  $('status-drawer').addEventListener('click', e => { if (e.target === e.currentTarget) e.currentTarget.close(); });
  $('propose').onclick = () => propose($('propose'));
  $('repropose').onclick = () => propose($('repropose'));
  $('back-1').onclick = () => showStep(1);
  $('build').onclick = build;
  $('cancel').onclick = () => cancel($('cancel'));
  $('restart').onclick = restart;
  $('pdf').onclick = () => generatePdf($('pdf'));
  $('pdf-reset').onclick = () => baseSample && setSample(structuredClone(baseSample));
  // The WFD name is lowercase without spaces or accents (see NEW_NAME_RE in router.js)
  $('doc-name').addEventListener('input', e => {
    const el = e.target;
    const clean = el.value.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/\s+/g, '-').replace(/[^a-z0-9_-]/g, '');
    if (clean !== el.value) el.value = clean;
  });
  $('to-pdf').onclick = () => showDesign(false);
  $('to-edit').onclick = () => showDesign(true);
  $('new-design').onclick = () => {
    newDesign = true;
    renderBuildSetup();
    $('doc-name').focus();
  };
  $('edit-open').onclick = () => openEdit(true);
  $('edit-cancel').onclick = () => openEdit(false);
  $('edit-form').addEventListener('submit', applyEdit);
  $('library').addEventListener('click', onLibraryClick);
  $('scaler-form').addEventListener('submit', saveScaler);
  $('scaler-test').onclick = testScaler;
  $('scaler-cancel').onclick = () => { $('scaler-form').hidden = true; };
  $('designer-recheck').onclick = async () => {
    setBusy($('designer-recheck'), true);
    await loadStatus();
    setBusy($('designer-recheck'), false);
  };
  $('data-form').addEventListener('input', onFormInput);
  $('data-form').addEventListener('click', onFormClick);
  $('sample').addEventListener('input', onJsonInput);
  document.querySelectorAll('#stepper li').forEach(li => {
    li.querySelector('button').onclick = () => showStep(Number(li.dataset.step));
  });
  $('example').onclick = () => {
    $('doc-name').value = t('ai.example.name');
    $('doc-description').value = t('ai.example.description');
  };
  showStep(1, false);
  loadLibrary();
  await loadStatus();
  // A build started earlier (or from another tab) is still followed, with its data in step 2
  try {
    const { job } = await api('api/jobs/current');
    if (job) {
      $('doc-name').value = job.name;
      if (job.edit) design = job.location;
      if (job.libraryId) {
        try { formSpec = (await api(`api/library/${job.libraryId}`)).item.form || null; } catch (_) { /* deleted form */ }
      }
      if (job.sample) {
        setSample(structuredClone(job.sample));
        baseSample = structuredClone(job.sample);
      }
      libraryId = job.libraryId || null;
      reached = 2;
      follow(job);
    }
  } catch (_) { /* no build */ }
});
