/**
 * Gemini as the agent that drives Inspire Designer: it gets the MCP server's tools as function declarations and
 * calls them, turn after turn, until it has built and saved the workflow. Plain REST (generateContent), no SDK.
 */
const GEMINI_API = 'https://generativelanguage.googleapis.com/v1beta';
// A tool answer longer than this is cut: skills and schemas can be very long and every turn resends the history
const MAX_TOOL_TEXT = 40000;

// JSON Schema keywords Gemini's function declarations accept (parametersJsonSchema); the rest are dropped
const SCHEMA_KEYWORDS = new Set([
  '$defs', '$ref', 'type', 'format', 'title', 'description', 'enum', 'items', 'prefixItems', 'minItems', 'maxItems',
  'minimum', 'maximum', 'minLength', 'maxLength', 'anyOf', 'oneOf', 'properties', 'additionalProperties', 'required'
]);

/** Rewrites an MCP tool's input schema into the subset Gemini accepts: const becomes a one-value enum, allOf is
 * merged into its parent, conditionals (if/then/else/not) are dropped. */
function toGeminiSchema(schema) {
  if (Array.isArray(schema)) return schema.map(toGeminiSchema);
  if (!schema || typeof schema !== 'object') return schema;
  let s = { ...schema };
  if (Array.isArray(s.allOf)) {
    for (const part of s.allOf) {
      if (!part || typeof part !== 'object') continue;
      s.properties = { ...(s.properties || {}), ...(part.properties || {}) };
      s.required = [...new Set([...(s.required || []), ...(part.required || [])])];
      if (!s.type && part.type) s.type = part.type;
    }
    delete s.allOf;
  }
  if ('const' in s && (typeof s.const === 'string' || typeof s.const === 'number')) s.enum = [s.const];
  const out = {};
  for (const [key, value] of Object.entries(s)) {
    if (!SCHEMA_KEYWORDS.has(key)) continue;
    if (key === 'properties' || key === '$defs') {
      out[key] = Object.fromEntries(Object.entries(value || {}).map(([k, v]) => [k, toGeminiSchema(v)]));
    } else if (key === 'enum') {
      const values = value.filter(v => typeof v === 'string' || typeof v === 'number');
      if (values.length) out.enum = values;
    } else if (key === 'required') {
      if (Array.isArray(value) && value.length) out.required = value;
    } else {
      out[key] = typeof value === 'object' ? toGeminiSchema(value) : value;
    }
  }
  return out;
}

async function generate({ apiKey, model, body }) {
  for (let attempt = 0; ; attempt++) {
    const res = await fetch(`${GEMINI_API}/models/${encodeURIComponent(model)}:generateContent`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'x-goog-api-key': apiKey },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(300000)
    });
    if (res.ok) return res.json();
    const text = await res.text();
    let error = {};
    try { error = JSON.parse(text).error || {}; } catch (_) { /* raw text */ }
    const detail = error.message || text;
    // Rate limits and overloaded model: wait (as long as Gemini asks, for a per-minute quota) and retry. A quota of 0
    // (model outside the key's plan) or a daily one doesn't clear in minutes, so it fails at once
    const retryInfo = (error.details || []).find(d => d.retryDelay);
    const lasting = /limit: 0\b|per ?day|PerDay/i.test(detail);
    if ((res.status === 429 || res.status >= 500) && attempt < 6 && !lasting) {
      const asked = retryInfo ? parseFloat(retryInfo.retryDelay) * 1000 : 0;
      await new Promise(r => setTimeout(r, Math.min(Math.max(asked, 2000 * 2 ** attempt), 70000)));
      continue;
    }
    throw new Error(`Gemini ${res.status}: ${detail.slice(0, 400)}`);
  }
}

/**
 * Runs the agent until Gemini answers without calling tools, or maxTurns is reached.
 * onEvent receives {type: 'tool', name, args} before a call, {type: 'result', name, isError, text} after it,
 * {type: 'text', text} for what Gemini says along the way, and {type: 'usage', ...} per turn.
 * Returns { text, turns, calls, usage }.
 */
async function runDesignerAgent({ apiKey, model, mcp, systemPrompt, task, maxTurns = 80, onEvent = () => {} }) {
  const tools = await mcp.listTools();
  const declarations = tools.map(t => ({
    name: t.name,
    description: t.description || '',
    parametersJsonSchema: toGeminiSchema(t.inputSchema || { type: 'object' })
  }));
  const contents = [{ role: 'user', parts: [{ text: task }] }];
  const usage = { prompt: 0, output: 0 };
  let calls = 0;

  for (let turn = 1; turn <= maxTurns; turn++) {
    const answer = await generate({
      apiKey, model, body: {
        systemInstruction: { parts: [{ text: systemPrompt }] },
        contents,
        tools: [{ functionDeclarations: declarations }],
        toolConfig: { functionCallingConfig: { mode: 'AUTO' } }
      }
    });
    const meta = answer.usageMetadata || {};
    usage.prompt += meta.promptTokenCount || 0;
    usage.output += (meta.candidatesTokenCount || 0) + (meta.thoughtsTokenCount || 0);
    onEvent({ type: 'usage', turn, prompt: meta.promptTokenCount || 0, output: meta.candidatesTokenCount || 0 });

    const candidate = (answer.candidates || [])[0];
    if (!candidate || !candidate.content) {
      throw new Error(`Gemini no devolvió respuesta (${candidate ? candidate.finishReason : 'sin candidatos'})`);
    }
    // The model's turn goes back unchanged: Gemini 3 needs its thought signatures in the history
    contents.push(candidate.content);
    const parts = candidate.content.parts || [];
    const text = parts.filter(p => p.text && !p.thought).map(p => p.text).join('\n').trim();
    if (text) onEvent({ type: 'text', text });

    const functionCalls = parts.filter(p => p.functionCall).map(p => p.functionCall);
    if (!functionCalls.length) return { text, turns: turn, calls, usage };

    const responses = [];
    for (const call of functionCalls) {
      calls++;
      onEvent({ type: 'tool', name: call.name, args: call.args || {} });
      const result = await mcp.callTool(call.name, call.args || {});
      onEvent({ type: 'result', name: call.name, isError: result.isError, text: result.text });
      const shown = result.text.length > MAX_TOOL_TEXT
        ? `${result.text.slice(0, MAX_TOOL_TEXT)}\n[... truncated ${result.text.length - MAX_TOOL_TEXT} characters]`
        : result.text;
      responses.push({
        functionResponse: {
          ...(call.id ? { id: call.id } : {}),
          name: call.name,
          response: result.isError ? { error: shown } : { output: shown }
        }
      });
    }
    contents.push({ role: 'user', parts: responses });
  }
  throw new Error(`El agente no terminó en ${maxTurns} turnos`);
}

module.exports = { runDesignerAgent, toGeminiSchema };
