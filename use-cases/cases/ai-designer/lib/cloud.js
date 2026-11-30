/**
 * Quadient Cloud (Evolve) for the wizard's cloud mode: the tenant's MCP server, signed in with the refresh token the
 * Studio got from Settings › AI › Connect (OAuth). The wizard never hands these tools to Claude: the Studio calls
 * the few Content Author APIs it needs itself (list base templates and their variables, create a template
 * draft), so the agent cannot reach anything else the account may do.
 *
 * Content Author paths:
 * - base templates: map://interactive/BaseTemplates/<folder>/<name>.wfd; one per vertical, each with its demo data
 *   definition (Clients[] at the root) and its main area "Letter Content";
 * - templates: the drafts this wizard creates, <folder>/<name>.jld, in AI mode (the API may replace them until
 *   someone switches them to manual editing).
 *
 * Inside the wizard, data paths are relative to one client and use [] for arrays ("Customer.FullName",
 * "Items1[].Amount1"); Content Author ids are "Data⚫Clients⚫Value⚫Customer⚫FullName" and
 * "Data⚫Clients⚫Value⚫Items1⚫Value⚫Amount1" (an array, as repeatedBy, without the trailing ⚫Value).
 */
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { McpClient } = require('./mcp-client');

const SEP = '⚫';
const ROOT = ['Data', 'Clients', 'Value'];
const MAIN_AREA = 'Letter Content';

class CloudError extends Error {}

function cloudConfig() {
  const env = process.env;
  return {
    url: (env.AI_CLOUD_URL || '').trim().replace(/\/+$/, ''),
    clientId: (env.AI_CLOUD_CLIENT_ID || '').trim(),
    refreshToken: (env.AI_CLOUD_REFRESH_TOKEN || '').trim(),
    btFolder: (env.AI_CLOUD_BT_FOLDER || '').trim().replace(/^\/+|\/+$/g, ''),
    folder: (env.AI_CLOUD_FOLDER || '').trim().replace(/^\/+|\/+$/g, '')
  };
}

// ── Tokens ──
// The refresh token from the Studio's settings is the seed; when the tenant rotates it, or the session is restored
// from the wizard itself (with its own client), the new one is kept in the data volume, keyed by the seed: connecting
// again in the Studio starts over with the new seed
let tokenCache = null;   // { seed, clientId?, refreshToken, accessToken, expiresAt }
let refreshing = null;

/** The session cannot be renewed (refresh token expired or revoked): the user has to sign in again. */
class SessionError extends CloudError {}

function tokenFile(dataDir) {
  return path.join(dataDir, 'cloud-token.json');
}

const seedOf = c => crypto.createHash('sha256').update(c.refreshToken).digest('hex');

function saveToken(dataDir) {
  try {
    fs.mkdirSync(dataDir, { recursive: true });
    fs.writeFileSync(tokenFile(dataDir), JSON.stringify(tokenCache), { mode: 0o600 });
  } catch (err) {
    console.warn('[ai-designer] No se pudo guardar la sesión de Quadient Cloud:', err.message);
  }
}

/** When the access token stops working. The tenant answers expires_in: 86400, but its access tokens are JWTs that
 * expire much sooner (30 minutes): their own exp claim wins. */
function tokenExpiry(token, expiresIn) {
  try {
    const exp = JSON.parse(Buffer.from(String(token).split('.')[1], 'base64url').toString()).exp;
    if (Number.isFinite(exp)) return exp * 1000;
  } catch (_) { /* not a JWT */ }
  return Date.now() + Math.min(Number(expiresIn) || 1800, 1800) * 1000;
}

async function accessToken(dataDir) {
  const c = cloudConfig();
  if (!c.url || !c.clientId || !c.refreshToken) {
    throw new SessionError('El Studio no está conectado a Quadient Cloud: Configuración › IA › Conectar.');
  }
  const seed = seedOf(c);
  if (!tokenCache || tokenCache.seed !== seed) {
    let stored = null;
    try { stored = JSON.parse(fs.readFileSync(tokenFile(dataDir), 'utf8')); } catch (_) { /* first use */ }
    tokenCache = stored && stored.seed === seed ? stored : { seed, refreshToken: c.refreshToken };
  }
  if (tokenCache.accessToken && tokenCache.expiresAt - Date.now() > 120000) return tokenCache.accessToken;
  if (!refreshing) {
    refreshing = refresh(c, dataDir).finally(() => { refreshing = null; });
  }
  return refreshing;
}

