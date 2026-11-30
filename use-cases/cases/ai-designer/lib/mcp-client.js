/**
 * Minimal client for an MCP server over the streamable HTTP transport (the one `claude mcp add --transport http`
 * uses): JSON-RPC messages POSTed to one URL, answered as plain JSON or as a server-sent event stream.
 * Enough for Inspire Designer's MCP server: initialize, tools/list and tools/call.
 */
const PROTOCOL_VERSION = '2025-03-26';

class McpClient {
  constructor(url, { token = '', timeoutMs = 300000 } = {}) {
    this.url = url;
    this.token = token;
    this.timeoutMs = timeoutMs;
    this.sessionId = null;
    this.nextId = 1;
    this.server = null;
  }

  headers() {
    const h = { 'Content-Type': 'application/json', Accept: 'application/json, text/event-stream' };
    if (this.token) h.Authorization = `Bearer ${this.token}`;
    if (this.sessionId) h['Mcp-Session-Id'] = this.sessionId;
    return h;
  }

  async post(message) {
    const res = await fetch(this.url, {
      method: 'POST', headers: this.headers(), body: JSON.stringify(message),
      signal: AbortSignal.timeout(this.timeoutMs)
    });
    const session = res.headers.get('mcp-session-id');
    if (session) this.sessionId = session;
    const text = await res.text();
    if (!res.ok) throw new Error(`MCP ${res.status}: ${text.slice(0, 300)}`);
    if (message.id === undefined) return null;
    if ((res.headers.get('content-type') || '').startsWith('text/event-stream')) {
      for (const line of text.split('\n')) {
        if (!line.startsWith('data:')) continue;
        const data = JSON.parse(line.slice(5).trim());
        if (data.id === message.id) return data;
      }
      throw new Error('MCP: the event stream ended without an answer');
    }
    return JSON.parse(text);
  }

  async request(method, params = {}) {
    const answer = await this.post({ jsonrpc: '2.0', id: this.nextId++, method, params });
    if (answer.error) throw new Error(`MCP ${method}: ${answer.error.message || JSON.stringify(answer.error)}`);
    return answer.result;
  }

  async connect() {
    const result = await this.request('initialize', {
      protocolVersion: PROTOCOL_VERSION, capabilities: {},
      clientInfo: { name: 'inspire-flex-studio', version: '1.0' }
    });
    this.server = result.serverInfo || {};
    await this.post({ jsonrpc: '2.0', method: 'notifications/initialized' });
    return this.server;
  }

  async listTools() {
    return (await this.request('tools/list')).tools || [];
  }

  /** Runs a tool. Returns { text, isError }: the text parts of its content joined. A tool that fails (as opposed to
   * the protocol) answers isError or a JSON-RPC error; both come back as isError so the agent can react. */
  async callTool(name, args) {
    try {
      const result = await this.request('tools/call', { name, arguments: args || {} });
      const text = (result.content || []).filter(c => c.type === 'text').map(c => c.text).join('\n');
      return { text, isError: !!result.isError };
    } catch (err) {
      return { text: err.message, isError: true };
    }
  }

  /** Runs a tool and returns its whole result ({ content, isError }), binary parts included (production_run_job
   * returns the files it produced as resources with a base64 blob). Protocol errors throw. */
  async callToolResult(name, args) {
    return this.request('tools/call', { name, arguments: args || {} });
  }

  /** Checks that Designer is logged in to ICM and can use the folder of an icm:// or vcs:// location. Without a
   * session Designer still builds the workflow but cannot check it in, so the agent must not start. A folder that
   * does not exist yet is fine: the first check-in creates it. Returns { ok, message }. */
  async checkIcmFolder(location) {
    const folder = String(location).replace(/\/[^/]*$/, '');
    const login = 'Inicia sesión en ICM desde Designer (File › Inspire Content Manager › Login to ICM).';
    // Without a session the server GUID is empty, and every folder (the root too) answers NOT_FOUND
    const settings = await this.callTool('icm_server_settings_get', {});
    if (settings.isError || !/"targetServerGuid"\s*:\s*"[^"]+"/.test(settings.text)) {
      return { ok: false, message: `Designer no tiene sesión en ICM. ${login}` };
    }
    const { text, isError } = await this.callTool('icm_files_list', { location: folder });
    if (!isError && !/"error"/.test(text)) return { ok: true, message: `Designer tiene acceso a ${folder} en ICM` };
    if (/NOT_FOUND/.test(text)) return { ok: true, message: `${folder} se creará en ICM con el primer Check In` };
    return { ok: false, message: `Designer no puede usar ${folder} en ICM. ${login} Detalle: ${text.slice(0, 200)}` };
  }

  async close() {
    if (!this.sessionId) return;
    await fetch(this.url, { method: 'DELETE', headers: this.headers() }).catch(() => {});
    this.sessionId = null;
  }
}

module.exports = { McpClient };
