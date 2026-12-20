// Run with: node tests/pointer_capture.cjs (no browser or npm dependencies).
// #721: a page may capture Kitsune's synthetic pointer. Firefox's setPointerCapture threw
// NotFoundError ("Invalid pointer id") for it, which stopped the page's pointerdown handler. While a
// click, hover or drag runs, the page's Element.prototype accepts the synthetic id, and the pointer
// events go to the capturing element; afterwards the native methods are back. This page has no
// page script, as under a CSP that blocks Kitsune's, so the shims are (identity) Firefox exports.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');

class MouseEvent extends Event {
  constructor(type, init = {}) {
    super(type, init);
    const { bubbles, cancelable, composed, ...rest } = init;
    Object.assign(this, rest);
  }
}

// The page's document: Kitsune's content script listens on it in the capture phase.
const documentEvents = new EventTarget();

class Element extends EventTarget {
  constructor(id, rect) {
    super();
    Object.assign(this, { tagName: 'DIV', id, textContent: id, isConnected: true, draggable: false, rect, events: [] });
    for (const type of ['pointerover', 'pointerdown', 'pointermove', 'pointerup', 'gotpointercapture',
      'lostpointercapture', 'mousedown', 'mousemove', 'mouseup', 'click']) {
      this.addEventListener(type, event => this.events.push([event.type, event.clientX, event.clientY]));
    }
  }
  // Firefox's native methods for a pointer it does not track.
  setPointerCapture(pointerId) { throw new DOMException(`Invalid pointer id ${pointerId}`, 'NotFoundError'); }
  releasePointerCapture(pointerId) { throw new DOMException(`Invalid pointer id ${pointerId}`, 'NotFoundError'); }
  hasPointerCapture() { return false; }
  // As the DOM's capture phase would, the document sees the shim's announcement with this element
  // first in its path.
  dispatchEvent(event) {
    if (event.type !== '__kitsunePointerCaptured') return super.dispatchEvent(event);
    Object.defineProperty(event, 'composedPath', { value: () => [this] });
    return documentEvents.dispatchEvent(event);
  }
  getAttribute() { return null; }
  hasAttribute() { return false; }
  matches() { return false; }
  closest() { return null; }
  getClientRects() { return [{}]; }
  scrollIntoView() {}
  getBoundingClientRect() { return this.rect; }
}
const NATIVE = Object.fromEntries(['setPointerCapture', 'releasePointerCapture', 'hasPointerCapture']
  .map(name => [name, Element.prototype[name]]));

function page(items) {
  let listener;
  const elements = Object.fromEntries(items.map(item => [`#${item.id}`, item]));
  // exportFunction also installs the dialog hooks, which need addEventListener.
  const window = { Element, PointerEvent: MouseEvent, addEventListener() {},
    getComputedStyle: () => ({ display: 'block', visibility: 'visible' }) };
  const context = vm.createContext({
    console, crypto: webcrypto, Event, CustomEvent, DOMException, MouseEvent, PointerEvent: MouseEvent,
    DragEvent: MouseEvent, DataTransfer: class {}, MessageChannel, CSS: { escape: x => x },
    HTMLInputElement: class {}, HTMLTextAreaElement: class {}, navigator: { platform: 'Linux x86_64' },
    performance: { now: () => 0 }, exportFunction: fn => fn, window,
    document: {
      body: {},
      addEventListener: (type, fn, options) => documentEvents.addEventListener(type, fn, options),
      querySelector: selector => elements[selector] || null,
      querySelectorAll: selector => elements[selector] ? [elements[selector]] : [],
    },
    browser: { runtime: {
      onMessage: { addListener: fn => { listener = fn; } },
      sendMessage: () => Promise.resolve(null),
    } },
  });
  vm.runInContext(fs.readFileSync('extension/content/content.js', 'utf8'), context);
  return msg => new Promise(resolve => listener(msg, {}, result => resolve(JSON.parse(JSON.stringify(result)))));
}

function assertNativeMethods() {
  for (const [name, method] of Object.entries(NATIVE)) assert.equal(Element.prototype[name], method, name);
}

// A canvas editor's board tool: pointerdown captures the pointer on the canvas, and the captured
// moves and up draw from the press to the release.
async function testPointToPointDragOnACapturingCanvas() {
  const canvas = new Element('canvas', { x: 20, y: 20, width: 600, height: 400 });
  const drawn = [];
  let start = null;
  canvas.addEventListener('pointerdown', event => {
    canvas.setPointerCapture(event.pointerId);
    assert.equal(canvas.hasPointerCapture(event.pointerId), true);
    // Another pointer id still reaches the native method.
    assert.throws(() => canvas.setPointerCapture(7), { name: 'NotFoundError' });
    start = [event.clientX, event.clientY];
  });
  canvas.addEventListener('pointerup', event => { drawn.push([...start, event.clientX, event.clientY]); });
  const send = page([canvas]);
  assert.deepEqual(await send({ action: 'drag', from: '#canvas', to: '#canvas', fromOffset: { x: 100, y: 50 },
    toOffset: { x: 300, y: 250 } }), { ok: true, from: '#canvas', to: '#canvas', via: 'pointer',
    points: [[120, 70], [320, 270]] });
  assert.deepEqual(drawn, [[120, 70, 320, 270]]);
  const pointer = canvas.events.filter(([type]) => type.includes('pointer')).map(([type]) => type);
  // got before the first captured move, lost after the up, as a browser fires them.
  assert.deepEqual(pointer.slice(0, 4), ['pointerover', 'pointermove', 'pointerdown', 'gotpointercapture']);
  assert.deepEqual(pointer.slice(-2), ['pointerup', 'lostpointercapture']);
  assert.equal(pointer.filter(type => type === 'pointermove').length, 11);
  assert.equal(canvas.hasPointerCapture(1), false);
  assertNativeMethods();
  assert.throws(() => canvas.setPointerCapture(1), { name: 'NotFoundError' }, 'inert between sequences');
}