async function metadata(url) {
  try {
    const meta = await (await fetch(`${url}/.well-known/oauth-authorization-server`, { signal: AbortSignal.timeout(15000) })).json();
    if (!meta.token_endpoint) throw new Error('sin token_endpoint');
    return meta;
  } catch (err) {
    throw new CloudError(`Sin conexión con Quadient Cloud (${url}): ${err.message}`);
  }
}

async function refresh(c, dataDir) {
  const meta = await metadata(c.url);
  const res = await fetch(meta.token_endpoint, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ grant_type: 'refresh_token', refresh_token: tokenCache.refreshToken,
      client_id: tokenCache.clientId || c.clientId, resource: `${c.url}/mcp` }),
    signal: AbortSignal.timeout(20000)
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok || !body.access_token) {
    tokenCache.accessToken = null;
    // The tenant answers either OAuth's { error, error_description } or its own { error: { error, errorType } }
    const why = body.error_description || (body.error && typeof body.error === 'object'
      ? body.error.error || body.error.errorType : body.error) || res.status;
    throw new SessionError(`La sesión de Quadient Cloud expiró o fue revocada: restáurala en Conexiones (${why}).`);
  }
  tokenCache = {
    ...tokenCache,
    refreshToken: body.refresh_token || tokenCache.refreshToken,
    accessToken: body.access_token,
    expiresAt: tokenExpiry(body.access_token, body.expires_in)
  };
  saveToken(dataDir);
  return tokenCache.accessToken;
}

const isRefused = err => /\b401\b|invalid_token|access token expired/i.test(String(err && err.message));

function dropAccessToken() {
  if (tokenCache) tokenCache.accessToken = null;
}

/** Runs fn with an MCP session. A token the tenant refuses (401) is renewed and fn runs once more: a refused call
 * did nothing, so repeating it is safe. */
async function withCloud(dataDir, fn, timeoutMs = 60000, retried = false) {
  const c = cloudConfig();
  const mcp = new McpClient(`${c.url}/mcp`, { token: await accessToken(dataDir), timeoutMs });
  try {
    await mcp.connect();
    return await fn(mcp);
  } catch (err) {
    if (retried || !isRefused(err)) throw err;
    dropAccessToken();
    return withCloud(dataDir, fn, timeoutMs, true);
  } finally {
    await mcp.close();
  }
}

// ── Restoring the session from the wizard ──
// The same OAuth flow as Settings › AI › Connect, with the wizard as the redirect target: the new refresh token (and
// the client it belongs to) replaces the stored one for the Studio's current seed
const pendingLogins = new Map();   // state → { verifier, clientId, redirectUri, tokenEndpoint, created }

async function startLogin(redirectUri) {
  const c = cloudConfig();
  if (!c.url) throw new CloudError('Falta la URL de Quadient Cloud en Configuración › IA.');
  const meta = await metadata(c.url);
  const reg = await fetch(meta.registration_endpoint, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ client_name: 'Inspire Flex Studio', redirect_uris: [redirectUri],
      grant_types: ['authorization_code', 'refresh_token'], response_types: ['code'],
      token_endpoint_auth_method: 'none', scope: '*' }),
    signal: AbortSignal.timeout(20000)
  });
  const client = await reg.json().catch(() => ({}));
  if (!reg.ok || !client.client_id) {
    throw new CloudError(`Quadient Cloud no registró el cliente (${reg.status}): ${client.error_description || client.error || ''}`);
  }
  const verifier = crypto.randomBytes(48).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64url');
  const state = crypto.randomBytes(24).toString('base64url');
  const now = Date.now();
  for (const [k, v] of pendingLogins) if (now - v.created > 900000) pendingLogins.delete(k);
  pendingLogins.set(state, { verifier, clientId: client.client_id, redirectUri, tokenEndpoint: meta.token_endpoint, created: now });
  return `${meta.authorization_endpoint}?${new URLSearchParams({
    response_type: 'code', client_id: client.client_id, redirect_uri: redirectUri, code_challenge: challenge,
    code_challenge_method: 'S256', state, scope: '*', resource: `${c.url}/mcp`
  })}`;
}

