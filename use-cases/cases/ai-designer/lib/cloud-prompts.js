/**
 * Instructions for the wizard's cloud mode (Content Author in Quadient Cloud). Claude never calls Quadient Cloud: it
 * answers with JSON and the Studio checks it and sends it. The data definitions are fixed (one per vertical): fields
 * the document needs that a vertical lacks go to its free slots (Free.Text1…, Free.Amount1…, Items1[]…), and the
 * form gives each one a meaningful label.
 */

// Free.Text1 … Free.Text20 → "Free.Text1…20"; the slots are many and alike
function compactPaths(vars) {
  const groups = new Map();
  const out = [];
  for (const v of vars) {
    const m = v.path.match(/^(.*?)(\d+)$/);
    if (m && /(^|\.)Free\.|^Items\d\[\]/.test(v.path)) {
      const key = `${m[1]}|${v.type}`;
      if (!groups.has(key)) { groups.set(key, { prefix: m[1], type: v.type, nums: [] }); out.push(groups.get(key)); }
      groups.get(key).nums.push(Number(m[2]));
    } else {
      out.push(v);
    }
  }
  return out.map(g => g.nums
    ? `${g.prefix}${Math.min(...g.nums)}…${Math.max(...g.nums)} (${g.type})`
    : `${g.path} (${g.type}${g.values && g.values.length ? `: ${g.values.join(' | ')}` : ''})`);
}

/** The verticals for the prompt: what they all share once, then each one's own fields. */
function describeCatalog(verticals) {
  const sets = verticals.map(v => new Set(v.variables.map(x => x.path)));
  const shared = verticals.length ? verticals[0].variables.filter(x => sets.every(s => s.has(x.path))) : [];
  const sharedSet = new Set(shared.map(x => x.path));
  return `Fields every vertical has:\n${compactPaths(shared).map(p => `- ${p}`).join('\n')}\n\n` +
    verticals.map(v => {
      const own = v.variables.filter(x => !sharedSet.has(x.path));
      return `Vertical "${v.name}" adds:\n${own.length ? compactPaths(own).map(p => `- ${p}`).join('\n') : '- (nothing)'}`;
    }).join('\n\n');
}

function describeVertical(vertical) {
  return compactPaths(vertical.variables).map(p => `- ${p}`).join('\n');
}

const DATA_RULES = `Data paths are relative to one recipient: nested objects joined with dots, array items written as []
("Customer.FullName", "Items1[].Amount1"). The data definition is FIXED: use only the paths listed, exactly as
written, nested in the same way (objects, arrays of objects).
- Use a vertical's named field whenever one fits the meaning (Account.Balance, Policy.Number, Customer.FullName…).
- For anything else the document needs, take the next unused free slot of the right type: Free.TextN for texts,
  Free.AmountN for money, Free.NumberN for other numbers, Free.DateN for dates, Free.FlagN for yes/no, and the
  arrays Items1[] / Items2[] (columns TextN, NumberN, AmountN, Date1) for table rows. Never use a slot for two
  meanings.
- Include only the fields the document shows or uses; leave the rest out.
- Values follow the field type: Double → JSON number (31250.75, never "$31,250.75"; 12.5 for 12.5 %); Bool → true or
  false; String → text; dates as "YYYY-MM-DD" strings (even in String fields). Arrays get 2 to 5 rows.`;

const FORM_RULES = `"form" presents that data as a friendly form, with this exact shape:
{
  "currency": ISO 4217 code of the amounts (e.g. "MXN", "BRL", "USD"),
  "sections": { "<top-level key of data>": { "label": "...", "icon": "<one emoji>" } },
  "fields":   { "<path>": { "label": "...", "type": "<type>", "options": ["...", "..."] } }
}
Give a section for every top-level key of data. Describe every plain value of data; a free slot's label says what it
means in this document ("Monto aprobado", not "Amount1"). Types: text, longtext, date, number, integer, currency,
percent, email, tel, select (with "options", for values from a short fixed list), boolean. Labels are short, in the
language of the description, in sentence case.`;

/** Proposes the vertical, the data and the form for a description. */
function samplePrompt(verticals, pending = []) {
  return `You design customer communications built in Quadient Content Author (Quadient Cloud). Each vertical is a base
template with a fixed data definition. Given the description of a document, choose the vertical whose fields fit it
best ("General" when none does) and answer ONLY with one JSON object (no Markdown, no comments):
{"vertical": "<name>", "preferred": "<name>", "data": {...}, "form": {...}}
"preferred" is the vertical the document belongs to among ALL verticals, available or not; "vertical" is the best one
among the available ones (described below), used for "data".` + (pending.length ? `
Verticals that exist but are NOT available yet (their base template is not committed): ${pending.join(', ')}.` : '') + `

"data": realistic sample data for the document, in the language of the description, with every value it shows.
${DATA_RULES}

${FORM_RULES}

${describeCatalog(verticals)}`;
}

