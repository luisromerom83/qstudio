const express = require('express');
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { McpClient } = require('./lib/mcp-client');
const { runClaudeAgent, askClaude } = require('./lib/claude-agent');
const { SYSTEM_PROMPT, buildTask, EDIT_SYSTEM_PROMPT, editTask, SAMPLE_PROMPT, SAMPLE_UPDATE_PROMPT, parseSample } = require('./lib/prompts');
const icm = require('./lib/icm');
const production = require('./lib/production');
const cloudMode = require('./lib/cloud-mode');
const cloud = require('./lib/cloud');

/**
 * AI document wizard
 * ------------------
 * The user describes a communication, Claude proposes its sample data and then builds the workflow in Inspire
 * Designer through Designer's MCP server: a new document saved to the shared folder (as Designer sees it) and then
 * checked in to the ICM folder by the Studio. To change it, the Studio opens and checks out the ICM file, the agent
 * edits it, and the Studio checks it in again (lib/icm.js). Nothing is left for the user to do in Designer.
 *
 * Designer runs outside Docker (on the host, in WinApps or another VM). The sample JSON goes to the environment's
 * shared folder (mounted here at AI_SHARED_DIR) so Designer can read it and render pages: AI_DESIGNER_SHARED_DIR is
 * that folder as Designer sees it, by default its host path (AI_SHARED_HOST_DIR, Designer on the host).
 * Claude signs in with AI_CLAUDE_TOKEN (`claude setup-token`); AI_CLAUDE_LOGIN=cli uses the CLI's own login instead,
 * for running this server outside Docker.
 *
 *   GET  api/status              Designer, ICM session and Claude: { ready, mcp, icm, claude, folder, sampleDir }
 *   POST api/sample              { description } -> { sample, form } (form: sections and field types, or null)
 *   POST api/build               { name, description, sample } -> { job }; one build at a time (one Designer)
 *   POST api/edit                { location, changes, description, sample, form } -> { job, sample, form, added }:
 *                                changes a WFD built before: check out, edit, check in.
 *                                Fields the change needs are added to the sample (and form) first
 *   GET  api/jobs/current        the last build, or null
 *   GET  api/jobs/:id/events     server-sent events: tool, error, text, image, usage, done, failed
 *   POST api/jobs/:id/cancel
 *   GET  api/cloud/connect       cloud mode: signs in to Quadient Cloud again (pop-up) when the session can no longer
 *   GET  api/cloud/callback      be renewed; the callback keeps the new session
 *   POST api/pdf                 { location, data, vertical? } -> the PDF of the WFD in ICM, produced by Designer
 *                                (production_run_job, the default) or by the Scaler endpoint (pdfEngine "scaler");
 *                                in cloud mode from Generate (the template's Production version)
 *   GET  api/settings            { pdfEngine, scaler: { endpoint, user, hasPassword } }
 *   PUT  api/settings            { pdfEngine?, scaler?: { endpoint, user, password, clearPassword } }; the Scaler
 *                                endpoint stays configured whatever produces the PDF (it will also send emails)
 *   POST api/settings/test       { endpoint, user, password } -> posts { test: true } and expects { status: "ok" }
 *   GET  api/library             the saved forms of the current mode (designer or cloud), newest first, without data
 *   GET  api/library/:id         one form: { id, title, description, sample, form, wfd, created, updated }
 *   POST api/library             { title, description, sample, form } -> the new form
 *   PUT  api/library/:id         { title, description, sample, form } -> the form
 *   DELETE api/library/:id       also deletes its WFD from ICM (soft delete, recoverable) unless ?wfd=keep or another
 *                                form uses it; 409 { error, wfd } when ICM refuses, so the page can keep the WFD
 *
 * The Scaler endpoint and the library live in AI_DATA_DIR (a volume of the environment, kept across restarts).
 *
 * AI_MODE=cloud builds Content Author templates in Quadient Cloud instead (lib/cloud-mode.js): the same endpoints,
 * with a vertical's base template and data definition in place of Designer and a free-form sample; no PDF.
 */
const router = express.Router();
router.use(express.json({ limit: '1mb' }));

const SAMPLE_SUBDIR = 'ai';
const NAME_RE = /^[A-Za-z0-9][A-Za-z0-9 _-]{0,79}$/;
// A new WFD gets a lowercase name without spaces: after a Save As to an ICM name with capitals, Designer's MCP server no
// longer finds the open document and ICM later refuses to check it out ("cache conflict")
const NEW_NAME_RE = /^[a-z0-9][a-z0-9_-]{0,79}$/;
const wfdName = value => String(value || '').trim().replace(/\.wfd$/i, '').normalize('NFD').replace(/[\u0300-\u036f]/g, '')
  .toLowerCase().replace(/\s+/g, '-');
const ID_RE = /^[a-f0-9-]{36}$/;
const DATA_DIR = (process.env.AI_DATA_DIR || '/app/data/ai-designer').trim();
const SETTINGS_FILE = path.join(DATA_DIR, 'settings.json');
const LIBRARY_DIR = path.join(DATA_DIR, 'library');

function readJson(file) {
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch (_) {
    return null;
  }
}

// Written to a temporary file and renamed, so a crash never leaves half a file
function writeJson(file, value) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const tmp = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(value, null, 2));
  fs.renameSync(tmp, file);
}

function scalerSettings() {
  const scaler = (readJson(SETTINGS_FILE) || {}).scaler || {};
  return { endpoint: String(scaler.endpoint || ''), user: String(scaler.user || ''), password: String(scaler.password || '') };
}

// What produces the PDF of a WFD: Designer through its MCP server (no setup), or the Scaler endpoint
const PDF_ENGINES = ['designer', 'scaler'];
function pdfEngine() {
  const engine = (readJson(SETTINGS_FILE) || {}).pdfEngine;
  return PDF_ENGINES.includes(engine) ? engine : 'designer';
}

