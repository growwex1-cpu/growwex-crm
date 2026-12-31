// The browser search (static/js/requirement_search.js) must give the SAME scores and ranking as crm/catalog.py.
const fs = require('fs'), path = require('path'), assert = require('assert');
const S = require('../static/js/requirement_search.js');
const fx = JSON.parse(fs.readFileSync(path.join(__dirname, 'search_fixture.json'), 'utf8'));
let checked = 0;
for (const q of fx.queries) {
  fx.reqs.forEach((r, i) => { assert.strictEqual(S.score(q, r), fx.scores[q][i], `score mismatch q=${JSON.stringify(q)} req=${r.name}`); checked++; });
  assert.deepStrictEqual(S.search(q, fx.reqs, 60).map(r => r.name), fx.ranked[q], `ranking mismatch q=${JSON.stringify(q)}`);
}
console.log(`search parity OK: ${checked} scores + ${fx.queries.length} rankings identical between Python and JavaScript`);
