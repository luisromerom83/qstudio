#!/usr/bin/env node
/**
 * Writes the logo of each Quadient Cloud demo vertical (fictitious brands) to ../cloud-data/logos/ as SVG.
 * Convert to PNG for Content Author with ImageMagick + librsvg:
 *   node tools/build-cloud-logos.js && for f in cloud-data/logos/*.svg; do magick -background none -density 192 "$f" -depth 8 "${f%.svg}.png"; done
 * Brand bands (solid 16×16 PNG per vertical, stretched in the base templates):
 *   magick -size 16x16 "xc:<color>" -depth 8 cloud-data/logos/<Vertical>-band.png
 */
const fs = require('fs');
const path = require('path');

const OUT = path.join(__dirname, '..', 'cloud-data', 'logos');

// Icons are drawn in a 100×100 box, white on the brand color
const icons = {
  // Classic bank: pediment, three columns, base
  bank: `<path d="M50 16 L84 34 H16 Z" fill="#fff"/>
    <rect x="22" y="40" width="9" height="30" rx="2" fill="#fff"/><rect x="45.5" y="40" width="9" height="30" rx="2" fill="#fff"/>
    <rect x="69" y="40" width="9" height="30" rx="2" fill="#fff"/><rect x="16" y="74" width="68" height="9" rx="2" fill="#fff"/>`,
  // Shield with a check mark
  shield: `<path d="M50 14 L80 25 V48 C80 67 67 80 50 87 C33 80 20 67 20 48 V25 Z" fill="#fff"/>
    <path d="M36 50 L46 60 L65 39" fill="none" stroke="currentColor" stroke-width="8" stroke-linecap="round" stroke-linejoin="round"/>`,
  // Lightning bolt
  bolt: `<path d="M57 12 L27 55 H47 L41 88 L74 42 H53 Z" fill="#fff"/>`,
  // Signal waves from a point
  waves: `<circle cx="30" cy="70" r="8" fill="#fff"/>
    <path d="M30 46 A24 24 0 0 1 54 70" fill="none" stroke="#fff" stroke-width="8" stroke-linecap="round"/>
    <path d="M30 26 A44 44 0 0 1 74 70" fill="none" stroke="#fff" stroke-width="8" stroke-linecap="round"/>`,
  // Medical cross with a leaf
  cross: `<path d="M40 16 H60 V40 H84 V60 H60 V84 H40 V60 H16 V40 H40 Z" fill="#fff"/>
    <path d="M50 46 C58 46 62 52 62 58 C54 58 50 54 50 46 Z" fill="currentColor"/>`,
  // Two mountain peaks
  peaks: `<path d="M12 80 L40 30 L56 58 L66 42 L88 80 Z" fill="#fff"/>`
};

const brands = {
  General: { name: 'Andes Group', tagline: 'Servicios integrales', color: '#334155', accent: '#94A3B8', icon: 'peaks' },
  Banking: { name: 'Banco Lumen', tagline: 'Banca y crédito', color: '#1E3A8A', accent: '#D4A017', icon: 'bank' },
  Insurance: { name: 'Amparo Seguros', tagline: 'Protección para tu vida', color: '#0F766E', accent: '#5EEAD4', icon: 'shield' },
  Utilities: { name: 'Kilowa Energía', tagline: 'Luz, gas y agua', color: '#C2410C', accent: '#FDBA74', icon: 'bolt' },
  Telco: { name: 'Onda Telecom', tagline: 'Móvil, internet y TV', color: '#6D28D9', accent: '#C4B5FD', icon: 'waves' },
  HealthCare: { name: 'Salvia Salud', tagline: 'Cuidamos de ti', color: '#15803D', accent: '#86EFAC', icon: 'cross' }
};

const escape = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;');

function svg({ name, tagline, color, accent, icon }) {
  // 600×150: mark on the left, wordmark and tagline on the right
  return `<svg xmlns="http://www.w3.org/2000/svg" width="600" height="150" viewBox="0 0 600 150">
  <g transform="translate(15 15)" color="${color}">
    <rect width="120" height="120" rx="26" fill="${color}"/>
    <rect x="0" y="100" width="120" height="20" rx="0" fill="${accent}" opacity=".9" clip-path="url(#m)"/>
    <clipPath id="m"><rect width="120" height="120" rx="26"/></clipPath>
    <g transform="translate(10 6)">${icons[icon]}</g>
  </g>
  <text x="158" y="80" font-family="Noto Sans, Liberation Sans, Arial, sans-serif" font-size="50" font-weight="700" fill="${color}">${escape(name)}</text>
  <text x="160" y="116" font-family="Noto Sans, Liberation Sans, Arial, sans-serif" font-size="24" fill="#475569">${escape(tagline)}</text>
</svg>
`;
}

fs.mkdirSync(OUT, { recursive: true });
for (const [vertical, brand] of Object.entries(brands)) {
  fs.writeFileSync(path.join(OUT, `${vertical}.svg`), svg(brand));
  console.log(`${vertical}: ${brand.name}`);
}
