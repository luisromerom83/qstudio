#!/usr/bin/env node
/**
 * Runs the Designer agent once from a terminal, outside the wizard.
 *
 *   AI_PROVIDER=claude [AI_CLAUDE_TOKEN=...] [AI_CLAUDE_MODEL=sonnet] AI_MCP_URL=http://172.17.0.1:8080/mcp \
 *     node cases/ai-designer/tools/try-agent.js task.json [transcript.jsonl]
 *   AI_PROVIDER=gemini AI_GEMINI_API_KEY=... AI_GEMINI_MODEL=gemini-3.5-flash AI_MCP_URL=... node ...
 *
 * Without AI_CLAUDE_TOKEN, Claude Code uses its own login on this computer.
 * With AI_SAMPLE_DIR (a host folder), the sample JSON is written there so Designer can render pages.
 * AI_SAMPLE_DIR_DESIGNER is that folder as Designer sees it when it runs in a VM (WinApps:
 * \\host.lan\Data\QuadientDemos\shared-folder\ai); without it, Designer is on the host and uses the same path.
 *
 * task.json: { "location": "icm://ai/carta.wfd" (a new name), "localPath": "Z:\\QuadientDemos\\shared-folder\\ai\\carta.wfd"
 *              (where Designer saves it), "description": "...", "sample": { ... } }
 * After the agent saves the local file, it is checked in to "location" as the wizard does.
 * Prints each step; the optional transcript gets every event, tool answers included.
 */
const fs = require('fs');
const path = require('path');
const { McpClient } = require('../lib/mcp-client');
const { runDesignerAgent } = require('../lib/designer-agent');
const { runClaudeAgent } = require('../lib/claude-agent');
const { SYSTEM_PROMPT, buildTask } = require('../lib/prompts');
const icm = require('../lib/icm');

async function main() {
  const [taskFile, transcriptFile] = process.argv.slice(2);
  const env = process.env;
  const provider = env.AI_PROVIDER || 'claude';
  const url = env.AI_MCP_URL;
  if (!taskFile || !url || (provider === 'gemini' && !(env.AI_GEMINI_API_KEY && env.AI_GEMINI_MODEL))) {
    console.error('Uso: AI_PROVIDER=claude|gemini AI_MCP_URL=... node try-agent.js task.json [transcript.jsonl] (ver el encabezado)');
    process.exit(2);
  }
  const task = JSON.parse(fs.readFileSync(taskFile, 'utf8'));
  if (!task.localPath) {
    console.error('task.json necesita "localPath": la ruta local (como la ve Designer) donde guardar el WFD');
    process.exit(2);
  }
  const log = transcriptFile ? fs.createWriteStream(transcriptFile) : null;
  const started = Date.now();
  const elapsed = () => `${((Date.now() - started) / 1000).toFixed(0)}s`.padStart(5);

  const onEvent = e => {
    if (log) log.write(JSON.stringify({ t: Date.now() - started, ...e }) + '\n');
    if (e.type === 'tool') console.log(`${elapsed()} → ${e.name} ${JSON.stringify(e.args).slice(0, 160)}`);
    if (e.type === 'result' && e.isError) console.log(`${elapsed()}   ✕ ${e.text.slice(0, 300).replace(/\s+/g, ' ')}`);
    if (e.type === 'text') console.log(`${elapsed()} 💬 ${e.text.slice(0, 400)}`);
  };
  // The sample JSON goes to a folder Designer can read, such as the environment's shared folder. Designer installed
  // on the host sees it at the same path; in a VM (WinApps or another) it is the VM's path to the shared directory.
  let sampleFile = '';
  if (env.AI_SAMPLE_DIR) {
    const name = `${path.basename(task.location).replace(/\.wfd$/i, '')}.json`;
    fs.writeFileSync(path.join(env.AI_SAMPLE_DIR, name), JSON.stringify(task.sample, null, 2));
    const designerDir = (env.AI_SAMPLE_DIR_DESIGNER || env.AI_SAMPLE_DIR).replace(/[\\/]+$/, '');
    sampleFile = `${designerDir}${designerDir.includes('\\') ? '\\' : '/'}${name}`;
    console.log(`Datos de muestra: ${sampleFile}`);
  }
  const common = { systemPrompt: SYSTEM_PROMPT, task: buildTask({ ...task, sampleFile }), onEvent };

  const mcp = new McpClient(url, { token: env.AI_MCP_TOKEN });
  const server = await mcp.connect();
  console.log(`MCP: ${server.name} ${server.version} · ${provider} ${env.AI_CLAUDE_MODEL || env.AI_GEMINI_MODEL || ''}`);
  try {
    const icm = await mcp.checkIcmFolder(task.location);
    console.log(`${icm.ok ? '✓' : '✕'} ${icm.message}`);
    if (!icm.ok) { process.exitCode = 1; return; }
    const result = provider === 'gemini'
      ? await runDesignerAgent({ ...common, apiKey: env.AI_GEMINI_API_KEY, model: env.AI_GEMINI_MODEL, mcp })
      : await runClaudeAgent({ ...common, token: env.AI_CLAUDE_TOKEN, model: env.AI_CLAUDE_MODEL, mcpUrl: url,
                               mcpToken: env.AI_MCP_TOKEN });
    console.log(`\nTerminó en ${elapsed().trim()}: ${result.turns} turnos, ${result.calls} llamadas, ` +
      `${result.usage.prompt} tokens de entrada, ${result.usage.output} de salida` +
      (result.costUsd ? ` (equivale a US$${result.costUsd.toFixed(2)} en precios de API)` : ''));
    console.log(result.text);
    const { version } = await icm.checkinNew(mcp, { location: task.location, localPath: task.localPath,
      comment: `try-agent: ${task.description}`.slice(0, 500) });
    console.log(`Check In: ${task.location}, versión ${version}`);
  } finally {
    await mcp.close();
    if (log) log.end();
  }
}

main().catch(err => { console.error(err.message); process.exit(1); });
