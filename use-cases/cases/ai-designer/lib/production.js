/**
 * The PDF of a wizard WFD, produced by Designer itself through its MCP server (production_run_job, Designer 18): the
 * job runs like PNetTC on a clone of the WFD as it is in ICM (the last check-in), with the form's data as the input
 * file, and the PDF comes back in the answer (nothing is written to disk). No Scaler needed.
 *
 * The data file has to be one Designer can read: the Studio writes it to the shared folder and passes the path as
 * Designer sees it. The WFD is opened in Designer if it is not, and closed again afterwards.
 */
const { vcsLocation, openDocuments, parse, IcmError } = require('./icm');

const xml = value => String(value).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

/** The output module that produces the document and the module that reads the data file (its dif parameter). */
async function productionModules(mcp, workflowLocation) {
  const { text, isError } = await mcp.callTool('production_config_read', { operation_type: 'list_workflow', workflowLocation });
  const info = parse(text);
  if (isError || !info || !Array.isArray(info.outputs)) {
    throw new IcmError(`Designer no pudo leer los módulos del WFD: ${String(text).slice(0, 300)}`);
  }
  const outputs = info.outputs.filter(o => o.kind === 'production').map(o => o.name);
  // The wizard's WFDs end in a module named Output; the layout is listed as an output too
  const output = outputs.find(n => /^output$/i.test(n)) || outputs.find(n => /output/i.test(n)) || outputs[outputs.length - 1];
  const inputs = (info.parameters || []).filter(p => p.name === 'dif' && p.module);
  const input = inputs.find(p => p.module === 'DataInput') || inputs[0];
  if (!output) throw new IcmError('El WFD no tiene un módulo de salida para producir el PDF.');
  if (!input) throw new IcmError('El WFD no tiene un módulo de entrada que lea un archivo de datos.');
  return { output, input: input.module };
}

function jobXml({ workflow, output, input, dataFile }) {
  return '<?xml version="1.0" encoding="UTF-8"?><ProductionConfig><Jobs><Job>' +
    `<WorkFlow>${xml(workflow)}</WorkFlow><Output>${xml(output)}</Output>` +
    '<Engine>PDF</Engine><DriverConfigType>File</DriverConfigType><DriverConfig><OutputFileName>%n.%e</OutputFileName></DriverConfig>' +
    `<WorkFlowModuleParameters><Parameter ModuleName="${xml(input)}" ParameterName="dif" StringValue="${xml(dataFile)}"/></WorkFlowModuleParameters>` +
    '</Job></Jobs></ProductionConfig>';
}

/** Returns the PDF Buffer of the ICM WFD at location with the data in dataFile (a path as Designer sees it). */
async function producePdf(mcp, { location, dataFile }) {
  const vcs = vcsLocation(location);
  const docs = await openDocuments(mcp);
  let workflow = docs.find(d => d.toLowerCase() === vcs.toLowerCase());
  const opened = !workflow;
  if (opened) {
    const { text, isError } = await mcp.callTool('open_workflow', { location: vcs });
    if (isError || !/success/i.test(text)) throw new IcmError(`Designer no pudo abrir ${vcs}: ${String(text).slice(0, 300)}`);
    workflow = vcs;
  }
  try {
    const { output, input } = await productionModules(mcp, workflow);
    const result = await mcp.callToolResult('production_run_job', {
      workflowLocation: workflow, jobXml: jobXml({ workflow, output, input, dataFile }),
      includeContent: true, maxContentBytes: 20000000, maxMessages: 200
    });
    const content = result.content || [];
    const report = parse(content.filter(c => c.type === 'text').map(c => c.text).join('\n')) || {};
    const file = content.find(c => c.type === 'resource' && c.resource && c.resource.blob &&
      (/pdf/i.test(c.resource.mimeType || '') || /\.pdf$/i.test(c.resource.uri || '')));
    const pdf = file && Buffer.from(file.resource.blob, 'base64');
    if (result.isError || !pdf || pdf.subarray(0, 4).toString() !== '%PDF') {
      const errors = (report.messages || []).filter(m => m.severity !== 'info').map(m => m.text);
      const issues = (report.issues || []).filter(i => i.severity === 'error').map(i => i.message);
      const detail = [...issues, ...errors].slice(0, 5).join(' · ') ||
        (report.error && (report.error.message || report.error)) || report.status || 'sin PDF en la respuesta';
      throw new IcmError(`Designer no generó el PDF (código ${report.exitCode ?? '?'}): ${detail}`);
    }
    return pdf;
  } finally {
    // Production ran on a clone: the document is unchanged, so it closes without questions
    if (opened) await mcp.callTool('close_workflow', { location: workflow }).catch(() => {});
  }
}

/**
 * Dry run of a document open in Designer (validate_workflow, Designer 18.0.212+): static checks (unconnected modules,
 * files that do not load, scripts that do not compile) and a NULL-engine run of every output with the first records
 * of the data, nothing written. Returns { verdict, errors, warnings, findings } (findings: the first ones, without
 * info), or null when this Designer has no such tool or its answer is not understood.
 */
async function validate(mcp, workflowLocation) {
  const { text } = await mcp.callTool('validate_workflow', { workflowLocation, maxRecords: 5, maxMessages: 50 });
  const report = parse(text);
  if (!report || !['ok', 'warnings', 'errors'].includes(report.verdict)) return null;
  const all = (report.findings || []).filter(f => f && (f.severity === 'error' || f.severity === 'fatal' || f.severity === 'warning'));
  const counts = report.findingCounts || {};
  const isError = f => f.severity === 'error' || f.severity === 'fatal';
  return {
    verdict: report.verdict,
    errors: Number.isInteger(counts.error) ? counts.error : all.filter(isError).length,
    warnings: Number.isInteger(counts.warning) ? counts.warning : all.filter(f => !isError(f)).length,
    // Errors first
    findings: [...all.filter(isError), ...all.filter(f => !isError(f))].slice(0, 8).map(f => ({
      severity: isError(f) ? 'error' : 'warning', module: String(f.module || ''), text: String(f.text || f.code || '').slice(0, 300)
    }))
  };
}

module.exports = { producePdf, jobXml, validate };