// #801: the same offsets on an SVG stay relative to its box, not the page or viewport.
async function testScrolledSvgDragAndRightClick() {
  const board = new Element('board', { x: 60, y: 140, width: 600, height: 400 });
  board.tagName = 'svg';
  const send = page([board]);
  const drag = { action: 'drag', from: '#board', to: '#board', fromOffset: { x: 100, y: 100 },
    toOffset: { x: 300, y: 300 } };
  for (const scrollY of [0, 180]) {
    board.rect.y = 140 - scrollY;
    board.events = [];
    const points = [[160, 240 - scrollY], [360, 440 - scrollY]];
    assert.deepEqual((await send(drag)).points, points);
    assert.deepEqual(board.events.filter(([type]) => ['pointerdown', 'pointerup'].includes(type)),
      [['pointerdown', ...points[0]], ['pointerup', ...points[1]]]);
  }
  // A right-click centers on the box *after* scrolling it into view.
  board.scrollIntoView = () => { board.rect.y = 80; };
  let menu;
  board.addEventListener('contextmenu', e => { menu = [e.clientX, e.clientY, e.button]; });
  assert.equal((await send({ action: 'click', selector: '#board', button: 'right' })).ok, true);
  assert.deepEqual(menu, [360, 280, 2]);
}

// A slider whose knob captures the pointer on its track, which is not the knob's ancestor: the
// captured pointer events go to the track; the compat mouse events keep their targets.
async function testCapturedPointerEventsGoToTheCapturingElement() {
  const knob = new Element('knob', { x: 0, y: 0, width: 20, height: 20 });
  const track = new Element('track', { x: 0, y: 40, width: 200, height: 20 });
  knob.addEventListener('pointerdown', event => track.setPointerCapture(event.pointerId));
  const send = page([knob, track]);
  assert.equal((await send({ action: 'click', selector: '#knob' })).ok, true);
  assert.deepEqual(knob.events.map(([type]) => type),
    ['pointerover', 'pointermove', 'mousemove', 'pointerdown', 'mousedown', 'mouseup', 'click']);
  assert.deepEqual(track.events.map(([type]) => type), ['gotpointercapture', 'pointerup', 'lostpointercapture']);
  assertNativeMethods();

  // A drag from the knob: its moves and up go to the track too.
  knob.events = [];
  track.events = [];
  assert.equal((await send({ action: 'drag', from: '#knob', to: '#track' })).via, 'pointer');
  const trackTypes = track.events.map(([type]) => type).filter(type => type.includes('pointer'));
  assert.deepEqual([trackTypes[0], trackTypes.at(-2), trackTypes.at(-1)],
    ['gotpointercapture', 'pointerup', 'lostpointercapture']);
  assert.equal(trackTypes.filter(type => type === 'pointermove').length, 10);
  assert.deepEqual(knob.events.filter(([type]) => type === 'pointermove').length, 1, 'only the move before the press');
  assertNativeMethods();
}

async function testAHoverHandlerThatCapturesDoesNotThrow() {
  const tile = new Element('tile', { x: 0, y: 0, width: 100, height: 100 });
  let thrown = null;
  tile.addEventListener('pointerover', event => {
    try { tile.setPointerCapture(event.pointerId); } catch (e) { thrown = e; }
  });
  const send = page([tile]);
  assert.equal((await send({ action: 'hover', selector: '#tile', steps: 2 })).ok, true);
  assert.equal(thrown, null);
  assertNativeMethods();
}

async function testBadOffsetsAreRefusedBeforeDispatch() {
  const canvas = new Element('canvas', { x: 0, y: 0, width: 100, height: 100 });
  const send = page([canvas]);
  for (const offset of [{ x: 1 }, [1, 2], { x: '1', y: 2 }, { x: NaN, y: 0 }]) {
    assert.deepEqual(await send({ action: 'drag', from: '#canvas', to: '#canvas', toOffset: offset }),
      { error: "toOffset must be {x, y} pixels from the element's top-left corner", code: 'invalid_argument',
        retryable: false }, JSON.stringify(offset));
  }
  assert.deepEqual(canvas.events, []);
}

(async () => {
  await testPointToPointDragOnACapturingCanvas();
  await testScrolledSvgDragAndRightClick();
  await testCapturedPointerEventsGoToTheCapturingElement();
  await testAHoverHandlerThatCapturesDoesNotThrow();
  await testBadOffsetsAreRefusedBeforeDispatch();
  console.log('pointer_capture: all tests passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
