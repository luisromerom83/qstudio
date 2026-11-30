/**
 * Check-out and check-in of the wizard's WFDs through Designer's MCP server (icm_files_* tools, Designer 17.6 MCP
 * with ICM write support). The Studio runs them itself, before and after the agent, so the agent only edits.
 *
 * Tested behaviour of Designer:
 * - A new WFD is saved to a local file (save_workflow refuses icm:// targets) and checked in with sourcePath; that
 *   local document can be closed right after without a dialog.
 * - An ICM WFD open in Designer is checked out in place, edited, and checked in without sourcePath (Designer saves
 *   it). It stays open read-only. With Designer 17.6, closing it then asked "Save changes?" in a modal dialog that
 *   blocked every MCP call, so the build and edit flows never close it. Designer 18 answers its own dialogs, so
 *   deleteFile does close it before the delete (ICM refuses to delete an open document).
 */

/** icm://ai/x.wfd → vcs://ai/x.wfd: the location Designer lists for an ICM document it opened. */
const vcsLocation = location => String(location).replace(/^icm:\/\//i, 'vcs://');

// The leading JSON object of a tool answer: some answers append a sentence right after it
// ('{"status":"ok",...}Checked out; the workflow stays open...')
function parse(text) {
  const s = String(text).trimStart();
  if (!s.startsWith('{')) return null;
  let depth = 0;
  let inString = false;
  for (let i = 0; i < s.length; i++) {
    const ch = s[i];
    if (inString) {
      if (ch === '\\') i++;
      else if (ch === '"') inString = false;
    } else if (ch === '"') inString = true;
    else if (ch === '{') depth++;
    else if (ch === '}' && --depth === 0) {
      try {
        return JSON.parse(s.slice(0, i + 1));
      } catch (_) {
        return null;
      }
    }
  }
  return null;
}

class IcmError extends Error {}

async function call(mcp, name, args) {
  const { text, isError } = await mcp.callTool(name, args);
  const json = parse(text);
  if (isError || (json && json.error) || (json && json.status && json.status !== 'ok')) {
    const detail = (json && json.error && (json.error.message || json.error.code)) || (json && json.status) || text;
    throw new IcmError(`${name}: ${String(detail).slice(0, 300)}`);
  }
  return { text, json };
}

/** The GUID of the ICM server Designer is logged in to; every ICM write must name it. */
async function serverGuid(mcp) {
  const { json } = await call(mcp, 'icm_server_settings_get', {});
  const guid = json && json.targetServerGuid;
  if (!guid) {
    throw new IcmError('Designer no tiene sesión en ICM (File › Inspire Content Manager › Login to ICM).');
  }
  return guid;
}

/** Locations of the documents open in Designer. */
async function openDocuments(mcp) {
  const { text } = await call(mcp, 'query_workflows', {});
  return text.split('\n').slice(1).map(l => l.trim()).filter(Boolean);
}

/** Puts a new WFD, saved by Designer at localPath, into ICM, then closes that local copy (the ICM file is what
 * production and later edits use). Returns { version }. */
async function checkinNew(mcp, { location, localPath, comment }) {
  const guid = await serverGuid(mcp);
  await call(mcp, 'icm_files_checkin', {
    location, sourcePath: localPath, comment, expectedServerGuid: guid, createMissingDirectories: true
  });
  const docs = await openDocuments(mcp).catch(() => []);
  const local = docs.find(d => d.replace(/\\/g, '/').toLowerCase() === localPath.replace(/\\/g, '/').toLowerCase());
  if (local) await mcp.callTool('close_workflow', { location: local });
  return { version: await headVersion(mcp, location).catch(() => null) };
}

async function status(mcp, location) {
  const { json } = await call(mcp, 'icm_files_status', { location: vcsLocation(location) });
  if (!json) throw new IcmError('icm_files_status: respuesta inesperada');
  return json;
}

async function headVersion(mcp, location) {
  return (await status(mcp, location)).versionId;
}

/** Opens an ICM WFD in Designer (unless it is open) and checks it out for the current user, so the agent can edit
 * it. Returns { workflowLocation, version, guid }. A file already checked out by this user (an earlier edit that
 * failed) is reused as it is. */
async function checkoutForEdit(mcp, location) {
  const vcs = vcsLocation(location);
  const guid = await serverGuid(mcp);
  const docs = await openDocuments(mcp);
  let workflowLocation = docs.find(d => d.toLowerCase() === vcs.toLowerCase());
  if (!workflowLocation) {
    await call(mcp, 'open_workflow', { location: vcs });
    workflowLocation = vcs;
  }
  const st = await status(mcp, vcs);
  if (st.checkedOutBy && !st.checkedOutByCurrentUser) {
    throw new IcmError(`${vcs} está en Check Out por ${st.checkedOutBy}; tiene que hacer el Check In o deshacerlo.`);
  }
  if (!st.checkedOutByCurrentUser) {
    const { text, json } = await mcp.callTool('icm_files_checkout', {
      location: vcs, expectedVersion: st.versionId, expectedServerGuid: guid
    }).then(r => ({ ...r, json: parse(r.text) }));
    const ok = json && json.status === 'ok';
    if (!ok && !/already_checked_out/.test(text)) throw new IcmError(`icm_files_checkout: ${text.slice(0, 300)}`);
  }
  return { workflowLocation, version: st.versionId, guid };
}

/** Publishes the checked-out document that is open in Designer. Returns { version } (the new head). */
async function checkinEdit(mcp, { location, version, guid, comment }) {
  const vcs = vcsLocation(location);
  await call(mcp, 'icm_files_checkin', { location: vcs, expectedVersion: version, expectedServerGuid: guid, comment });
  return { version: await headVersion(mcp, vcs).catch(() => null) };
}

/** The state of a file before a maintenance write: { versionId, previewSha256, checkedOutBy, referencedBy, … }. The
 * preview is bound to that state: a write with a stale one is refused, so it is read right before each write. */
async function impact(mcp, vcs) {
  const { json } = await call(mcp, 'icm_files_impact', { location: vcs });
  if (!json || !json.previewSha256) throw new IcmError('icm_files_impact: respuesta inesperada');
  return json;
}

/** true when ICM keeps a deleted file under that name: a new file cannot take it (the check-in answers SOFT_DELETED),
 * and icm_files_list does not show it. */
async function isSoftDeleted(mcp, location) {
  const { text, json } = await mcp.callTool('icm_files_status', { location: vcsLocation(location) })
    .then(r => ({ ...r, json: parse(r.text) }));
  return !!(json && json.softDeleted) || /SOFT_DELETED/.test(text);
}

/**
 * Deletes a WFD from ICM the recoverable way (soft delete: ICM keeps its history and can restore it). Designer 18 MCP:
 * the file must be closed in Designer and not checked out, so the Studio closes it (Designer answers its own
 * "submit your changes?" question with "Leave Checked Out") and drops this user's checkout, which a failed edit
 * leaves. Returns { deleted: true } or { deleted: false, missing: true } when ICM no longer has it.
 */
async function deleteFile(mcp, location) {
  const vcs = vcsLocation(location);
  const guid = await serverGuid(mcp);
  const st = parse((await mcp.callTool('icm_files_status', { location: vcs })).text);
  if (!st || st.error || st.softDeleted || !st.versionId) return { deleted: false, missing: true };
  if (st.checkedOutBy && !st.checkedOutByCurrentUser) {
    throw new IcmError(`${vcs} está en Check Out por ${st.checkedOutBy}; tiene que hacer el Check In o deshacerlo.`);
  }
  const docs = await openDocuments(mcp);
  const open = docs.find(d => d.toLowerCase() === vcs.toLowerCase());
  if (open) await call(mcp, 'close_workflow', { location: open });
  if (st.checkedOutByCurrentUser) {
    const before = await impact(mcp, vcs);
    await call(mcp, 'icm_files_undo_checkout', { location: vcs, expectedVersion: before.versionId,
      expectedServerGuid: guid, previewSha256: before.previewSha256, confirm: true });
  }
  const preview = await impact(mcp, vcs);
  const users = (preview.referencedBy || []).map(r => (r && (r.location || r.name)) || r).filter(Boolean);
  if (users.length) throw new IcmError(`No se borra ${vcs}: lo usan ${users.slice(0, 5).join(', ')}.`);
  await call(mcp, 'icm_files_delete', { location: vcs, expectedVersion: preview.versionId, expectedServerGuid: guid,
    previewSha256: preview.previewSha256, confirm: true });
  return { deleted: true };
}

module.exports = { vcsLocation, serverGuid, openDocuments, parse, checkinNew, checkoutForEdit, checkinEdit,
  isSoftDeleted, deleteFile, IcmError };
