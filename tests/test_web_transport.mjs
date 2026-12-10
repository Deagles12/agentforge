import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';

Object.defineProperty(globalThis, 'localStorage', {value:{getItem:()=>null,setItem:()=>{}},configurable:true});

test('concurrent GETs coalesce, but a mutation separates subsequent reads', async () => {
  globalThis.document = {querySelector: () => null};
  const requests = [];
  globalThis.fetch = (path, options) => new Promise(resolve => requests.push({path, options, resolve}));
  const js = await readFile(new URL('../agentforge/web_assets/js/api.js', import.meta.url), 'utf-8');
  const {api} = await import('data:text/javascript;base64,' + Buffer.from(js).toString('base64'));
  const a = api('status'), b = api('status');
  assert.equal(requests.length, 1);
  const write = api('run', {});
  const next = api('status');
  assert.equal(requests.length, 3);
  for (const [index, req] of requests.entries()) req.resolve({ok:true, json: async () => index});
  assert.deepEqual(await Promise.all([a,b,write,next]), [0,0,1,2]);
  const later = api('status');
  assert.equal(requests.length, 4);
  requests.at(-1).resolve({ok:true,json:async () => 3});
  assert.equal(await later, 3);
});

test('console catches up after a hidden burst in one frame and then keeps visible rows keyed', async () => {
  let created = 0;
  class Node {
    constructor(tag = '') { this.tag = tag; this.children = []; this.dataset = {}; this.value = ''; this._text = ''; }
    get textContent() { return this._text + this.children.map(node => node.textContent).join(''); }
    set textContent(value) { this._text = value; this.children = []; }
    get childNodes() { return this.children; }
    get firstElementChild() { return this.children[0]; }
    get lastElementChild() { return this.children.at(-1); }
    setAttribute(name, value) { if (name === 'data-glyph') this.dataset.glyph = value; }
    classList = {add() {}};
    get scrollHeight() { return this.children.length; }
    append(...nodes) {
      for (const node of nodes) {
        if (node.tag === '#fragment') this.append(...node.children);
        else { this.children.push(node); node.parent = this; }
      }
    }
    remove() { this.parent.children = this.parent.children.filter(node => node !== this); }
    replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
    addEventListener() {}
  }
  const elements = new Map();
  const get = id => {
    if (!elements.has(id)) elements.set(id, new Node());
    return elements.get(id);
  };
  get('console').hidden = true;
  get('follow').checked = true;
  globalThis.document = {
    hidden: false,
    addEventListener() {},
    getElementById: get,
    querySelector: () => null,
    querySelectorAll: () => [],
    createElementNS: (_ns,tag) => new Node(tag),
    createElement(tag) { if (tag === 'li') created++; return new Node(tag); },
    createDocumentFragment: () => new Node('#fragment'),
  };
  globalThis.fetch = async () => ({ok:true,json:async () => []});
  globalThis.window = {addEventListener() {}};
  const frames = [];
  globalThis.requestAnimationFrame = cb => { frames.push(cb); return frames.length; };
  let source;
  globalThis.EventSource = class {
    constructor() { source = this; }
    close() {}
  };
  const encode = source => 'data:text/javascript;base64,' + Buffer.from(source).toString('base64');
  const api = encode(await readFile(new URL('../agentforge/web_assets/js/api.js', import.meta.url), 'utf-8'));
  const path = name => new URL('../agentforge/web_assets/js/'+name, import.meta.url);
  const icons = encode(await readFile(path('icons.js'), 'utf-8'));
  const script = await readFile(path('console.js'), 'utf-8');
  const {connectEvents, recentStreamRows, showConsole} = await import(encode(script.replace("'./api.js'", JSON.stringify(api)).replace("'./icons.js'", JSON.stringify(icons))));
  await connectEvents(() => {}, () => {});
  const send = id => source.onmessage({data:JSON.stringify({id,at:0,level:'info',source:'worker',message:'line-'+id})});
  source.onmessage({data:JSON.stringify({id:1,at:0,level:'warning',source:'system',message:'retry scheduled'})});
  for (let id = 2; id <= 2500; id++) send(id);
  assert.equal(recentStreamRows().find(row=>row.message==='retry scheduled')?.level,'warning');
  assert.equal(created, 0);
  assert.equal(frames.length, 0);
  get('console').hidden = false;
  showConsole();
  assert.equal(frames.length, 1);
  frames.shift()();
  assert.equal(created, 500);
  const list = get('events');
  const retained = list.children[4];
  for (let id = 2501; id <= 2504; id++) send(id);
  assert.equal(frames.length, 1);
  assert.equal(created, 500);
  frames.shift()();
  assert.equal(created, 504);
  assert.equal(list.children.length, 500);
  assert.equal(list.children[0], retained);
  assert.match(list.children.at(-1).textContent, /line-2504$/);
  send(2504); // Overlapping SSE replay must not create another row.
  assert.equal(frames.length, 0);
  get('follow').checked = false;
  send(2505);
  assert.equal(frames.length, 0);
  assert.match(get('unread').textContent, /1 нових/);
  assert.match(list.children.at(-1).textContent, /line-2504$/);
  get('unread').onclick();
  frames.shift()();
  assert.equal(list.children.length, 500);
  assert.match(list.children.at(-1).textContent, /line-2505$/);
});