async function finishLogin(dataDir, { state, code, error }) {
  const pending = pendingLogins.get(state);
  pendingLogins.delete(state);
  if (!pending) throw new CloudError('La solicitud de inicio de sesión expiró; vuelve a pulsar Restaurar sesión.');
  if (error) throw new CloudError(`Quadient Cloud no autorizó la conexión: ${error}`);
  const c = cloudConfig();
  const res = await fetch(pending.tokenEndpoint, {
    method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ grant_type: 'authorization_code', code: String(code || ''),
      redirect_uri: pending.redirectUri, client_id: pending.clientId, code_verifier: pending.verifier,
      resource: `${c.url}/mcp` }),
    signal: AbortSignal.timeout(20000)
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok || !body.access_token || !body.refresh_token) {
    throw new CloudError(`Quadient Cloud no entregó la sesión (${res.status}): ${body.error_description || body.error || ''}`);
  }
  tokenCache = {
    seed: c.refreshToken ? seedOf(c) : '', clientId: pending.clientId, refreshToken: body.refresh_token,
    accessToken: body.access_token, expiresAt: tokenExpiry(body.access_token, body.expires_in)
  };
  saveToken(dataDir);
}

/** One Content Author API through the MCP gateway. Returns { status, body } (body parsed when it is JSON). */
async function callApi(mcp, path, body = null, write = false) {
  const { text, isError } = await mcp.callTool(write ? 'call-api-write' : 'call-api-read',
    { path, requestBody: body === null ? '' : JSON.stringify(body) });
  if (isError) throw new CloudError(`Quadient Cloud (${path}): ${text.slice(0, 300)}`);
  let answer;
  try { answer = JSON.parse(text); } catch (_) { throw new CloudError(`Respuesta inesperada de ${path}: ${text.slice(0, 200)}`); }
  let parsed = answer.responseBody;
  try { parsed = JSON.parse(parsed); } catch (_) { /* plain text */ }
  return { status: Number(answer.statusCode), body: parsed };
}

const apiError = ({ status, body }) => (body && (body.detail || body.title)) || `HTTP ${status}`;

async function context(mcp) {
  const { text, isError } = await mcp.callTool('cloud_current_context', {});
  if (isError) throw new CloudError(text.slice(0, 200));
  return JSON.parse(text);
}

// ── Base templates (verticals) ──
const icmPath = (folder, name) => `icm://Interactive/StandardPackage/BaseTemplates/${folder ? `${folder}/` : ''}${name}`;
const mapPath = (folder, name) => `map://interactive/BaseTemplates/${folder ? `${folder}/` : ''}${name}`;

/** Base templates of the folder: [{ name ("Banking"), file ("Banking.wfd"), version, edited }]. */
async function baseTemplates(mcp, folder) {
  const answer = await callApi(mcp, '/authoring/api/public/v1/baseTemplates', { folder, limit: 100 });
  if (answer.status !== 200) throw new CloudError(`No se pudo leer la carpeta de base templates: ${apiError(answer)}`);
  return (answer.body.baseTemplates || [])
    .filter(b => String(b.folder || '').toLowerCase() === folder.toLowerCase())
    .map(b => ({ name: b.name.replace(/\.wfd$/i, ''), file: b.name, version: b.version, edited: !!b.edited }));
}

/** "Clients.Value.Items1.Value.Amount1" → "Items1[].Amount1"; null for what a template cannot print (counts, the
 * root, fields outside Clients). */
function wizardPath(name) {
  if (!name.startsWith('Clients.Value.')) return null;
  const rest = name.slice('Clients.Value.'.length);
  if (/(^|\.)Count$/.test(rest)) return null;
  return rest.replace(/\.Value\./g, '[].').replace(/\.Value$/, '[]');
}

/** Variables of a base template's data definition: [{ path, type, values }] with wizard paths; arrays as "Items1[]". */
async function variables(mcp, folder, file) {
  const answer = await callApi(mcp, `/authoring/api/public/v1/contentManagement/variables?path=${encodeURIComponent(icmPath(folder, file))}`);
  if (answer.status !== 200) throw new CloudError(`No se pudieron leer las variables de ${file}: ${apiError(answer)}`);
  const out = [];
  for (const v of answer.body.variables || []) {
    const p = wizardPath(v.name);
    if (!p) continue;
    out.push({ path: v.type === 'Array' ? `${p}[]` : p, type: v.type, values: v.values || [] });
  }
  return out;
}

