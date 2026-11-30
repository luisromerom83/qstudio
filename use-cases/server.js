/**
 * Contenedor de casos de uso
 * --------------------------
 * Cada carpeta de cases/ es un caso de uso: case.json (metadatos) + router.js (rutas y
 * estáticos). Se monta en /<id>/ y el portal en / lista los habilitados.
 * Un caso con "virtual": true en case.json no se publica él mismo: su router.js exporta cases() y cada
 * entrada ({ id, name, description, icon, order, router, status }) se publica como un caso de uso propio.
 *
 * Todos los casos se cargan siempre (pesan unos pocos MB); cuáles se publican y su configuración pueden
 * cambiar sin reiniciar el contenedor:
 * - Al arrancar: ENABLED_CASES (ids de casos o de demos; vacío = todos) y las variables de use-cases.env.
 * - En caliente: Studio Manager copia runtime/config.json ({ rev, enabled: [ids], env: { CLAVE: valor } });
 *   el servidor lo vuelve a leer cuando cambia, aplica env a process.env, recalcula los casos publicados y
 *   avisa a cada caso que exporte reload(). /api/health devuelve el rev aplicado.
 */
const express = require('express');
const cors = require('cors');
const fs = require('fs');
const path = require('path');
const { createLocalizer } = require('./shared/i18n-server');

const PORT = process.env.PORT || 3000;
const CASES_DIR = path.join(__dirname, 'cases');
const RUNTIME_FILE = path.join(__dirname, 'runtime', 'config.json');

const app = express();
app.use(cors());
app.use(express.json({ limit: '10mb' }));
app.use(express.urlencoded({ extended: true, limit: '10mb' }));

// Every case folder, loaded once
const folders = fs.readdirSync(CASES_DIR, { withFileTypes: true })
  .filter(d => d.isDirectory() && fs.existsSync(path.join(CASES_DIR, d.name, 'case.json')))
  .map(d => ({ ...JSON.parse(fs.readFileSync(path.join(CASES_DIR, d.name, 'case.json'), 'utf8')), id: d.name }))
  .map(c => ({ ...c, module: require(path.join(CASES_DIR, c.id, 'router.js')) }));

// ── Published cases: rebuilt whenever the runtime configuration changes ──
const state = { rev: null, enabled: [], cases: [], byId: new Map(), mounts: new Map() };
let runtimeKeys = [];   // variables set from runtime/config.json (removed again if a later version drops them)

function allCases() {
  return folders
    .flatMap(c => (c.virtual
      ? c.module.cases().map(({ router, status, ...meta }) => ({ ...meta, folder: c.id, module: { router, status } }))
      : [{ ...c, folder: c.id }]))
    .sort((a, b) => (a.order ?? 100) - (b.order ?? 100));
}

// Mounted under /<id>; without the trailing slash the front end's relative paths would resolve outside the case
function mountFor(c) {
  const base = `/${c.id}`;
  const mount = express.Router();
  mount.use(base, (req, res, next) => {
    if (req.originalUrl === base || req.originalUrl.startsWith(`${base}?`)) {
      return res.redirect(301, base + '/' + req.originalUrl.slice(base.length));
    }
    next();
  }, c.module.router);
  return mount;
}

function publish(enabled) {
  // Enabled ids are cases or custom demos; the folder id of a virtual case enables all its demos (old ENABLED_CASES)
  const on = c => enabled.length === 0 || enabled.includes(c.id) || enabled.includes(c.folder);
  state.enabled = enabled;
  state.cases = allCases().filter(on);
  state.byId = new Map(state.cases.map(c => [c.id, c]));
  state.mounts = new Map(state.cases.map(c => [c.id, mountFor(c)]));
}

function readRuntime() {
  try {
    return JSON.parse(fs.readFileSync(RUNTIME_FILE, 'utf8'));
  } catch (err) {
    if (err.code !== 'ENOENT') console.error('❌ runtime/config.json no es válido:', err.message);
    return null;
  }
}

