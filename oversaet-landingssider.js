// escort5-auto/oversaet-landingssider.js
// Oversætter "Tekst under annoncerne" (brødteksten, #409) på landingssider til svensk og engelsk via Billboards API (#274).
// Overskriver aldrig en tekst der allerede findes. Uden --apply skrives kun en gennemgang til en JSON-fil.
// Brug: node oversaet-landingssider.js            (gennemgang)
//       node oversaet-landingssider.js --apply    (skriver til Billboard)

import 'dotenv/config';
import fs from 'fs';
import minimist from 'minimist';
import fetch from 'node-fetch';
import { assertRequiredEnv } from './security.js';

const args = minimist(process.argv.slice(2));
const ANVEND = args.apply === true;
const SPROG = { sv: 'svensk', en: 'engelsk' };
const OUTPUT = 'oversaettelser-landingssider.json';

assertRequiredEnv(['BILLBOARD_API_KEY', 'ANTHROPIC_API_KEY']);
const SITE = process.env.SITE_URL || 'https://escort5.dk/';

function apiUrl(sti) {
  return new URL('/api/ext/v1/topics' + sti, SITE);
}

function apiHeaders() {
  return { Authorization: 'Bearer ' + process.env.BILLBOARD_API_KEY, 'Content-Type': 'application/json' };
}

async function apiFetch(url, options = {}) {
  const res = await fetch(url, { ...options, headers: { ...apiHeaders(), ...(options.headers || {}) } });
  if (!res.ok) throw new Error('Billboard API HTTP ' + res.status + ' ' + res.statusText + ' ved ' + url + ' - ' + (await res.text().catch(() => '')).slice(0, 300));
  return res.status === 204 ? null : res.json();
}

async function oversaet(dansk, sprogKode) {
  const prompt = `Oversæt denne HTML-tekst fra dansk til ${SPROG[sprogKode]}.
Regler:
- Bevar alle HTML-tags og deres rækkefølge præcis. Ændr ikke tags, links eller attributter.
- Oversæt kun tekst, ikke navne på sider eller produkter.
- Byer: ${sprogKode === 'sv' ? 'København skrives Köpenhamn og Århus skrives Århus' : 'København skrives Copenhagen og Århus skrives Aarhus'}.
- Ingen forklaring, ingen markdown, ingen kodeblokke. Returner kun den oversatte HTML.

Teksten:
${dansk}`;

  const res = await fetch('https://api.anthropic.com/v1/messages', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'x-api-key': process.env.ANTHROPIC_API_KEY,
      'anthropic-version': '2023-06-01',
    },
    body: JSON.stringify({
      model: 'claude-sonnet-4-6',
      max_tokens: 8000,
      messages: [{ role: 'user', content: prompt }],
    }),
  });
  if (!res.ok) throw new Error('Claude API HTTP fejl: ' + res.status + ' ' + res.statusText);
  const data = await res.json();
  if (data.error) throw new Error('Claude API fejl: ' + data.error.message);
  return data.content.map(b => b.text || '').join('').trim();
}

(async () => {
  try {
    const sider = await apiFetch(apiUrl('?category=LandingPage'));
    const gennemgang = [];

    for (const side of sider) {
      const detaljer = await apiFetch(apiUrl('/' + side.topicGuid));
      const danskBody = (detaljer.texts?.da?.body || '').trim();
      if (!danskBody) continue;

      for (const sprogKode of Object.keys(SPROG)) {
        if ((detaljer.texts?.[sprogKode]?.body || '').trim()) {
          console.log(`  Springer over ${side.topicId} (${sprogKode}): findes allerede`);
          continue;
        }
        console.log(`Oversætter ${side.topicId} til ${sprogKode}...`);
        const oversat = await oversaet(danskBody, sprogKode);
        gennemgang.push({ topicGuid: side.topicGuid, topicId: side.topicId, sprog: sprogKode, body: oversat });
      }
    }

    fs.writeFileSync(OUTPUT, JSON.stringify(gennemgang, null, 2), 'utf8');
    console.log(`\n${gennemgang.length} oversættelse(r) gemt i ${OUTPUT} – læs dem igennem før --apply.`);

    if (!ANVEND) {
      console.log('Ingen ændringer skrevet til Billboard. Kør med --apply for at gemme.');
      return;
    }

    for (const o of gennemgang) {
      await apiFetch(apiUrl('/' + o.topicGuid), {
        method: 'PUT',
        body: JSON.stringify({ texts: { [o.sprog]: { body: o.body } } }),
      });
      console.log(`  OK: ${o.topicId} (${o.sprog}) gemt`);
    }
    console.log('Færdig.');
  } catch (err) {
    console.error('\nFejl: ' + err.message);
    process.exit(1);
  }
})();
