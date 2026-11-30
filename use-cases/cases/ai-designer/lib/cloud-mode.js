/**
 * The wizard's cloud mode (AI_MODE=cloud): the same steps and API as with Designer, but the document is a Content
 * Author template draft in Quadient Cloud, built on the base template of a vertical.
 *
 * - sample: Claude chooses the vertical and fills the data with its fields (free slots for the rest);
 * - build:  Claude writes the template body as JSON with data paths; the Studio checks the paths, converts them to
 *           Content Author ids and creates the draft through the MCP gateway. When Content Author refuses it, Claude
 *           gets the error and tries again (a few times);
 * - edit:   the same draft, sent again with the changed body. It works while the draft is in AI mode; once someone
 *           switches it to manual editing (or commits it), Content Author no longer lets the API change it.
 * The form remembers its vertical (form.vertical) and the library entry the body last sent (wfd.areas).
 */
const cloud = require('./cloud');
const { askClaude } = require('./claude-agent');
const P = require('./cloud-prompts');

const MAX_ATTEMPTS = 3;
const lastAreas = new Map();   // location → body last sent, for forms that are not in the library

function settings() {
  return cloud.cloudConfig();
}

function ready(c, claudeReady) {
  return !!(claudeReady && c.url && c.clientId && c.refreshToken && c.btFolder && c.folder);
}

async function status({ dataDir, claudeReady, model }) {
  const c = settings();
  const out = {
    mode: 'cloud', ready: false, folder: c.folder, claude: claudeReady, model,
    mcp: { ok: false, message: '' }, icm: { ok: false, message: '' }, verticals: [], sessionExpired: false,
    pending: [], sampleDir: '', fonts: [], pdf: true, scalerEndpoint: '', cloudUrl: c.url
  };
  if (!c.url || !c.clientId || !c.refreshToken) {
    out.mcp.message = 'El Studio no está conectado a Quadient Cloud: Configuración › IA › Conectar.';
    return out;
  }
  try {
    await cloud.withCloud(dataDir, async mcp => {
      const ctx = await cloud.context(mcp);
      out.mcp = { ok: true, message: [ctx.companyName, ctx.userName].filter(Boolean).join(' · ') || c.url };
      if (!c.btFolder || !c.folder) {
        out.icm.message = 'Faltan las carpetas de Content Author en Configuración › IA.';
        return;
      }
      const { verticals, pending } = await cloud.catalog(mcp, c.btFolder, 0);
      out.verticals = verticals.map(v => v.name);
      out.pending = pending;
      out.icm = verticals.length
        ? { ok: true, message: `${out.verticals.join(', ')} (en ${c.btFolder})` }
        : { ok: false, message: `No hay base templates con data definition en ${c.btFolder}.` };
    });
  } catch (err) {
    out.mcp.message = err.message;
    // The Studio is connected, but the session can no longer be renewed: the page offers to sign in again
    out.sessionExpired = err instanceof cloud.SessionError;
  }
  out.ready = out.mcp.ok && out.icm.ok && claudeReady;
  return out;
}

// ── Data ──
const isObj = v => v && typeof v === 'object' && !Array.isArray(v);

/** Keeps only the fields of data that the vertical's data definition has; returns { data, dropped: [paths] }. */
function prune(data, vertical) {
  const known = new Set(vertical.variables.map(v => v.path));
  const dropped = [];
  const walk = (node, prefix) => {
    const out = {};
    for (const [key, value] of Object.entries(node)) {
      const p = prefix ? `${prefix}.${key}` : key;
      if (Array.isArray(value)) {
        if (!known.has(`${p}[]`)) { dropped.push(`${p}[]`); continue; }
        out[key] = value.filter(isObj).map(row => walk(row, `${p}[]`));
      } else if (isObj(value)) {
        const inner = walk(value, p);
        if (Object.keys(inner).length) out[key] = inner;
      } else if (known.has(p)) {
        out[key] = value;
      } else {
        dropped.push(p);
      }
    }
    return out;
  };
  return { data: walk(isObj(data) ? data : {}, ''), dropped };
}

function pickVertical(verticals, name) {
  const wanted = String(name || '').toLowerCase();
  return verticals.find(v => v.name.toLowerCase() === wanted)
    || verticals.find(v => v.name.toLowerCase() === 'general') || verticals[0];
}

async function loadCatalog(dataDir) {
  const c = settings();
  const value = await cloud.withCloud(dataDir, mcp => cloud.catalog(mcp, c.btFolder));
  if (!value.verticals.length) throw new cloud.CloudError(`No hay base templates con data definition en ${c.btFolder}.`);
  return value;
}

async function loadVerticals(dataDir) {
  return (await loadCatalog(dataDir)).verticals;
}

/** { sample, form, notice } for a description; form.vertical names the base template. notice (or '') says that the
 * document belongs to a vertical whose base template is not committed yet, so another one was used. */
async function propose({ dataDir, claude, description }) {
  const { verticals, pending } = await loadCatalog(dataDir);
  const text = await askClaude({ ...claude, systemPrompt: P.samplePrompt(verticals, pending), prompt: description, timeoutMs: 180000 });
  const answer = P.parseJson(text);
  const vertical = pickVertical(verticals, answer.vertical);
  const preferred = String(answer.preferred || '');
  const missed = pending.find(p => p.toLowerCase() === preferred.toLowerCase());
  const notice = missed
    ? `Este documento corresponde a la vertical ${missed}, pero su base template no tiene commit en Content Author: se usó ${vertical.name}. Haz commit de ${missed} y vuelve a generar el formulario.`
    : '';
  const { data, dropped } = prune(answer.data, vertical);
  if (dropped.length) console.warn(`[ai-designer] Campos fuera de ${vertical.name}, omitidos:`, dropped.join(', '));
  const form = isObj(answer.form) ? answer.form : { sections: {}, fields: {} };
  return { sample: data, form: { ...form, vertical: vertical.name }, notice };
}

