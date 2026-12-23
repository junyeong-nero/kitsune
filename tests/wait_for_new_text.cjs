// Run with: node tests/wait_for_new_text.cjs (no browser or npm dependencies).
// #402: a new_only text read counts the text's occurrences and is met only once more occur.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');

(async () => {
  const body = { tagName: 'BODY', innerText: 'Generate report\nConfirmation code' };
  let namedElements = [];
  let listener;
  const context = vm.createContext({
    console, URL, crypto: webcrypto, CSS: { escape: x => x }, setTimeout,
    Event: class { constructor(type, options) { Object.assign(this, { type }, options); } },
    HTMLInputElement: class {}, HTMLTextAreaElement: class {},
    location: { href: 'https://example.test/report' },
    window: { innerWidth: 800, innerHeight: 600, scrollX: 0, scrollY: 0,
      __kitsuneDialogSnapshot: () => '{"dialogs":[]}',
      getComputedStyle: () => ({ display: 'block', visibility: 'visible', getPropertyValue: () => '' }) },
    document: { body, readyState: 'complete', documentElement: { appendChild() {} },
      createElement: () => ({ remove() {} }), querySelector: () => null,
      querySelectorAll: selector => selector.includes('aria-label') ? namedElements : [] },
    browser: { runtime: { onMessage: { addListener: fn => { listener = fn; } },
      sendMessage: () => Promise.resolve(null) } },
  });
  vm.runInContext(fs.readFileSync('extension/content/content.js', 'utf8'), context);
  const send = msg => new Promise(resolve => listener({ action: 'waitForText', timeout: 0, ...msg }, {}, resolve));

  // Without text_seen, the label's text meets the wait and no count is reported.
  const plain = await send({ text: 'code' });
  assert.equal(plain.ok, true);
  assert.equal(plain.text_count, undefined);

  // The first new_only read (text_seen 0) is met by the label and counts it.
  const start = await send({ text: 'code', text_seen: 0 });
  assert.equal(start.ok, true);
  assert.equal(start.text_count, 1);

  // Later reads wait past that occurrence.
  const unmet = await send({ text: 'code', text_seen: 1 });
  assert.equal(unmet.ok, false);
  assert.equal(unmet.text_count, 1);
  assert.equal(unmet.error, 'Timed out after 0ms waiting for new visible text');

  body.innerText += '\nReport ready. Confirmation code: 4A159A';
  const met = await send({ text: 'code', text_seen: 1 });
  assert.equal(met.ok, true);
  assert.equal(met.text_count, 2);

  // text_seen needs text and a non-negative integer.
  for (const msg of [{ text_gone: 'code', text_seen: 0 }, { text: 'code', text_seen: -1 },
                     { text: 'code', text_seen: 1.5 }]) {
    assert.match((await send(msg)).error, /Provide non-empty text/);
  }

  // #815: case-only near-miss diagnosis on final diagnostic poll, keeping matching strictly literal.
  body.innerText = 'SONGS';
  const songsMiss = await send({ text: 'Songs', diagnose: true });
  assert.equal(songsMiss.ok, false);
  assert.equal(songsMiss.matched_as, 'case_mismatch');
  assert.deepEqual(Array.from(songsMiss.case_matches), ['SONGS']);
  assert.match(songsMiss.hint, /"SONGS"/);
  assert.match(songsMiss.hint, /case-sensitive/);

  // Exact match still succeeds with no diagnosis.
  const songsHit = await send({ text: 'SONGS', diagnose: true });
  assert.equal(songsHit.ok, true);
  assert.equal(songsHit.matched_as, undefined);
  assert.equal(songsHit.case_matches, undefined);
  assert.equal(songsHit.hint, undefined);

  // diagnose: false (and omitted) emits no diagnosis.
  for (const extra of [{ diagnose: false }, {}]) {
    const quiet = await send({ text: 'Songs', ...extra });
    assert.equal(quiet.ok, false);
    assert.equal(quiet.matched_as, undefined);
    assert.equal(quiet.case_matches, undefined);
    assert.equal(quiet.hint, undefined);
  }

  // Unrelated text emits no diagnosis.
  const unrelated = await send({ text: 'Albums', diagnose: true });
  assert.equal(unrelated.ok, false);
  assert.equal(unrelated.matched_as, undefined);
  assert.equal(unrelated.case_matches, undefined);
  assert.equal(unrelated.hint, undefined);

  // Another common case mismatch: lowercase query vs Title Case rendered text.
  body.innerText = 'Browse Category';
  const categoryMiss = await send({ text: 'category', diagnose: true });
  assert.equal(categoryMiss.ok, false);
  assert.equal(categoryMiss.matched_as, 'case_mismatch');
  assert.deepEqual(Array.from(categoryMiss.case_matches), ['Category']);

  // Distinct variants are deduplicated and bounded to 3; no surrounding page text leaks.
  body.innerText = 'SECRET_PREFIX SONGS songs SONGS SoNgS sOnGs SECRET_SUFFIX';
  const bounded = await send({ text: 'Songs', diagnose: true });
  assert.equal(bounded.ok, false);
  assert.equal(bounded.matched_as, 'case_mismatch');
  assert.deepEqual(Array.from(bounded.case_matches), ['SONGS', 'songs', 'SoNgS']);
  assert.doesNotMatch(JSON.stringify(bounded), /SECRET_PREFIX|SECRET_SUFFIX/);

  // Unicode case-folding length differences (e.g. 'İ'.toLowerCase().length === 2) do not shift slices.
  body.innerText = 'İstanbul\nSONGS';
  const unicodeSafe = await send({ text: 'Songs', diagnose: true });
  assert.equal(unicodeSafe.ok, false);
  assert.equal(unicodeSafe.matched_as, 'case_mismatch');
  assert.deepEqual(Array.from(unicodeSafe.case_matches), ['SONGS']);

  // Regex metacharacters in text are matched literally (case-insensitively).
  body.innerText = 'Build C++ (V1.0) [BETA] $5^2 \\ foo|bar?';
  const metaMiss = await send({ text: 'c++ (v1.0) [beta] $5^2 \\ foo|bar?', diagnose: true });
  assert.equal(metaMiss.ok, false);
  assert.equal(metaMiss.matched_as, 'case_mismatch');
  assert.deepEqual(Array.from(metaMiss.case_matches), ['C++ (V1.0) [BETA] $5^2 \\ foo|bar?']);

  // text_gone never emits case-only diagnosis (neither when met nor when timed out).
  body.innerText = 'SONGS';
  const goneDifferentCase = await send({ text_gone: 'Songs', diagnose: true });
  assert.equal(goneDifferentCase.ok, true);
  assert.equal(goneDifferentCase.matched_as, undefined);
  assert.equal(goneDifferentCase.case_matches, undefined);
  const goneTimedOut = await send({ text_gone: 'SONGS', diagnose: true });
  assert.equal(goneTimedOut.ok, false);
  assert.equal(goneTimedOut.matched_as, undefined);
  assert.equal(goneTimedOut.case_matches, undefined);

  // text_seen (new_only): do not emit false-positive diagnosis when case-insensitive count <= text_seen.
  body.innerText = 'Confirmation code';
  const seenExactOnly = await send({ text: 'code', text_seen: 1, diagnose: true });
  assert.equal(seenExactOnly.ok, false);
  assert.equal(seenExactOnly.matched_as, undefined);
  assert.equal(seenExactOnly.case_matches, undefined);

  body.innerText = 'Confirmation CODE';
  const seenNotExceeded = await send({ text: 'code', text_seen: 1, diagnose: true });
  assert.equal(seenNotExceeded.ok, false);
  assert.equal(seenNotExceeded.matched_as, undefined);
  assert.equal(seenNotExceeded.case_matches, undefined);

  body.innerText = 'CODE\nCode';
  const seenTwoNotExceeded = await send({ text: 'code', text_seen: 2, diagnose: true });
  assert.equal(seenTwoNotExceeded.ok, false);
  assert.equal(seenTwoNotExceeded.matched_as, undefined);
  assert.equal(seenTwoNotExceeded.case_matches, undefined);

  // text_seen positive controls: case-insensitive occurrences strictly exceed text_seen.
  body.innerText = 'Confirmation CODE';
  const seenZeroMiss = await send({ text: 'code', text_seen: 0, diagnose: true });
  assert.equal(seenZeroMiss.ok, false);
  assert.equal(seenZeroMiss.matched_as, 'case_mismatch');
  assert.deepEqual(Array.from(seenZeroMiss.case_matches), ['CODE']);

  body.innerText = 'Confirmation code\nNew CODE';
  const seenExceeded = await send({ text: 'code', text_seen: 1, diagnose: true });
  assert.equal(seenExceeded.ok, false);
  assert.equal(seenExceeded.matched_as, 'case_mismatch');
  assert.deepEqual(Array.from(seenExceeded.case_matches), ['CODE']);

  // #275 precedence: accessible-name diagnosis wins when both an accessible name and case mismatch exist.
  body.innerText = 'SONGS';
  namedElements = [{
    tagName: 'BUTTON', hidden: false,
    getAttribute: attr => (attr === 'aria-label' ? 'Songs' : null),
    hasAttribute: attr => attr === 'aria-label',
    getBoundingClientRect: () => ({ width: 40, height: 20 }),
  }];
  const nameWins = await send({ text: 'Songs', diagnose: true });
  assert.equal(nameWins.ok, false);
  assert.equal(nameWins.matched_as, 'accessible_name');
  assert.equal(nameWins.name_matches.length, 1);
  assert.equal(nameWins.case_matches, undefined);
  namedElements = [];

  console.log('Wait for new text checks passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