// Verticals with their variables, read once in a while (they change only when someone edits a data definition)
let catalogCache = null;   // { key, at, verticals }

/** The base templates folder: { verticals: [{ name, file, variables }], pending: [names] }. A base template that was
 * never committed has no variables to read (the API answers an error), and templates built on it would see none:
 * it is listed in pending until someone commits it. */
async function catalog(mcp, folder, maxAgeMs = 10 * 60000) {
  if (catalogCache && catalogCache.key === folder && Date.now() - catalogCache.at < maxAgeMs) return catalogCache.value;
  const verticals = [];
  const pending = [];
  for (const bt of await baseTemplates(mcp, folder)) {
    try {
      const vars = await variables(mcp, folder, bt.file);
      // The styles API reports a style definition other than the one the base template uses (names that Content
      // Author then refuses), so the prompt lists the Starter Styles instead
      if (vars.length) verticals.push({ ...bt, variables: vars });
      else pending.push(bt.name);
    } catch (err) {
      pending.push(bt.name);
      console.warn(`[ai-designer] ${bt.file}:`, err.message);
    }
  }
  const value = { verticals, pending };
  catalogCache = { key: folder, at: Date.now(), value };
  return value;
}

// ── Content: wizard paths → Content Author ids ──
const isObj = v => v && typeof v === 'object' && !Array.isArray(v);

/** "Customer.FullName" → Data⚫Clients⚫Value⚫Customer⚫FullName; "Items1[].Amount1" → …⚫Items1⚫Value⚫Amount1;
 * as an array to repeat by ("Items1" or "Items1[]") → …⚫Items1. */
function variableId(p, array = false) {
  const clean = String(p).trim().replace(/^Data\./, '').replace(/^Clients\[\]\./, '').replace(/\[\]$/, array ? '' : '[]');
  const parts = clean.replace(/\[\]/g, '.Value').split('.').filter(Boolean);
  if (array && parts[parts.length - 1] === 'Value') parts.pop();
  return [...ROOT, ...parts].join(SEP);
}

/** Checks every variable of a content structure written with wizard paths against the vertical's variables and
 * converts them to Content Author ids. Returns { content, unknown: [paths] }. */
function toContentAuthor(areas, vars) {
  const known = new Set(vars.map(v => v.path));
  const unknown = new Set();
  const check = (p, array) => {
    const norm = String(p).trim().replace(/^Data\./, '');
    const key = array ? `${norm.replace(/\[\]$/, '')}[]` : norm;
    if (!known.has(key)) unknown.add(norm);
  };
  const walk = node => {
    if (Array.isArray(node)) return node.map(walk);
    if (!isObj(node)) return node;
    const out = {};
    for (const [k, v] of Object.entries(node)) {
      if ((k === 'variable' || k === 'variableId') && typeof v === 'string') {
        check(v, false);
        out[k] = variableId(v);
      } else if (k === 'repeatedBy' && typeof v === 'string') {
        check(v, true);
        out[k] = variableId(v, true);
      } else if (k === 'value' && node.type === 'variable' && typeof v === 'string') {
        check(v, false);
        out[k] = variableId(v);
      } else {
        out[k] = walk(v);
      }
    }
    return out;
  };
  return { content: walk(areas), unknown: [...unknown] };
}

/** The Content Author link of a template, in its preview view: <tenant>/authoring/?view=interactiveTemplate:<folder
 * segments and file name joined with ":">&namespace=templates. */
function templateUrl(folder, name) {
  const c = cloudConfig();
  if (!c.url || !name) return '';
  const parts = [...String(folder || '').split('/').filter(Boolean), `${name}.jld`].map(encodeURIComponent);
  return `${c.url}/authoring/?view=interactiveTemplate:${parts.join(':')}&namespace=templates`;
}

/** Creates or replaces (while it is in AI mode) a template draft. Returns { status, guid, url, error }. */
async function saveTemplateDraft(mcp, { folder, name, btFolder, btFile, areas }) {
  const answer = await callApi(mcp, '/authoring/api/public/v1/templateDrafts', {
    name, folder, createFolder: true, baseTemplatePath: mapPath(btFolder, btFile), contentStructure: { areas }
  }, true);
  if (answer.status === 200 || answer.status === 201) {
    return { status: answer.status, guid: answer.body.guid, url: templateUrl(folder, name) || answer.body.url };
  }
  return { status: answer.status, error: apiError(answer) };
}