/** Before a change: the data and form with the fields the change needs. Returns { sample, form, vertical }. */
async function updateSample({ dataDir, claude, description, changes, sample, form }) {
  const verticals = await loadVerticals(dataDir);
  const vertical = pickVertical(verticals, form && form.vertical);
  try {
    const text = await askClaude({ ...claude, systemPrompt: P.sampleUpdatePrompt(vertical), timeoutMs: 180000,
      prompt: JSON.stringify({ description, change: changes, data: sample, form }, null, 2) });
    const answer = P.parseJson(text);
    const { data } = prune(answer.data, vertical);
    const newForm = isObj(answer.form) ? { ...answer.form, vertical: vertical.name } : form;
    return { sample: data, form: newForm, vertical };
  } catch (err) {
    console.warn('[ai-designer] No se pudieron revisar los datos del cambio:', err.message);
    return { sample, form, vertical };
  }
}

// ── Build / edit: Claude writes the body, the Studio sends it ──
/**
 * Runs as the current job (see the router's job/emit). opts: { name, location, vertical, description, sample, form,
 * changes?, areas? (body to change) }. Resolves to { url, guid, areas, attempts, text }.
 */
async function writeTemplate({ dataDir, claude, emit, signal, opts }) {
  const c = settings();
  const { vertical } = opts;
  const system = P.templatePrompt(vertical);
  const baseTask = opts.changes
    ? P.editTemplateTask({ description: opts.description, changes: opts.changes, areas: opts.areas,
      sample: opts.sample, form: opts.form })
    : P.templateTask({ description: opts.description, sample: opts.sample, form: opts.form });
  let task = baseTask;
  let areas = null;
  let lastError = '';

  for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt++) {
    emit({ type: 'tool', name: attempt === 1 ? 'claude · contenido' : `claude · corrección ${attempt - 1}` });
    const text = await askClaude({ ...claude, systemPrompt: system, prompt: task, timeoutMs: 300000, signal });
    let answer;
    try {
      answer = P.parseJson(text);
    } catch (err) {
      lastError = `La respuesta no es JSON válido: ${err.message}`;
      emit({ type: 'error', name: 'claude', text: lastError });
      task = `${baseTask}\n\nYour previous answer was not valid JSON (${err.message}). Answer with the JSON object only.`;
      continue;
    }
    areas = (Array.isArray(answer.areas) ? answer.areas : [])
      .map(a => ({ ...a, contentId: a.contentId || cloud.MAIN_AREA }));
    if (!areas.length) {
      lastError = 'La respuesta no trae "areas".';
      emit({ type: 'error', name: 'claude', text: lastError });
      task = `${baseTask}\n\nYour previous answer had no "areas". Answer with {"areas": [...]}.`;
      continue;
    }
    const { content, unknown } = cloud.toContentAuthor(areas, vertical.variables);
    if (unknown.length) {
      lastError = `Rutas de datos que no existen en ${vertical.name}: ${unknown.join(', ')}`;
      emit({ type: 'error', name: 'validación', text: lastError });
      task = `${baseTask}\n\n${P.fixTask(`These data paths do not exist: ${unknown.join(', ')}. Use only the data paths given.`, areas)}`;
      continue;
    }
    emit({ type: 'tool', name: 'templateDrafts' });
    const saved = await cloud.withCloud(dataDir, mcp => cloud.saveTemplateDraft(mcp, {
      folder: c.folder, name: opts.name, btFolder: c.btFolder, btFile: vertical.file, areas: content
    }), 120000);
    if (saved.url) {
      lastAreas.set(opts.location, areas);
      return { url: saved.url, guid: saved.guid, areas, attempts: attempt, created: saved.status === 201 };
    }
    lastError = saved.error;
    emit({ type: 'error', name: 'templateDrafts', text: saved.error });
    // Not a content problem: the draft left AI mode (manual editing, or committed) or the name is taken
    if (/already exists|manual|nobody changed|not created by/i.test(saved.error)) {
      throw new cloud.CloudError(opts.changes
        ? 'Content Author ya no deja que el asistente cambie este template: alguien lo pasó a edición manual o le hizo commit. Crea un template nuevo con otro nombre.'
        : `Ya existe un template llamado ${opts.name} en ${c.folder}; usa otro nombre.`);
    }
    task = `${baseTask}\n\n${P.fixTask(saved.error, areas)}`;
  }
  throw new cloud.CloudError(`Content Author no aceptó el contenido después de ${MAX_ATTEMPTS} intentos: ${lastError}`);
}

// ── PDF: Generate produces the committed template (Production) with the form's data ──
/** Returns the PDF Buffer. A template that is still an AI-mode draft has no Production version: CloudError. */
async function pdf({ dataDir, location, data, verticalName }) {
  const c = settings();
  const name = location.split('/').pop();
  const { verticals } = await loadCatalog(dataDir);
  const vertical = pickVertical(verticals, verticalName);
  const ready = await cloud.withCloud(dataDir, mcp => cloud.inProduction(mcp, c.folder, name));
  if (!ready) {
    throw new cloud.CloudError(`${name} todavía es un borrador: en Content Author pásalo a edición manual y haz commit; ` +
      'Generate solo produce la versión en Production.');
  }
  return cloud.producePdf(dataDir, { folder: c.folder, name, data: cloud.completeData(data, vertical.variables) });
}

module.exports = { status, ready, settings, propose, updateSample, loadVerticals, pickVertical, writeTemplate, lastAreas, pdf };
