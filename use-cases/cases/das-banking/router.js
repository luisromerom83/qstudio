const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { createDasRouter, status, localOnly } = require('../das-inbox/router');
const { seededRandom, MERCHANTS, buildBank } = require('./public/js/bank-data');

/**
 * Online banking
 * --------------
 * A sample online banking portal whose "Statements" section is the Digital Advantage Inbox: same Quadient Cloud
 * application, users and sign-in (Integrated Server-Side Authentication) as das-inbox, with its own front end and
 * session cookie. Balances, accounts, cards and movements are sample data made up from the user (public/js/bank-data.js).
 *
 * POST api/statements (only from inside the container, for Studio Manager) builds monthly checking account
 * statements of the same sample bank as JSON: { users: [{ userId, name, email }], months } -> { statements: [...] }.
 */
const router = createDasRouter({ publicDir: path.join(__dirname, 'public'), cookieName: 'das_bank_sid', cookiePath: '/das-banking' });

// Movement names in Spanish, from the front end's dictionary
function spanishTexts() {
  const sandbox = { window: {} };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, 'public', 'i18n', 'es-MX.js'), 'utf8'), sandbox);
  return sandbox.window.I18N_MESSAGES['es-MX'] || {};
}

const round = n => Math.round(n * 100) / 100;
const isoDate = d => d.toISOString().slice(0, 10);

function statementsFor(user, months, docType) {
  const texts = spanishTexts();
  const userId = String(user.userId);
  const checking = buildBank(userId).accounts.find(a => a.id === 'checking');
  const now = new Date();
  // Closed months, the most recent first; the last one closes with today's balance in the portal
  let closing = checking.balance;
  const list = [];
  for (let back = 1; back <= months; back++) {
    const from = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth() - back, 1));
    const to = new Date(Date.UTC(from.getUTCFullYear(), from.getUTCMonth() + 1, 0));
    const month = isoDate(from).slice(0, 7);
    const rnd = seededRandom(`${userId}|${month}`);
    const between = (min, max) => round(min + rnd() * (max - min));
    const day = () => 1 + Math.floor(rnd() * to.getUTCDate());
    const payroll = MERCHANTS.find(m => m.key === 'bank.mv.payroll');
    const others = MERCHANTS.filter(m => m !== payroll);
    const pick = () => {
      const total = others.reduce((s, m) => s + (m.weight || 1), 0);
      let r = rnd() * total;
      return others.find(m => (r -= m.weight || 1) < 0) || others[0];
    };
    const movements = [15, to.getUTCDate()].map(d => ({ m: payroll, day: d, amount: between(payroll.min, payroll.max) }));
    const count = 10 + Math.floor(rnd() * 9);
    for (let i = 0; i < count; i++) {
      const m = pick();
      movements.push({ m, day: day(), amount: (m.credit ? 1 : -1) * between(m.min, m.max) });
    }
    movements.sort((a, b) => a.day - b.day);
    // Going back from the closing balance can leave the month starting (or dipping) below zero: a card payment on
    // the last day lifts every earlier balance by the same amount and keeps the closing one
    let lowest = 0;
    let running = 0;
    for (const x of movements) lowest = Math.min(lowest, (running += x.amount));
    const startBefore = closing - running;
    const lift = Math.max(0, 3000 - startBefore, 500 - (startBefore + lowest));
    if (lift > 0) movements.push({ m: { text: 'Pago de tarjeta de crédito' }, day: to.getUTCDate(), amount: -round(lift + rnd() * 1500) });
    const net = round(movements.reduce((s, x) => s + x.amount, 0));
    const opening = round(closing - net);
    let balance = opening;
    const transactions = movements.map(x => {
      balance = round(balance + x.amount);
      return {
        date: `${month}-${String(x.day).padStart(2, '0')}`,
        description: x.m.text || texts[x.m.key] || x.m.key,
        type: x.amount >= 0 ? 'abono' : 'cargo',
        amount: Math.abs(x.amount),
        balance
      };
    });
    list.push({
      statementId: `${userId}-${month}`,
      userId,
      customerName: user.name || '',
      email: user.email || '',
      metadata: docType,
      currency: 'MXN',
      account: { type: 'Cuenta de cheques', number: `•••• ${checking.number}` },
      period: { month, from: isoDate(from), to: isoDate(to) },
      openingBalance: opening,
      totalDeposits: round(transactions.filter(t => t.type === 'abono').reduce((s, t) => s + t.amount, 0)),
      totalWithdrawals: round(transactions.filter(t => t.type === 'cargo').reduce((s, t) => s + t.amount, 0)),
      closingBalance: round(closing),
      transactions
    });
    closing = opening;
  }
  return list;
}

router.post('/api/statements', localOnly, (req, res) => {
  const body = req.body || {};
  const users = (Array.isArray(body.users) ? body.users : []).filter(u => u && String(u.userId || '').trim()).slice(0, 200);
  const months = Math.min(24, Math.max(1, parseInt(body.months, 10) || 3));
  if (!users.length) return res.status(400).json({ error: 'Elige al menos un usuario' });
  const name = (process.env.DAS_STATEMENTS_META_NAME || 'DocType').trim();
  const value = (process.env.DAS_STATEMENTS_META_VALUE || 'accstt').trim();
  const docType = name ? { [name]: value } : {};
  res.json({
    generatedAt: new Date().toISOString(),
    months,
    metadata: docType,
    statements: users.flatMap(u => statementsFor(u, months, docType))
  });
});

module.exports = { router, status };
