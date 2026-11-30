/**
 * Claude Code as the agent that drives Inspire Designer: runs `claude -p` with Designer's MCP server as its only
 * tools and turns its stream-json output into the same events as the Gemini agent (designer-agent.js).
 * Each Studio user signs in with their own token (`claude setup-token`); without one, the CLI's own login is used.
 */
const { spawn } = require('child_process');
const os = require('os');

const SERVER = 'designer';
const TOOL_PREFIX = `mcp__${SERVER}__`;

/**
 * Same contract as runDesignerAgent: onEvent gets {type: 'tool'|'result'|'text'|'usage'|'image', ...};
 * resolves to { text, turns, calls, usage, costUsd }. An 'image' event ({ name, mediaType, data } in base64) comes
 * with tool results that carry one, such as a page rendered by produce_workflow. Aborting `signal` stops the run.
 */
function runClaudeAgent({ token = '', model = '', mcpUrl, mcpToken = '', systemPrompt, task, maxTurns = 120,
                          onEvent = () => {}, command = 'claude', signal }) {
  const server = { type: 'http', url: mcpUrl, ...(mcpToken ? { headers: { Authorization: `Bearer ${mcpToken}` } } : {}) };
  const args = [
    '-p', task,
    '--system-prompt', systemPrompt,
    '--mcp-config', JSON.stringify({ mcpServers: { [SERVER]: server } }), '--strict-mcp-config',
    // Designer's tools only: no shell, files or web
    '--tools', '', '--allowedTools', `mcp__${SERVER}`,
    '--setting-sources', '', '--disable-slash-commands', '--no-session-persistence',
    '--output-format', 'stream-json', '--verbose', '--max-turns', String(maxTurns),
    ...(model ? ['--model', model] : [])
  ];
  // Wait for Designer's MCP server before the first turn: otherwise Claude may start without its tools
  const env = { ...process.env, MCP_CONNECTION_NONBLOCKING: 'false' };
  if (token) env.CLAUDE_CODE_OAUTH_TOKEN = token;

  return new Promise((resolve, reject) => {
    // A neutral working directory: no project CLAUDE.md or settings get in
    const child = spawn(command, args, { cwd: os.tmpdir(), env, stdio: ['ignore', 'pipe', 'pipe'], signal });
    let buffer = '';
    let stderr = '';
    let calls = 0;
    let final = null;
    let failure = null;
    const names = new Map();   // tool_use id -> tool name, to label its result

    const handle = (line) => {
      let e;
      try { e = JSON.parse(line); } catch (_) { return; }
      if (e.type === 'system' && e.subtype === 'init') {
        const server = (e.mcp_servers || []).find(s => s.name === SERVER);
        if (!server || server.status !== 'connected') {
          failure = new Error(`Claude Code no pudo conectarse con el servidor MCP de Designer (${mcpUrl}): ` +
            `${server ? server.status : 'sin servidor'}`);
          child.kill();
        }
      } else if (e.type === 'assistant' || e.type === 'user') {
        for (const c of (e.message && e.message.content) || []) {
          if (c.type === 'tool_use') {
            calls++;
            const name = c.name.startsWith(TOOL_PREFIX) ? c.name.slice(TOOL_PREFIX.length) : c.name;
            names.set(c.id, name);
            onEvent({ type: 'tool', name, args: c.input || {} });
          } else if (c.type === 'tool_result') {
            const text = Array.isArray(c.content)
              ? c.content.filter(p => p.type === 'text').map(p => p.text).join('\n')
              : String(c.content || '');
            const name = names.get(c.tool_use_id) || '';
            onEvent({ type: 'result', name, isError: !!c.is_error, text });
            for (const part of Array.isArray(c.content) ? c.content : []) {
              if (part.type === 'image' && part.source && part.source.data) {
                onEvent({ type: 'image', name, mediaType: part.source.media_type || 'image/png', data: part.source.data });
              }
            }
          } else if (c.type === 'text' && c.text.trim() && e.type === 'assistant') {
            onEvent({ type: 'text', text: c.text.trim() });
          }
        }
      } else if (e.type === 'result') {
        final = e;
      }
    };

    child.stdout.on('data', chunk => {
      buffer += chunk;
      let nl;
      while ((nl = buffer.indexOf('\n')) >= 0) {
        handle(buffer.slice(0, nl));
        buffer = buffer.slice(nl + 1);
      }
    });
    child.stderr.on('data', chunk => { stderr += chunk; });
    child.on('error', err => reject(err.code === 'ENOENT' ? new Error('Claude Code no está instalado en este contenedor')
      : err.name === 'AbortError' ? new Error('Construcción cancelada') : err));
    child.on('close', code => {
      if (buffer.trim()) handle(buffer);
      if (failure) return reject(failure);
      if (!final) return reject(new Error(`Claude Code terminó sin resultado (código ${code}): ${stderr.trim().slice(0, 400)}`));
      const u = final.usage || {};
      const usage = {
        prompt: (u.input_tokens || 0) + (u.cache_creation_input_tokens || 0) + (u.cache_read_input_tokens || 0),
        output: u.output_tokens || 0
      };
      onEvent({ type: 'usage', turn: final.num_turns, ...usage });
      if (final.is_error || final.subtype !== 'success') {
        const why = final.subtype === 'error_max_turns' ? `no terminó en ${maxTurns} turnos` : (final.result || final.subtype);
        return reject(new Error(`Claude Code: ${why}`));
      }
      if (calls === 0) {
        return reject(new Error(`Claude terminó sin usar las herramientas de Designer: ${(final.result || '').slice(0, 300)}`));
      }
      resolve({ text: final.result || '', turns: final.num_turns, calls, usage, costUsd: final.total_cost_usd });
    });
  });
}

/** One answer from Claude without tools (e.g. sample data as JSON). Resolves to the answer's text. */
function askClaude({ token = '', model = '', systemPrompt, prompt, command = 'claude', timeoutMs = 120000, signal }) {
  const args = ['-p', prompt, '--system-prompt', systemPrompt, '--tools', '', '--strict-mcp-config',
    '--setting-sources', '', '--disable-slash-commands', '--no-session-persistence', '--max-turns', '1',
    '--output-format', 'json', ...(model ? ['--model', model] : [])];
  const env = { ...process.env };
  if (token) env.CLAUDE_CODE_OAUTH_TOKEN = token;
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, { cwd: os.tmpdir(), env, stdio: ['ignore', 'pipe', 'pipe'], timeout: timeoutMs, signal });
    let out = '';
    let stderr = '';
    child.stdout.on('data', chunk => { out += chunk; });
    child.stderr.on('data', chunk => { stderr += chunk; });
    child.on('error', err => reject(err.code === 'ENOENT' ? new Error('Claude Code no está instalado en este contenedor')
      : err.name === 'AbortError' ? new Error('Construcción cancelada') : err));
    child.on('close', code => {
      if (signal && signal.aborted) return reject(new Error('Construcción cancelada'));
      let result;
      try { result = JSON.parse(out); } catch (_) {
        return reject(new Error(`Claude Code terminó sin resultado (código ${code}): ${(stderr || out).trim().slice(0, 400)}`));
      }
      if (result.is_error) return reject(new Error(`Claude Code: ${result.result || result.subtype}`));
      resolve(String(result.result || ''));
    });
  });
}

module.exports = { runClaudeAgent, askClaude };