// ── Production: Generate's onDemandDocument ──
/** Fills every variable of the vertical that data lacks, with an empty value of its type: Generate refuses a template
 * that prints a variable the data does not carry ("Disconnected variable"), and the base template prints fields the
 * document's form may leave out. Rows of arrays are completed the same way. */
function completeData(data, vars) {
  const empty = type => (type === 'Bool' ? false : ['Double', 'Int', 'Integer', 'Currency'].includes(type) ? 0 : '');
  const out = JSON.parse(JSON.stringify(isObj(data) ? data : {}));
  for (const v of vars) {
    // "Items1[].Amount1" → set in every row of Items1; "Items1[]" → the array itself
    const segs = v.path.split('.');
    const fill = (node, i) => {
      const raw = segs[i];
      const array = raw.endsWith('[]');
      const key = array ? raw.slice(0, -2) : raw;
      const last = i === segs.length - 1;
      if (array) {
        if (!Array.isArray(node[key])) node[key] = [];
        if (!last) node[key].forEach(row => isObj(row) && fill(row, i + 1));
      } else if (last) {
        if (node[key] === undefined || node[key] === null) node[key] = empty(v.type);
      } else {
        if (!isObj(node[key])) node[key] = {};
        fill(node[key], i + 1);
      }
    };
    fill(out, 0);
  }
  return out;
}

const productionPath = (folder, name) =>
  `icm:S:Production:S:UserResource//Interactive/StandardPackage/Templates/${folder}/${name}.jld`;

/** Whether the template has a version in the Production state (in this tenant, committing in the editor puts it
 * there); a draft alone produces the base template with an empty body. */
async function inProduction(mcp, folder, name) {
  const answer = await callApi(mcp, '/authoring/api/public/v1/templates',
    { folder, approvalStates: 'Production', limit: 100 });
  if (answer.status !== 200) throw new CloudError(`No se pudo consultar el estado del template: ${apiError(answer)}`);
  return (answer.body.templates || []).some(t => String(t.name || '').toLowerCase() === `${name}.jld`.toLowerCase()
    && String(t.folder || '').toLowerCase() === folder.toLowerCase());
}

/** The PDF of a template in Production with one recipient's data. Called on the REST API itself (the MCP gateway
 * answers text, which would break the PDF), with the same OAuth access token. Returns a Buffer. */
async function producePdf(dataDir, { folder, name, data }, retried = false) {
  const c = cloudConfig();
  const body = {
    pipelineName: 'Inspire Flex Studio',
    steps: [{
      name: 'PDF',
      Generate: {
        template: productionPath(folder, name), generateType: 'ContentAuthor', channel: 'Print', outputType: 'PDF',
        outputPath: 'response://', inputPaths: [{ name: 'DataInput', path: 'request://' }]
      }
    }],
    data: { Clients: [data] }
  };
  if (Buffer.byteLength(JSON.stringify(body.data)) > 10240) {
    throw new CloudError('Los datos superan los 10 KB que Generate acepta en una petición: reduce las filas de las tablas.');
  }
  const res = await fetch(`${c.url}/production/v7/onDemandDocument`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${await accessToken(dataDir)}` },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(120000)
  });
  const bytes = Buffer.from(await res.arrayBuffer());
  if (res.ok && bytes.subarray(0, 4).toString() === '%PDF') return bytes;
  const text = bytes.toString('utf8');
  let detail = text.slice(0, 400);
  try {
    const json = JSON.parse(text);
    const err = (json.errors || [])[0];
    detail = err ? [err.errorMessage, err.errorDetail].filter(Boolean).join(': ') : (json.error_description || json.error || detail);
  } catch (_) { /* not JSON */ }
  // A token the tenant no longer accepts is renewed, once
  if (res.status === 401 && !retried) {
    dropAccessToken();
    return producePdf(dataDir, { folder, name, data }, true);
  }
  throw new CloudError(`Generate no produjo el PDF (${res.status}): ${detail}`);
}

module.exports = {
  CloudError, SessionError, startLogin, finishLogin, templateUrl, cloudConfig, withCloud, context, catalog, baseTemplates, variables, toContentAuthor, variableId,
  saveTemplateDraft, MAIN_AREA, completeData, inProduction, producePdf
};