async function applyRuntime() {
  const runtime = readRuntime();
  if (!runtime) return;
  const env = runtime.env && typeof runtime.env === 'object' ? runtime.env : {};
  for (const key of runtimeKeys) if (!(key in env)) delete process.env[key];
  for (const [key, value] of Object.entries(env)) process.env[key] = String(value);
  runtimeKeys = Object.keys(env);
  for (const c of folders) {
    if (typeof c.module.reload === 'function') {
      try {
        await c.module.reload();
      } catch (err) {
        console.error(`❌ ${c.id} no pudo recargar su configuración:`, err.message);
      }
    }
  }
  publish(Array.isArray(runtime.enabled) ? runtime.enabled.map(String) : []);
  state.rev = runtime.rev ?? null;
  console.log(`🔄 Configuración aplicada (rev ${state.rev}): ${state.cases.map(c => c.id).join(', ') || 'ningún caso'}`);
}

publish((process.env.ENABLED_CASES || '').split(',').map(s => s.trim()).filter(Boolean));

// Server messages in the page's language: each case may ship cases/<id>/i18n/server.js with its CATALOG
const catalog = {};
for (const c of folders) {
  const file = path.join(CASES_DIR, c.id, 'i18n', 'server.js');
  if (fs.existsSync(file)) Object.assign(catalog, require(file).CATALOG);
}
const localizer = createLocalizer(catalog);
app.use(localizer.middleware);

// Shared front-end helpers (i18n core) for the portal and every case
app.use('/shared', express.static(path.join(__dirname, 'shared'), { index: false }));

// Environment logo and colors (/branding.js, /branding/logo) from Studio Manager
app.use(require('./shared/branding-server').router);

// Each request goes to the case named by its first path segment, if that case is published right now
app.use((req, res, next) => {
  const id = req.path.split('/')[1];
  const mount = id && state.mounts.get(id);
  if (mount) return mount(req, res, next);
  // A case that exists but is off in this environment
  if (id && (folders.some(c => c.id === id && !c.virtual) || allCases().some(c => c.id === id))) {
    return res.status(404).type('text/plain; charset=utf-8').send(`El caso de uso "${id}" no está activo en este ambiente.`);
  }
  next();
});

// Paths that Scaler or external apps used at the root of older containers (push inbox)
app.use((req, res, next) => {
  for (const c of state.cases) {
    if ((c.module.legacyPaths || []).some(prefix => req.path.startsWith(prefix))) return c.module.router(req, res, next);
  }
  next();
});

app.get('/api/cases', (req, res) => {
  // case.json may carry i18n: { "en-US": { name, description }, ... }; Spanish is the base text
  res.json(state.cases.map(({ module, i18n, virtual, folder, ...meta }) => ({
    ...meta,
    ...((i18n || {})[req.lang] || {}),
    path: `/${meta.id}/`,
    status: typeof module.status === 'function' ? module.status() : { ready: true }
  })));
});

app.get('/api/health', (req, res) => {
  res.json({ status: 'online', rev: state.rev, cases: state.cases.map(c => c.id) });
});

// Android (TWA) busca assetlinks.json en la raíz del dominio; lo aporta el inbox si está habilitado
app.get('/.well-known/assetlinks.json', (req, res, next) => {
  const file = path.join(CASES_DIR, 'push-inbox', 'public', '.well-known', 'assetlinks.json');
  if (!state.byId.has('push-inbox') || !fs.existsSync(file)) return next();
  res.sendFile(file);
});

app.use(express.static(path.join(__dirname, 'portal')));

// Studio Manager replaces runtime/config.json (write + rename): watch it and apply each new version
let applying = Promise.resolve();
fs.mkdirSync(path.dirname(RUNTIME_FILE), { recursive: true });
fs.watchFile(RUNTIME_FILE, { interval: 500 }, (curr, prev) => {
  if (curr.mtimeMs !== prev.mtimeMs) applying = applying.then(applyRuntime);
});

applying.then(applyRuntime).then(() => {
  app.listen(PORT, () => {
    console.log(`🚀 Casos de uso en http://localhost:${PORT}`);
    for (const c of state.cases) console.log(`   • ${c.name}: http://localhost:${PORT}/${c.id}/`);
    if (state.cases.length === 0) console.log('   (ningún caso habilitado)');
  });
});
