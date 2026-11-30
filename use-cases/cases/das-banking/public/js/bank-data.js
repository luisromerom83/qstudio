/**
 * Sample bank of a user: accounts, balances, cards, movements and contacts, always the same for the same user
 * (seeded by the username / Quadient Cloud user id). Shared by the online banking front end (window.BankData)
 * and its server (require), which builds the monthly statements Studio Manager downloads as JSON.
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.BankData = api;
})(typeof self !== "undefined" ? self : this, function () {
  function seededRandom(text) {
    let seed = 0;
    for (const ch of text) seed = (Math.imul(seed, 31) + ch.charCodeAt(0)) | 0;
    return () => {
      seed = (seed + 0x6D2B79F5) | 0;
      let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  const MERCHANTS = [
    { key: "bank.mv.payroll", icon: "briefcase", credit: true, min: 18000, max: 32000, weight: 1 },
    { key: "bank.mv.transferIn", icon: "arrow-down-left", credit: true, min: 500, max: 4000, weight: 2 },
    { text: "Supermercado La Esquina", icon: "cart3", min: 350, max: 2400, weight: 4 },
    { text: "Netflix", icon: "play-btn", min: 199, max: 299, weight: 1 },
    { text: "Amazon", icon: "bag", min: 250, max: 3200, weight: 2 },
    { text: "Uber", icon: "car-front", min: 80, max: 420, weight: 3 },
    { key: "bank.mv.gas", icon: "fuel-pump", min: 600, max: 1200, weight: 2 },
    { key: "bank.mv.electricity", icon: "lightning-charge", min: 450, max: 1300, weight: 1 },
    { key: "bank.mv.pharmacy", icon: "capsule", min: 120, max: 900, weight: 2 },
    { key: "bank.mv.restaurant", icon: "cup-hot", min: 280, max: 1600, weight: 3 },
    { key: "bank.mv.atm", icon: "cash-stack", min: 500, max: 3000, weight: 1 },
    { key: "bank.mv.transferOut", icon: "arrow-up-right", min: 300, max: 5000, weight: 2 }
  ];

  function buildBank(username) {
    const rnd = seededRandom(username);
    const between = (min, max) => Math.round((min + rnd() * (max - min)) * 100) / 100;
    const digits = n => Array.from({ length: n }, () => Math.floor(rnd() * 10)).join("");
    const pick = list => {
      const total = list.reduce((s, m) => s + (m.weight || 1), 0);
      let r = rnd() * total;
      return list.find(m => (r -= m.weight || 1) < 0) || list[0];
    };
    const movements = (count, days, pool) => {
      const today = new Date();
      return Array.from({ length: count }, () => {
        const m = pick(pool);
        const date = new Date(today);
        date.setDate(today.getDate() - Math.floor(rnd() * days));
        return { ...m, date, amount: (m.credit ? 1 : -1) * between(m.min, m.max) };
      }).sort((a, b) => b.date - a.date);
    };

    const checkingNumber = digits(4);
    const accounts = [
      { id: "checking", nameKey: "bank.acct.checking", icon: "wallet2", number: checkingNumber, balance: between(28000, 95000),
        movements: movements(14, 30, MERCHANTS) },
      { id: "savings", nameKey: "bank.acct.savings", icon: "piggy-bank", number: digits(4), balance: between(60000, 250000), rate: "6.5%",
        movements: movements(5, 90, MERCHANTS.filter(m => m.key === "bank.mv.transferIn" || m.key === "bank.mv.transferOut")) },
      { id: "investment", nameKey: "bank.acct.investment", icon: "graph-up-arrow", number: digits(4), balance: between(120000, 480000), rate: "10.2%",
        movements: movements(3, 120, [{ key: "bank.mv.yield", icon: "graph-up", credit: true, min: 600, max: 3500 }]) }
    ];
    const cardLimit = Math.round(between(60000, 180000) / 1000) * 1000;
    const cards = [
      { id: "credit", nameKey: "bank.card.credit", kind: "credit", number: digits(4), limit: cardLimit, used: between(4000, cardLimit * 0.45),
        cutDay: 5 + Math.floor(rnd() * 20), movements: movements(8, 30, MERCHANTS.filter(m => !m.credit && m.key !== "bank.mv.atm")) },
      { id: "debit", nameKey: "bank.card.debit", kind: "debit", number: checkingNumber, account: "checking" }
    ];
    const contacts = ["María González", "Carlos Ramírez", "Ana Torres", "Jorge Méndez", "Lucía Fernández"].map(name => ({
      name, bank: ["Banco del Norte", "Banco Azul", "Finanzas Unidas"][Math.floor(rnd() * 3)], number: digits(4)
    }));
    return { accounts, cards, contacts };
  }

  return { seededRandom, MERCHANTS, buildBank };
});