function config() {
  const env = process.env;
  const hostDir = (env.AI_SHARED_HOST_DIR || '').trim();
  return {
    mcpUrl: (env.AI_MCP_URL || '').trim(),
    mcpToken: env.AI_MCP_TOKEN || '',
    folder: ((env.AI_ICM_FOLDER || 'icm://ai/').trim().replace(/\/*$/, '/')),
    claudeToken: env.AI_CLAUDE_TOKEN || '',
    claudeReady: !!env.AI_CLAUDE_TOKEN || env.AI_CLAUDE_LOGIN === 'cli',
    claudeModel: (env.AI_CLAUDE_MODEL || 'sonnet').trim(),
    mode: (env.AI_MODE || 'designer').trim() === 'cloud' ? 'cloud' : 'designer',
    sharedDir: (env.AI_SHARED_DIR || '/sharedfolder').trim(),
    designerDir: ((env.AI_DESIGNER_SHARED_DIR || '').trim() || hostDir).replace(/[\\/]+$/, '')
  };
}

// Where the sample JSON goes: { file (in this container), designerFile } or null when Designer cannot read it
function samplePaths(name) {
  const c = config();
  if (!c.designerDir || !fs.existsSync(c.sharedDir)) return null;
  const sep = c.designerDir.includes('\\') ? '\\' : '/';
  return {
    file: path.join(c.sharedDir, SAMPLE_SUBDIR, `${name}.json`),
    designerFile: [c.designerDir, SAMPLE_SUBDIR, `${name}.json`].join(sep)
  };
}

// Where Designer saves a new WFD before the Studio checks it in (save_workflow writes local files only), or ''
function localWfdPath(name) {
  const c = config();
  if (!c.designerDir) return '';
  const sep = c.designerDir.includes('\\') ? '\\' : '/';
  return [c.designerDir, SAMPLE_SUBDIR, `${name}.wfd`].join(sep);
}

async function withMcp(fn, timeoutMs = 15000) {
  const c = config();
  const mcp = new McpClient(c.mcpUrl, { token: c.mcpToken, timeoutMs });
  const server = await mcp.connect();
  try {
    return await fn(mcp, server);
  } finally {
    await mcp.close();
  }
}

// vcs:// locations of the TrueType/OpenType fonts in an ICM folder (none if it does not exist)
async function icmFonts(mcp, folder) {
  const { text, isError } = await mcp.callTool('icm_files_list', { location: folder });
  if (isError) return [];
  try {
    return (JSON.parse(text).items || []).filter(i => !i.isDirectory && /\.(ttf|otf)$/i.test(i.location || ''))
      .map(i => i.location);
  } catch (_) {
    return [];
  }
}

// Names of the files in the ICM folder (null if Designer cannot list it)
async function icmFiles(mcp, folder) {
  const { text, isError } = await mcp.callTool('icm_files_list', { location: folder.replace(/\/$/, '') });
  if (isError) return null;
  try {
    // Names without the .wfd extension: some Designer builds list "x.wfd", others "x"
    return (JSON.parse(text).items || []).map(i => String(i.name || '').toLowerCase().replace(/\.wfd$/, ''));
  } catch (_) {
    return null;
  }
}

const claudeOptions = c => ({ token: c.claudeToken, model: c.claudeModel });

router.get('/api/status', async (req, res) => {
  const c = config();
  if (c.mode === 'cloud') {
    return res.json(await cloudMode.status({ dataDir: DATA_DIR, claudeReady: c.claudeReady, model: c.claudeModel }));
  }
  const out = {
    ready: false, folder: c.folder, claude: c.claudeReady, model: c.claudeModel,
    sampleDir: samplePaths('x') ? c.designerDir : '',
    mcp: { ok: false, message: '' }, icm: { ok: false, message: '' }, fonts: [], pdfEngine: pdfEngine(),
    pdf: pdfEngine() === 'designer' || !!scalerUrl()
  };
  if (!c.mcpUrl) {
    out.mcp.message = 'Falta la URL del servidor MCP de Designer en la configuración del Studio.';
    return res.json(out);
  }
  try {
    await withMcp(async (mcp, server) => {
      out.mcp = { ok: true, message: `${server.name || 'Designer'} ${server.version || ''}`.trim() };
      out.icm = await mcp.checkIcmFolder(c.folder);
      if (out.icm.ok) out.fonts = await icmFonts(mcp, `${c.folder}fonts`);
    });
  } catch (err) {
    out.mcp.message = `No se pudo conectar con Designer (${c.mcpUrl}): ${err.message}`;
  }
  out.scalerEndpoint = scalerSettings().endpoint;
  out.ready = out.mcp.ok && out.icm.ok && out.claude;
  res.json(out);
});

router.post('/api/sample', async (req, res) => {
  const description = String((req.body || {}).description || '').trim();
  if (!description) return res.status(400).json({ error: 'Describe el documento.' });
  const c = config();
  if (!c.claudeReady) return res.status(400).json({ error: 'Falta el token de Claude en la configuración del Studio.' });
  if (c.mode === 'cloud') {
    try {
      return res.json(await cloudMode.propose({ dataDir: DATA_DIR, claude: claudeOptions(c), description }));
    } catch (err) {
      return res.status(502).json({ error: err instanceof SyntaxError ? `Claude no devolvió un JSON válido: ${err.message}` : err.message });
    }
  }
  try {
    const text = await askClaude({ token: c.claudeToken, model: c.claudeModel, systemPrompt: SAMPLE_PROMPT, prompt: description });
    let answer;
    try {
      answer = parseSample(text);
    } catch (err) {
      return res.status(502).json({ error: `Claude no devolvió un JSON válido: ${err.message}` });
    }
    res.json(answer);
  } catch (err) {
    res.status(502).json({ error: err.message });
  }
});

// ── Builds: one at a time, kept in memory with their events so the page can reconnect ──
let job = null;

function emit(j, event) {
  // Only the latest rendered page is kept
  if (event.type === 'image') j.events = j.events.filter(e => e.type !== 'image');
  j.events.push(event);
  for (const client of j.clients) client.write(`data: ${JSON.stringify(event)}\n\n`);
  if (event.type === 'done' || event.type === 'failed') {
    for (const client of j.clients) client.end();
    j.clients.clear();
  }
}

function summary(j) {
  return j && { id: j.id, name: j.name, location: j.location, sample: j.sample, fonts: j.fonts, status: j.status,
    started: j.started, libraryId: j.libraryId, edit: !!j.edit };
}

router.post('/api/build', async (req, res) => {
  const body = req.body || {};
  const name = wfdName(body.name);
  const description = String(body.description || '').trim();
  const sample = body.sample;
  const libraryId = ID_RE.test(String(body.libraryId || '')) ? body.libraryId : '';
  if (!NEW_NAME_RE.test(name)) {
    return res.status(400).json({ error: 'El nombre del archivo solo admite minúsculas, números, guiones y guiones bajos.' });
  }
  if (!description) return res.status(400).json({ error: 'Describe el documento.' });
  if (!sample || typeof sample !== 'object' || Array.isArray(sample)) {
    return res.status(400).json({ error: 'Los datos de muestra deben ser un objeto JSON.' });
  }
  if (job && job.status === 'running') {
    return res.status(409).json({ error: 'Designer ya está construyendo otro documento; espera a que termine.' });
  }
  const c = config();
  if (!c.claudeReady) return res.status(400).json({ error: 'Falta el token de Claude en la configuración del Studio.' });
  if (c.mode === 'cloud') return buildCloud(req, res, { c, name, description, sample, libraryId });
  const location = `${c.folder}${name}.wfd`;
  const localPath = localWfdPath(name);
  if (!localPath) {
    return res.status(400).json({ error: 'Falta la carpeta compartida tal como la ve Designer (AI_DESIGNER_SHARED_DIR): ' +
      'Designer guarda ahí el WFD antes de registrarlo en ICM.' });
  }

  // Designer must be logged in to ICM, and the file must be new (changing one is api/edit).
  // Fonts come from <folder>fonts/ in ICM, which production (a Linux IPS without Windows fonts) can load as well
  let fonts = [];
  try {
    const problem = await withMcp(async mcp => {
      const access = await mcp.checkIcmFolder(c.folder);
      if (!access.ok) return access.message;
      const files = await icmFiles(mcp, c.folder);
      if (files && files.includes(name.toLowerCase())) {
        return `Ya existe ${name}.wfd en ${c.folder}; usa otro nombre.`;
      }
      // A deleted WFD keeps its name in ICM (recoverable), and the check-in at the end would be refused
      if (await icm.isSoftDeleted(mcp, location)) {
        return `En ${c.folder} hay un ${name}.wfd eliminado (ICM lo conserva para poder recuperarlo); usa otro nombre.`;
      }
      fonts = await icmFonts(mcp, `${c.folder}fonts`);
      return '';
    });
    if (problem) return res.status(409).json({ error: problem });
  } catch (err) {
    return res.status(502).json({ error: `No se pudo conectar con Designer (${c.mcpUrl}): ${err.message}` });
  }

  const sampleFile = writeSample(name, sample);
  const j = startJob({ c, name, location, sample, fonts, libraryId, systemPrompt: SYSTEM_PROMPT,
    task: buildTask({ location, localPath, description, sample, sampleFile, fonts }),
    validateAt: localPath,
    finish: mcp => icm.checkinNew(mcp, { location, localPath, comment: `Creado con el asistente de IA: ${description}`.slice(0, 500) }) });
  res.json({ job: summary(j), sampleFile, fonts });
});

// A WFD built before, changed in place: the Studio opens it in Designer and checks it out, the agent edits it, and the
// Studio checks it in (a failed edit stays checked out; the next edit picks it up)
router.post('/api/edit', async (req, res) => {
  const body = req.body || {};
  const location = String(body.location || '').trim();
  const changes = String(body.changes || '').trim().slice(0, 8000);
  const description = String(body.description || '').trim();
  const sample = body.sample;
  const libraryId = ID_RE.test(String(body.libraryId || '')) ? body.libraryId : '';
  const c = config();
  if (c.mode === 'cloud') return editCloud(req, res, { c, location, changes, description, sample, libraryId });
  const name = path.posix.basename(location).replace(/\.wfd$/i, '');
  if (!location.startsWith(c.folder) || !/\.wfd$/i.test(location) || !NAME_RE.test(name)) {
    return res.status(400).json({ error: `El WFD debe estar en ${c.folder}.` });
  }
  if (!changes) return res.status(400).json({ error: 'Describe los cambios.' });
  if (!sample || typeof sample !== 'object' || Array.isArray(sample)) {
    return res.status(400).json({ error: 'Los datos de muestra deben ser un objeto JSON.' });
  }
  if (job && job.status === 'running') {
    return res.status(409).json({ error: 'Designer ya está trabajando en otro documento; espera a que termine.' });
  }
  if (!c.claudeReady) return res.status(400).json({ error: 'Falta el token de Claude en la configuración del Studio.' });

  let fonts = [];
  try {
    const problem = await withMcp(async mcp => {
      const access = await mcp.checkIcmFolder(c.folder);
      if (!access.ok) return access.message;
      const files = await icmFiles(mcp, c.folder);
      if (files && !files.includes(name.toLowerCase())) return `No existe ${name}.wfd en ${c.folder}.`;
      fonts = await icmFonts(mcp, `${c.folder}fonts`);
      return '';
    });
    if (problem) return res.status(409).json({ error: problem });
  } catch (err) {
    return res.status(502).json({ error: `No se pudo conectar con Designer (${c.mcpUrl}): ${err.message}` });
  }

  // A change such as "add the address" needs a field the data does not have: Claude adds it to the sample and the
  // form first, so the file DataInput is set up from (and the user's form) already carry it
  let data = sample;
  let form = validSample(body.form) ? body.form : null;
  let added = [];
  try {
    const text = await askClaude({
      token: c.claudeToken, model: c.claudeModel, systemPrompt: SAMPLE_UPDATE_PROMPT,
      prompt: JSON.stringify({ description, change: changes, data: sample, form }, null, 2)
    });
    const answer = parseSample(text);
    added = newFields(sample, answer.sample);
    data = answer.sample;
    form = answer.form || form;
  } catch (err) {
    console.warn('[ai-designer] No se pudieron revisar los datos del cambio:', err.message);
  }
  if (job && job.status === 'running') {
    return res.status(409).json({ error: 'Designer ya está trabajando en otro documento; espera a que termine.' });
  }
  if (libraryId && JSON.stringify(data) !== JSON.stringify(sample)) updateLibrary(libraryId, { sample: data, form });

  let checkout;
  try {
    checkout = await withMcp(mcp => icm.checkoutForEdit(mcp, location), 120000);
  } catch (err) {
    return res.status(err instanceof icm.IcmError ? 409 : 502).json({ error: `No se pudo hacer el Check Out: ${err.message}` });
  }
  if (job && job.status === 'running') {
    return res.status(409).json({ error: 'Designer ya está trabajando en otro documento; espera a que termine.' });
  }

  const sampleFile = writeSample(name, data);
  const j = startJob({ c, name, location, sample: data, fonts, libraryId, edit: true, systemPrompt: EDIT_SYSTEM_PROMPT,
    task: editTask({ location, workflowLocation: checkout.workflowLocation, changes, description, sample: data, sampleFile, fonts }),
    added, validateAt: checkout.workflowLocation,
    finish: mcp => icm.checkinEdit(mcp, { location, version: checkout.version, guid: checkout.guid,
      comment: `Cambio con el asistente de IA: ${changes}`.slice(0, 500) }) });
  res.json({ job: summary(j), sampleFile, fonts, sample: data, form, added });
});

// Leaf paths of b that a does not have: { cliente: { nombre, direccion } } vs { cliente: { nombre } } → ["cliente.direccion"]
function newFields(a, b, prefix = '') {
  const isObj = v => v && typeof v === 'object' && !Array.isArray(v);
  const out = [];
  for (const [key, value] of Object.entries(isObj(b) ? b : {})) {
    const p = prefix ? `${prefix}.${key}` : key;
    const before = isObj(a) ? a[key] : undefined;
    const row = Array.isArray(value) ? value[0] : value;
    const rowBefore = Array.isArray(before) ? before[0] : before;
    if (before === undefined) out.push(Array.isArray(value) ? `${p}[]` : p);
    else if (isObj(row)) out.push(...newFields(rowBefore, row, Array.isArray(value) ? `${p}[]` : p));
  }
  return out;
}

// The sample JSON in the shared folder, where Designer can read it: its path as Designer sees it, or ''
function writeSample(name, sample) {
  const paths = samplePaths(name);
  if (!paths) return '';
  try {
    fs.mkdirSync(path.dirname(paths.file), { recursive: true });
    fs.writeFileSync(paths.file, JSON.stringify(sample, null, 2));
    return paths.designerFile;
  } catch (err) {
    console.error(`[ai-designer] No se pudo escribir ${paths.file}:`, err.message);
    return '';
  }
}

// Runs the Designer agent as the current job, streaming its events to the page
// finish(mcp) checks the result in to ICM once the agent is done; it resolves to { version }
// The Studio's own dry run of the finished document, before the check-in (the agent ran it too, but its prompt is not a
// guarantee): its result goes to the log and the summary, and never blocks the check-in. null when it could not run
async function validateDocument(j, find) {
  emit(j, { type: 'validating', t: Date.now() - j.started });
  try {
    const result = await withMcp(async mcp => {
      const workflowLocation = await find(mcp);
      return workflowLocation ? production.validate(mcp, workflowLocation) : null;
    }, 240000);
    if (result) emit(j, { type: 'validation', t: Date.now() - j.started, ...result });
    return result;
  } catch (err) {
    console.warn(`[ai-designer] ${j.location}: no se pudo validar el WFD:`, err.message);
    return null;
  }
}

// The document the agent left open in Designer: an edit's checked-out ICM file, or a new WFD under its local path
const openDocument = target => async mcp => {
  const norm = d => d.replace(/\\/g, '/').toLowerCase();
  const docs = await icm.openDocuments(mcp).catch(() => []);
  return docs.find(d => norm(d) === norm(target)) || '';
};

function startJob({ c, name, location, sample, fonts, libraryId, edit = false, systemPrompt, task, added = [], finish, validateAt = '' }) {
  const j = {
    id: crypto.randomUUID(), name, location, sample, fonts, libraryId, edit, status: 'running', started: Date.now(),
    events: [], clients: new Set(), abort: new AbortController()
  };
  job = j;
  // The fields an edit added to the form open the log (the page words it in its language)
  if (added.length) emit(j, { type: 'fields', fields: added });
  console.log(`[ai-designer] ${edit ? 'Editando' : 'Construyendo'} ${location} con Claude (${c.claudeModel})`);
  runClaudeAgent({
    token: c.claudeToken, model: c.claudeModel, mcpUrl: c.mcpUrl, mcpToken: c.mcpToken,
    systemPrompt, task,
    signal: j.abort.signal,
    onEvent: e => {
      if (e.type === 'tool') emit(j, { type: 'tool', name: e.name, t: Date.now() - j.started });
      else if (e.type === 'result' && e.isError) emit(j, { type: 'error', name: e.name, text: e.text.slice(0, 400) });
      else if (e.type === 'text') emit(j, { type: 'text', text: e.text });
      else if (e.type === 'image') emit(j, { type: 'image', src: `data:${e.mediaType};base64,${e.data}` });
      else if (e.type === 'usage') emit(j, { type: 'usage', prompt: e.prompt, output: e.output });
    }
  }).then(async result => {
    const validation = validateAt ? await validateDocument(j, openDocument(validateAt)) : null;
    emit(j, { type: 'checkin', t: Date.now() - j.started });
    let version = null;
    try {
      ({ version } = await withMcp(finish, 180000));
    } catch (err) {
      throw new Error(`Claude terminó, pero el Check In en ICM falló: ${err.message}` +
        (edit ? ' El WFD sigue en Check Out con los cambios; vuelve a aplicar el cambio para reintentar.' : ''));
    }
    j.status = 'done';
    console.log(`[ai-designer] ${location}: terminado en ${result.turns} turnos, versión ${version} en ICM`);
    // The saved form remembers its design, so the PDF can be produced again later
    if (libraryId) updateLibrary(libraryId, { wfd: { name, location, built: new Date().toISOString() } });
    emit(j, { type: 'done', text: result.text, location, edit, version, validation, turns: result.turns, calls: result.calls,
      seconds: Math.round((Date.now() - j.started) / 1000) });
  }).catch(err => {
    j.status = 'failed';
    console.error(`[ai-designer] ${location}:`, err.message);
    emit(j, { type: 'failed', error: err.message, location, edit });
  });
  return j;
}

// ── Cloud mode: restoring the Quadient Cloud session (Conexiones › Restaurar sesión) ──
// The page opens connect in a pop-up; the tenant's login comes back to callback, which keeps the new session and
// tells the page to check the connections again
function loginPopup(res, ok, message) {
  const payload = JSON.stringify({ type: 'ai-cloud-session', ok, message }).replace(/</g, '\\u003c');
  const text = message.replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
  res.type('html').send(`<!doctype html><html><head><meta charset="utf-8"><title>Quadient Cloud</title></head>
<body style="font-family:sans-serif;padding:2rem;color:#0f172a"><p>${text}</p><script>
try { window.opener && window.opener.postMessage(${payload}, window.location.origin); } catch (e) {}
setTimeout(() => window.close(), ${ok ? 1500 : 8000});
</script></body></html>`);
}

router.get('/api/cloud/connect', async (req, res) => {
  if (config().mode !== 'cloud') return loginPopup(res, false, 'El asistente no está en modo Quadient Cloud.');
  try {
    res.redirect(await cloud.startLogin(`${req.protocol}://${req.get('host')}${req.baseUrl}/api/cloud/callback`));
  } catch (err) {
    loginPopup(res, false, err.message);
  }
});

router.get('/api/cloud/callback', async (req, res) => {
  try {
    await cloud.finishLogin(DATA_DIR, {
      state: String(req.query.state || ''), code: req.query.code,
      error: req.query.error ? String(req.query.error_description || req.query.error) : ''
    });
    loginPopup(res, true, 'Sesión de Quadient Cloud restaurada.');
  } catch (err) {
    loginPopup(res, false, err.message);
  }
});

// ── Cloud mode: Content Author template drafts ──
const cloudLocation = (c, name) => `${cloudMode.settings().folder}/${name}`;

async function buildCloud(req, res, { c, name, description, sample, libraryId }) {
  const form = validSample((req.body || {}).form) ? req.body.form : null;
  const cc = cloudMode.settings();
  if (!cloudMode.ready(cc, c.claudeReady)) {
    return res.status(400).json({ error: 'Falta la conexión con Quadient Cloud o sus carpetas en Configuración › IA.' });
  }
  let vertical;
  try {
    const verticals = await cloudMode.loadVerticals(DATA_DIR);
    vertical = cloudMode.pickVertical(verticals, form && form.vertical);
    // The API replaces a draft it created with the same name: a new document must not take an existing one's place
    const existing = await cloud.withCloud(DATA_DIR, async mcp => {
      const { text } = await mcp.callTool('call-api-read', { path: '/authoring/api/public/v1/templates',
        requestBody: JSON.stringify({ folder: cc.folder, limit: 100 }) });
      const body = JSON.parse(JSON.parse(text).responseBody || '{}');
      return (body.templates || []).map(t => String(t.name || '').replace(/\.jld$/i, '').toLowerCase());
    }).catch(() => []);
    if (existing.includes(name.toLowerCase())) {
      return res.status(409).json({ error: `Ya existe ${name} en ${cc.folder}; usa otro nombre.` });
    }
  } catch (err) {
    return res.status(502).json({ error: err.message });
  }
  const location = cloudLocation(c, name);
  const j = startCloudJob({ c, name, location, sample, libraryId, opts: { name, location, vertical, description, sample, form } });
  res.json({ job: summary(j) });
}

async function editCloud(req, res, { c, location, changes, description, sample, libraryId }) {
  const cc = cloudMode.settings();
  const name = location.split('/').pop();
  if (!location.startsWith(`${cc.folder}/`) || !NAME_RE.test(name)) {
    return res.status(400).json({ error: `El template debe estar en ${cc.folder}.` });
  }
  if (!changes) return res.status(400).json({ error: 'Describe los cambios.' });
  if (!validSample(sample)) return res.status(400).json({ error: 'Los datos de muestra deben ser un objeto JSON.' });
  if (job && job.status === 'running') {
    return res.status(409).json({ error: 'El asistente ya está trabajando en otro documento; espera a que termine.' });
  }
  const entry = libraryId ? readJson(libraryFile(libraryId)) : null;
  const areas = (entry && entry.wfd && entry.wfd.areas) || cloudMode.lastAreas.get(location);
  if (!areas) {
    return res.status(409).json({ error: 'El Studio no tiene el contenido de este template; ábrelo desde la librería o créalo de nuevo.' });
  }
  let update;
  try {
    update = await cloudMode.updateSample({ dataDir: DATA_DIR, claude: claudeOptions(c), description, changes, sample,
      form: validSample((req.body || {}).form) ? req.body.form : (entry && entry.form) });
  } catch (err) {
    return res.status(502).json({ error: err.message });
  }
  if (job && job.status === 'running') {
    return res.status(409).json({ error: 'El asistente ya está trabajando en otro documento; espera a que termine.' });
  }
  const added = newFields(sample, update.sample);
  if (libraryId && JSON.stringify(update.sample) !== JSON.stringify(sample)) {
    updateLibrary(libraryId, { sample: update.sample, form: update.form });
  }
  const j = startCloudJob({ c, name, location, sample: update.sample, libraryId, edit: true, added,
    opts: { name, location, vertical: update.vertical, description, sample: update.sample, form: update.form, changes, areas } });
  res.json({ job: summary(j), sample: update.sample, form: update.form, added });
}

function startCloudJob({ c, name, location, sample, libraryId, edit = false, added = [], opts }) {
  const j = {
    id: crypto.randomUUID(), name, location, sample, fonts: [], libraryId, edit, status: 'running', started: Date.now(),
    events: [], clients: new Set(), abort: new AbortController()
  };
  job = j;
  if (added.length) emit(j, { type: 'fields', fields: added });
  console.log(`[ai-designer] ${edit ? 'Editando' : 'Creando'} ${location} en Content Author (${opts.vertical.name}) con Claude (${c.claudeModel})`);
  emit(j, { type: 'text', text: `Base template: ${opts.vertical.name}` });
  cloudMode.writeTemplate({
    dataDir: DATA_DIR, claude: claudeOptions(c), signal: j.abort.signal, opts,
    emit: e => emit(j, { ...e, t: Date.now() - j.started })
  }).then(result => {
    j.status = 'done';
    if (libraryId) {
      updateLibrary(libraryId, { wfd: { name, location, url: result.url, guid: result.guid, vertical: opts.vertical.name,
        areas: result.areas, built: new Date().toISOString() } });
    }
    console.log(`[ai-designer] ${location}: borrador ${result.guid} (${result.attempts} intento(s))`);
    emit(j, { type: 'done', location, url: result.url, edit, version: null, cloud: true, vertical: opts.vertical.name,
      text: '', turns: result.attempts, calls: result.attempts, seconds: Math.round((Date.now() - j.started) / 1000) });
  }).catch(err => {
    j.status = 'failed';
    console.error(`[ai-designer] ${location}:`, err.message);
    emit(j, { type: 'failed', error: err.message, location, edit });
  });
  return j;
}

// The PDF comes from the environment's Scaler: the workflow at the endpoint set in this wizard takes
// { test, wfd, fileName, data } and answers the PDF itself or { status, pdf } with the PDF in base64.
// A path is that Scaler's own (the scaler service of this environment); a full URL is used as is.
const ENDPOINT_RE = /^(\/|https?:\/\/)\S*$/;

function scalerUrl(endpoint = scalerSettings().endpoint) {
  endpoint = String(endpoint || '').trim();
  if (!endpoint) return '';
  return /^https?:\/\//.test(endpoint) ? endpoint : `${(process.env.AI_SCALER_URL || 'http://scaler:30600').replace(/\/$/, '')}${endpoint}`;
}

function scalerHeaders({ user, password }) {
  const headers = { 'Content-Type': 'application/json' };
  if (user) headers.Authorization = 'Basic ' + Buffer.from(`${user}:${password || ''}`).toString('base64');
  return headers;
}

router.post('/api/pdf', async (req, res) => {
  const body = req.body || {};
  const c = config();
  if (c.mode === 'cloud') {
    const location = String(body.location || '').trim();
    const folder = cloudMode.settings().folder;
    if (!location.startsWith(`${folder}/`) || !NAME_RE.test(location.split('/').pop())) {
      return res.status(400).json({ error: `El template debe estar en ${folder}.` });
    }
    if (!validSample(body.data)) return res.status(400).json({ error: 'Los datos de muestra deben ser un objeto JSON.' });
    try {
      const pdf = await cloudMode.pdf({ dataDir: DATA_DIR, location, data: body.data, verticalName: body.vertical });
      const fileName = `${location.split('/').pop()}.pdf`;
      res.set({ 'Content-Type': 'application/pdf', 'Content-Disposition': `inline; filename="${fileName}"`, 'Cache-Control': 'no-store' });
      return res.send(pdf);
    } catch (err) {
      return res.status(err instanceof cloud.CloudError ? 409 : 502).json({ error: err.message });
    }
  }
  const location = String(body.location || '').trim();
  const data = body.data;
  if (!location.startsWith(c.folder) || !/\.wfd$/i.test(location)) {
    return res.status(400).json({ error: `El WFD debe estar en ${c.folder}.` });
  }
  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    return res.status(400).json({ error: 'Los datos de muestra deben ser un objeto JSON.' });
  }
  if (pdfEngine() === 'designer') return designerPdf(res, { c, location, data });
  const url = scalerUrl();
  if (!url) return res.status(400).json({ error: 'Falta el endpoint de Scaler que genera el PDF: configúralo en Conexiones › Scaler.' });
  const fileName = `${path.basename(location).replace(/\.wfd$/i, '')}.pdf`;
  const headers = scalerHeaders(scalerSettings());
  let answer;
  try {
    answer = await fetch(url, {
      method: 'POST', headers, body: JSON.stringify({ test: false, wfd: location, fileName, data }),
      signal: AbortSignal.timeout(180000)
    });
  } catch (err) {
    return res.status(502).json({ error: `No hubo respuesta de Scaler (${url}): ${err.message}` });
  }
  const bytes = Buffer.from(await answer.arrayBuffer());
  let pdf = bytes.subarray(0, 4).toString() === '%PDF' ? bytes : null;
  let detail = '';
  if (!pdf) {
    const text = bytes.toString('utf8');
    try {
      const json = JSON.parse(text);
      if (json.pdf) pdf = Buffer.from(String(json.pdf), 'base64');
      detail = json.message || json.error || json.status || '';
    } catch (_) {
      detail = text.slice(0, 300);
    }
  }
  if (!answer.ok || !pdf || pdf.subarray(0, 4).toString() !== '%PDF') {
    return res.status(502).json({ error: `Scaler no generó el PDF (${answer.status}): ${detail || 'respuesta sin PDF'}` });
  }
  res.set({ 'Content-Type': 'application/pdf', 'Content-Disposition': `inline; filename="${fileName}"`, 'Cache-Control': 'no-store' });
  res.send(pdf);
});

// Designer produces the PDF from the WFD's last check-in with the form's data, written to the shared folder for it
async function designerPdf(res, { c, location, data }) {
  if (job && job.status === 'running') {
    return res.status(409).json({ error: 'Designer está construyendo un documento; genera el PDF cuando termine.' });
  }
  const name = path.posix.basename(location).replace(/\.wfd$/i, '');
  const paths = samplePaths(`pdf-${name}-${crypto.randomUUID().slice(0, 8)}`);
  if (!paths) {
    return res.status(400).json({ error: 'Falta la carpeta compartida tal como la ve Designer (AI_DESIGNER_SHARED_DIR): ' +
      'Designer lee de ahí los datos del PDF.' });
  }
  try {
    fs.mkdirSync(path.dirname(paths.file), { recursive: true });
    fs.writeFileSync(paths.file, JSON.stringify(data, null, 2));
    const pdf = await withMcp(mcp => production.producePdf(mcp, { location, dataFile: paths.designerFile }), 180000);
    res.set({ 'Content-Type': 'application/pdf', 'Content-Disposition': `inline; filename="${name}.pdf"`, 'Cache-Control': 'no-store' });
    res.send(pdf);
  } catch (err) {
    res.status(err instanceof icm.IcmError ? 409 : 502).json({ error: err instanceof icm.IcmError
      ? err.message : `No se pudo conectar con Designer (${c.mcpUrl}): ${err.message}` });
  } finally {
    fs.rm(paths.file, { force: true }, () => {});
  }
}

router.get('/api/jobs/current', (req, res) => res.json({ job: summary(job) }));

router.get('/api/jobs/:id/events', (req, res) => {
  if (!job || job.id !== req.params.id) return res.status(404).json({ error: 'La construcción ya no existe.' });
  res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache', Connection: 'keep-alive' });
  for (const event of job.events) res.write(`data: ${JSON.stringify(event)}\n\n`);
  if (job.status !== 'running') return res.end();
  const j = job;
  j.clients.add(res);
  req.on('close', () => j.clients.delete(res));
});

router.post('/api/jobs/:id/cancel', (req, res) => {
  if (!job || job.id !== req.params.id || job.status !== 'running') {
    return res.status(404).json({ error: 'No hay una construcción en curso.' });
  }
  job.abort.abort();
  res.json({ message: 'Construcción cancelada.' });
});

// ── Scaler endpoint (set from the wizard) ──
router.get('/api/settings', (req, res) => {
  const scaler = scalerSettings();
  res.json({ pdfEngine: pdfEngine(), scaler: { endpoint: scaler.endpoint, user: scaler.user, hasPassword: !!scaler.password } });
});

router.put('/api/settings', (req, res) => {
  const engine = (req.body || {}).pdfEngine;
  if (engine !== undefined && !PDF_ENGINES.includes(engine)) {
    return res.status(400).json({ error: 'El PDF lo genera Designer o Scaler.' });
  }
  if (!(req.body || {}).scaler) {
    const settings = readJson(SETTINGS_FILE) || {};
    if (engine) settings.pdfEngine = engine;
    try {
      writeJson(SETTINGS_FILE, settings);
    } catch (err) {
      return res.status(500).json({ error: `No se pudo guardar la configuración: ${err.message}` });
    }
    return res.json({ message: 'Configuración guardada.' });
  }
  const body = req.body.scaler;
  const endpoint = String(body.endpoint || '').trim().slice(0, 300);
  const user = String(body.user || '').trim().slice(0, 120);
  if (endpoint && !ENDPOINT_RE.test(endpoint)) {
    return res.status(400).json({ error: 'El endpoint de Scaler es una ruta como /rest/api/submit-job/mcp o una URL completa con http://' });
  }
  const current = scalerSettings();
  const password = body.clearPassword ? '' : (String(body.password || '') || current.password);
  if (password && !user) return res.status(400).json({ error: 'Indica el usuario de Scaler para su contraseña.' });
  const settings = readJson(SETTINGS_FILE) || {};
  settings.scaler = { endpoint, user, password };
  if (engine) settings.pdfEngine = engine;
  try {
    writeJson(SETTINGS_FILE, settings);
  } catch (err) {
    return res.status(500).json({ error: `No se pudo guardar la configuración: ${err.message}` });
  }
  res.json({ message: 'Endpoint de Scaler guardado.' });
});

// The workflow answers a test call right away with { status: "ok" }, without producing anything
router.post('/api/settings/test', async (req, res) => {
  const body = req.body || {};
  const endpoint = String(body.endpoint || '').trim();
  if (!ENDPOINT_RE.test(endpoint)) {
    return res.status(400).json({ error: 'El endpoint de Scaler es una ruta como /rest/api/submit-job/mcp o una URL completa con http://' });
  }
  const url = scalerUrl(endpoint);
  const user = String(body.user || '').trim();
  const password = String(body.password || '') || (user === scalerSettings().user ? scalerSettings().password : '');
  let answer;
  let text;
  try {
    answer = await fetch(url, {
      method: 'POST', headers: scalerHeaders({ user, password }),
      body: JSON.stringify({ test: true, wfd: '', fileName: '', data: {} }), signal: AbortSignal.timeout(30000)
    });
    text = await answer.text();
  } catch (err) {
    return res.status(502).json({ error: `No hubo respuesta de Scaler (${url}): ${err.message}` });
  }
  if (!answer.ok) return res.status(502).json({ error: `Scaler respondió ${answer.status}: ${text.slice(0, 200)}` });
  let json = null;
  try { json = JSON.parse(text); } catch (_) { /* not JSON */ }
  if (!json || json.status !== 'ok') {
    return res.status(502).json({ error: `El endpoint existe, pero no respondió "status": "ok" a la prueba: ${text.slice(0, 200)}` });
  }
  res.json({ message: 'El endpoint respondió correctamente.' });
});

// ── Library of generated forms ──
const libraryFile = id => path.join(LIBRARY_DIR, `${id}.json`);

function libraryEntry(body, base = {}) {
  const now = new Date().toISOString();
  return {
    ...base,
    title: String(body.title ?? base.title ?? '').trim().slice(0, 120),
    description: String(body.description ?? base.description ?? '').trim().slice(0, 8000),
    sample: body.sample ?? base.sample,
    // How the form presents the data (sections, labels, field types); null for forms saved before it existed
    form: validSample(body.form) ? body.form : (base.form ?? null),
    updated: now
  };
}

function updateLibrary(id, changes) {
  const entry = readJson(libraryFile(id));
  if (!entry) return null;
  Object.assign(entry, changes, { updated: new Date().toISOString() });
  try {
    writeJson(libraryFile(id), entry);
  } catch (err) {
    console.error(`[ai-designer] No se pudo guardar el formulario ${id}:`, err.message);
  }
  return entry;
}

const validSample = s => s && typeof s === 'object' && !Array.isArray(s);

// The mode a form belongs to: designer (Inspire Flex, a WFD) or cloud (Evolve, a Content Author template). Forms
// saved before the mode was recorded are told apart by what cloud mode leaves in them (the vertical, the editor link)
const entryMode = e => e.mode || ((e.form && e.form.vertical) || (e.wfd && e.wfd.url) ? 'cloud' : 'designer');

router.get('/api/library', (req, res) => {
  let files = [];
  try {
    files = fs.readdirSync(LIBRARY_DIR).filter(f => /\.json$/.test(f));
  } catch (_) { /* empty library */ }
  // Only the forms of the mode the Studio is in: the other mode's designs cannot be used from here
  const mode = config().mode;
  const items = files.map(f => readJson(path.join(LIBRARY_DIR, f))).filter(Boolean)
    .filter(e => entryMode(e) === mode)
    .map(({ sample, form, ...rest }) => rest)
    .sort((a, b) => String(b.updated).localeCompare(String(a.updated)));
  res.json({ items });
});

router.get('/api/library/:id', (req, res) => {
  const entry = ID_RE.test(req.params.id) && readJson(libraryFile(req.params.id));
  if (!entry || entryMode(entry) !== config().mode) return res.status(404).json({ error: 'Ese formulario ya no está en la librería.' });
  res.json({ item: entry });
});

router.post('/api/library', (req, res) => {
  const body = req.body || {};
  if (!validSample(body.sample)) return res.status(400).json({ error: 'Los datos de muestra deben ser un objeto JSON.' });
  const now = new Date().toISOString();
  const entry = libraryEntry(body, { id: crypto.randomUUID(), created: now, wfd: null, mode: config().mode });
  try {
    writeJson(libraryFile(entry.id), entry);
  } catch (err) {
    return res.status(500).json({ error: `No se pudo guardar el formulario: ${err.message}` });
  }
  res.json({ item: entry });
});

router.put('/api/library/:id', (req, res) => {
  const body = req.body || {};
  const current = ID_RE.test(req.params.id) && readJson(libraryFile(req.params.id));
  if (!current) return res.status(404).json({ error: 'Ese formulario ya no está en la librería.' });
  if (body.sample !== undefined && !validSample(body.sample)) {
    return res.status(400).json({ error: 'Los datos de muestra deben ser un objeto JSON.' });
  }
  const entry = libraryEntry(body, current);
  try {
    writeJson(libraryFile(entry.id), entry);
  } catch (err) {
    return res.status(500).json({ error: `No se pudo guardar el formulario: ${err.message}` });
  }
  res.json({ item: entry });
});

// The form and, in Designer mode, its WFD: soft-deleted in ICM (recoverable there), unless another form uses it
router.delete('/api/library/:id', async (req, res) => {
  const entry = ID_RE.test(req.params.id) && readJson(libraryFile(req.params.id));
  if (!entry) return res.status(404).json({ error: 'Ese formulario ya no está en la librería.' });
  const location = entry.wfd && entry.wfd.location;
  let wfd = '';
  if (location && entryMode(entry) === 'designer' && req.query.wfd !== 'keep') {
    const c = config();
    if (job && job.status === 'running' && job.location === location) {
      return res.status(409).json({ error: 'Designer está trabajando en ese WFD; espera a que termine.' });
    }
    let shared = false;
    try {
      shared = fs.readdirSync(LIBRARY_DIR).filter(f => /\.json$/.test(f) && f !== `${entry.id}.json`)
        .map(f => readJson(path.join(LIBRARY_DIR, f))).some(e => e && e.wfd && e.wfd.location === location);
    } catch (_) { /* no other forms */ }
    if (shared) {
      wfd = `El WFD ${location} se conserva: otro formulario lo usa.`;
    } else {
      try {
        const result = await withMcp(mcp => icm.deleteFile(mcp, location), 60000);
        wfd = result.deleted ? `WFD ${location} eliminado de ICM.` : `${location} ya no estaba en ICM.`;
      } catch (err) {
        const detail = err instanceof icm.IcmError ? err.message : `No se pudo conectar con Designer (${c.mcpUrl}): ${err.message}`;
        return res.status(409).json({ error: `No se pudo eliminar el WFD de ICM: ${detail}`, wfd: location });
      }
    }
  }
  try {
    fs.unlinkSync(libraryFile(entry.id));
  } catch (_) {
    return res.status(404).json({ error: 'Ese formulario ya no está en la librería.' });
  }
  res.json({ message: wfd ? `Formulario eliminado. ${wfd}` : 'Formulario eliminado.' });
});

router.use(express.static(path.join(__dirname, 'public')));

module.exports = {
  router,
  status() {
    const c = config();
    if (c.mode === 'cloud') {
      const cc = cloudMode.settings();
      if (!c.claudeReady) return { ready: false, message: 'Falta el token de Claude.' };
      if (!cloudMode.ready(cc, c.claudeReady)) return { ready: false, message: 'Falta la conexión con Quadient Cloud o sus carpetas.' };
      return { ready: true, message: `Quadient Cloud: ${cc.url} · ${cc.folder}` };
    }
    if (!c.mcpUrl) return { ready: false, message: 'Falta la URL del servidor MCP de Designer.' };
    if (!c.claudeReady) return { ready: false, message: 'Falta el token de Claude.' };
    return { ready: true, message: `Designer: ${c.mcpUrl} · ICM: ${c.folder}` };
  }
};