/** Before a change to a template built before: adds to its data (and form) the fields the change needs. */
function sampleUpdatePrompt(vertical) {
  return `You maintain the data of a customer communication built in Quadient Content Author on the base template
"${vertical.name}", whose data definition is fixed. You receive the document's description, a change the user wants,
the current data and the current form. Decide whether the change needs data the document does not have yet and
answer ONLY with one JSON object (no Markdown, no comments): {"data": ..., "form": ...}.
- Keep every existing field of data with its path and value. Add only the fields the change needs; if it needs none
  (a wording, an order, a style…), return data unchanged.
- form keeps the current entries and describes the new fields too.
${DATA_RULES}

${FORM_RULES}

Fields of "${vertical.name}":
${describeVertical(vertical)}`;
}

const CONTENT_RULES = `Answer ONLY with one JSON object (no Markdown, no comments): {"areas": [{"contentId": "Letter Content", "content": [<blocks>]}]}

The base template already prints the letterhead (logo, sender), the recipient's name and address, the place, date and
reference, and the footer. Write only the body: subject or title if useful, greeting, the message, tables, closing and
signature. Write the texts in the language of the description, in a clear, professional tone.

Blocks (each needs a unique, descriptive "blockName"):
- {"blockType": "Simple", "blockName": "...", "content": [<paragraphs>], "displayRule"?: <rule>, "repeatedBy"?: "<array>"}
- {"blockType": "Section", "blockName": "...", "children": [<blocks>], "displayRule"?: <rule>, "repeatedBy"?: "<array>"}
- {"blockType": "Variant", "blockName": "...", "variableId": "<String path with a value list>",
   "values": [{"value": "<one of its values>", "children": [<blocks>]}]}  (only for fields that list values)
Paragraph: {"paragraphStyle": "<style>", "textAlign"?: "Left"|"Right"|"Center"|"JustifyLeft", "segments": [<segments>]}
Segments:
- {"segmentType": "Text", "text": "...", "modifiers"?: ["Bold"|"Italic"|"Underline"]}
- {"segmentType": "Variable", "variable": "<data path>", "modifiers"?: [...]}
- {"segmentType": "Table", "tableStyle"?: "<table style>", "tableStructure": <table>}  (alone in its paragraph)
Table: {"type": "Simple", "subrows": [<rows>]}; a row: {"type": "Row", "cells": [{"content": [<paragraphs>]}, ...]}
(one cell per column; every row the same number of cells); rows repeated per array item:
{"type": "Repeated", "repeatedBy": "<array path, e.g. Items1>", "rowSet": {"type": "Row", "cells": [...]}}
Inside a repeated row or block, item fields are "<array>[].<field>" (e.g. "Items1[].Amount1").
Display rule (block shown only when true): {"type": "<operator>", "items": [{"type": "variable", "value": "<path>"},
{"type": "value", "value": <string|number|boolean>}]}; operators: equal, more, less, moreequal, lessequal,
contains, isEmpty (one item), with "negation": true to invert. No AND/OR.

Variables print their value as the data holds it (no formatting): put currency symbols and units as text next to them
("$" before an amount). Use only the data paths you are given, exactly as written.`;

/** Writes the body of a new template. */
function templatePrompt(vertical) {
  return `You write the content of customer communications in Quadient Content Author (Quadient Cloud), on the base
template "${vertical.name}". ${CONTENT_RULES}

Paragraph styles (Starter Styles): Normal (body text), Title, Heading, Subheading, Small Paragraph; lists: Bulleting
style, Numbering style. Use no other style names. For emphasis prefer "modifiers" on segments.
Table styles: TableStyle (striped rows), TableStyle 1 (no borders), TableStyle 2 (grey grid).`;
}

function templateTask({ description, sample, form }) {
  return `Document to write:
${description}

Its data (paths and sample values) and what each field means:
${JSON.stringify({ data: sample, form: form && form.fields }, null, 2)}`;
}

/** Changes the body of a template built before: the whole content comes back. */
function editTemplateTask({ description, changes, areas, sample, form }) {
  return `Change this document's content as requested and answer with the WHOLE new content (same JSON shape). Keep
everything the change does not touch exactly as it is.

What the document is:
${description}

Changes requested by the user:
${changes}

Its data (paths and sample values) and what each field means:
${JSON.stringify({ data: sample, form: form && form.fields }, null, 2)}

Current content:
${JSON.stringify({ areas }, null, 2)}`;
}

/** After Content Author refused a content: the error, to fix it. */
function fixTask(error, areas) {
  return `Content Author refused that content with this error:
${error}

Fix the problem and answer with the whole corrected content (same JSON shape). Your previous content:
${JSON.stringify({ areas }, null, 2)}`;
}

/** Takes the JSON object out of the model's answer (tolerates a Markdown fence around it). */
function parseJson(text) {
  const body = String(text).trim().replace(/^```(?:json)?\s*/i, '').replace(/\s*```$/, '');
  const start = body.indexOf('{');
  const end = body.lastIndexOf('}');
  return JSON.parse(start >= 0 && end > start ? body.slice(start, end + 1) : body);
}

module.exports = { samplePrompt, sampleUpdatePrompt, templatePrompt, templateTask, editTemplateTask, fixTask, parseJson };
