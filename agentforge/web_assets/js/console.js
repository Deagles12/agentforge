import {eventIcon, setIconText} from './icons.js';
import {$, action, api, element, projectQuery, streamTicket} from './api.js';

let rows = [];
let last = 0;
let oldest;
let connection;
let fallback;
let refreshing = false;
let filteredRows = null; // server projection; model and attempt are not present on live events
let narrowTimer;
let filterRevision = 0;
let frame = 0;
let needsRender = true;
let additions = [];
let removals = [];
const nodes = new Map();
const maxRows = 500;
const historyLimit = 5000;
const list = $('events');

const notableTypes = new Set(['run.starting','run.running','run.completed','run.cancelled','run.failed','run.interrupted','task.changed','task.integrated']);
const dashboardRows = new Map();
const lastMcpRows = new Map();
export const isDashboardEvent = row => notableTypes.has(row.type) || row.message === 'Task queued' || ['error','warning','warn'].includes(row.level);
export const recentStreamRows = () => [...new Map([...dashboardRows.values(),...lastMcpRows.values()].map(row=>[row.id,row])).values()].sort((a,b)=>a.id-b.id);
function remember(map,key,row) {
  map.delete(key);
  map.set(key,row);
  if (map.size > 32) map.delete(map.keys().next().value);
}

function text(row) {
  const time = new Date(row.at * 1000).toLocaleTimeString('uk-UA');
  return time + ' [' + row.source.toUpperCase() + '] ' +
    (row.task_id ? row.task_id + ' ' : '') + row.message;
}
function matches(row) {
  const source = $('source').value;
  const task = $('event-task').value.trim().toLowerCase();
  const session = $('event-session').value.trim().toLowerCase();
  const search = $('event-search').value.trim().toLowerCase();
  return (!source || source === row.source || source === row.level) &&
    (!task || row.task_id?.toLowerCase().includes(task)) &&
    (!session || row.run_id?.toLowerCase().includes(session)) &&
    (!search || text(row).toLowerCase().includes(search));
}
const hasEventFilter = () => ['source','event-task','event-session','event-search','event-model','event-attempt'].some(id => $(id).value.trim());
const consoleVisible = () => !$('console').hidden && !document.hidden;
function append(row, target) {
  if (!matches(row)) return;
  const item = setIconText(element('li'), eventIcon(row), text(row));
  item.dataset.tone = row.level === 'error' ? 'bad' : ['warn','warning'].includes(row.level) ? 'warn' : '';
  nodes.set(row.id, item);
  target.append(item);
}
function finishRender() {
  if (!list.children.length) {
    const message = hasEventFilter() ? 'Подій за цими фільтрами немає.'
      : 'Подій ще немає. Тут з’являться дії агентів, помилки та повторні спроби.';
    list.append(element('li', message, 'execution-empty'));
  }
  if ($('follow').checked) list.scrollTop = list.scrollHeight;
}
function render() {
  const fragment = document.createDocumentFragment();
  nodes.clear();
  for (const row of filteredRows ?? rows) append(row, fragment);
  list.replaceChildren(fragment);
  needsRender = false;
  additions = [];
  removals = [];
  finishRender();
}
function flush() {
  frame = 0;
  if (!consoleVisible()) {
    needsRender = true;
    additions = [];
    removals = [];
    return;
  }
  if (needsRender) { render(); return; }
  if (!removals.length && !additions.length) return;
  if (list.firstElementChild?.className === 'execution-empty') list.firstElementChild.remove();
  for (const row of removals) {
    nodes.get(row.id)?.remove();
    nodes.delete(row.id);
  }
  const fragment = document.createDocumentFragment();
  for (const row of additions) append(row, fragment);
  if (fragment.childNodes.length) list.append(fragment);
  additions = [];
  removals = [];
  finishRender();
}
export function showConsole() {
  if (!frame && consoleVisible()) frame = requestAnimationFrame(flush);
  if ($('event-model').value.trim() || $('event-attempt').value.trim()) queueNarrow();
}
function queueNarrow() {
  if (narrowTimer || !consoleVisible()) return;
  narrowTimer = setTimeout(() => {
    narrowTimer = undefined;
    if (consoleVisible()) narrow().catch(() => {});
  }, 500);
}
function trimRows() {
  const limit = $('follow').checked ? maxRows : historyLimit;
  return rows.length > limit ? rows.splice(0, rows.length - limit) : [];
}
function ingest(batch) {
  const fresh = [];
  for (const row of batch) {
    if (row.id <= last) continue;
    last = row.id;
    fresh.push(row);
    if (isDashboardEvent(row)) remember(dashboardRows,JSON.stringify([row.run_id,row.task_id,row.type,row.source,row.message]),row);
    if (row.source==='mcp') remember(lastMcpRows,row.run_id,row);
  }
  if (!fresh.length) return false;
  let inserted = fresh;
  const ordered = !rows.length || fresh[0].id > rows.at(-1).id;
  if (!ordered) {
    const known = new Set(rows.map(row => row.id));
    inserted = fresh.filter(row => !known.has(row.id));
  }
  rows.push(...inserted);
  if (!ordered) rows.sort((a, b) => a.id - b.id);
  const removed = trimRows();
  oldest = rows[0]?.id;
  if (!consoleVisible() || !ordered) {
    needsRender = true;
    additions = [];
    removals = [];
  } else if (!needsRender && !filteredRows) {
    const discarded = new Set(removed.map(row => row.id));
    additions = additions.concat(inserted).filter(row => !discarded.has(row.id));
    removals.push(...removed.filter(row => nodes.has(row.id)));
  }
  showConsole();
  return true;
}
export async function connectEvents(onUpdate, onConnection) {
  const initial = await api('events?limit=100').catch(() => []);
  ingest(initial);
  showConsole();
  const refresh = async () => {
    if (refreshing) return;
    refreshing = true;
    try {
      const batch = await api('events?after=' + last + '&limit=200');
      if (ingest(batch)) onUpdate();
    } catch {}
    finally { refreshing = false; }
  };
  let backoff = 1000;
  let opened = false;
  let retry;
  const connect = () => {
    connection?.close();
    const query = ['after=' + last, 'token=' + streamTicket, projectQuery()].filter(Boolean).join('&');
    connection = new EventSource('/api/stream?' + query);
    connection.onmessage = event => {
      try {
        if (ingest([JSON.parse(event.data)])) onUpdate();
      } catch { /* Ignore an invalid frame; the next valid message still updates state. */ }
    };
    connection.onopen = () => {
      opened = true;
      backoff = 1000;
      clearInterval(fallback);
      fallback = null;
      onConnection('Онлайн · SSE');
      onUpdate();
    };
    connection.onerror = () => {
      connection.close();
      // The server rotates streams every ~25 s: a drop after a good open is a quiet resume from `last`.
      const delay = opened ? 250 : backoff;
      if (!opened) {
        onConnection('Перепідключення за ' + delay / 1000 + ' с…');
        backoff = Math.min(30000, backoff * 2);
        if (!fallback) {
          refresh();
          fallback = setInterval(refresh, 3500);
        }
      }
      opened = false;
      clearTimeout(retry);
      retry = setTimeout(connect, delay);
    };
  };
  connect();
  window.addEventListener('pagehide', () => {
    clearTimeout(retry);
    connection.close();
    clearInterval(fallback);
  });
  window.addEventListener('pageshow', event => {
    if (event.persisted) {
      opened = false;
      fallback = null;
      connect();
      showConsole();
    }
  });
}
export function filterEvents(task) {
  const input = $('event-task');
  input.value = task;
  if (task) $('event-advanced').open = true;
  input.dispatchEvent(new Event('input',{bubbles:true}));
}
async function narrow() {
  const revision = ++filterRevision;
  const model = $('event-model').value.trim(), attempt = $('event-attempt').value.trim();
  if (!model && !attempt) { filteredRows = null; render(); return; }
  const query = new URLSearchParams({limit:200, model, attempt});
  for (const [key, value] of [...query]) if (!value) query.delete(key);
  const found = await api('events?' + query);
  if (revision !== filterRevision || $('event-model').value.trim() !== model || $('event-attempt').value.trim() !== attempt) return;
  // The filtered models/attempts window is independent of the contiguous stream.
  // Do not grow the live buffer or advance its cursor using filtered IDs.
  if (filteredRows?.length === found.length && filteredRows.every((row, i) => row.id === found[i].id)) return;
  filteredRows = found;
  needsRender = true;
  if (consoleVisible() && !frame) frame = requestAnimationFrame(flush);
}
for (const id of ['source','event-task','event-session','event-search','follow']) $(id).addEventListener('input', () => {
  if (id === 'follow') { trimRows(); oldest = rows[0]?.id; }
  needsRender = true;
  showConsole();
});
for (const id of ['event-model','event-attempt']) $(id).addEventListener('input', action(narrow));
$('older').onclick = action(async () => {
  if (!oldest || rows.length >= historyLimit) return;
  $('follow').checked = false;
  const before = oldest;
  const older = await api('events?before=' + before + '&limit=100');
  if (!older.length || oldest !== before || rows.length >= historyLimit) return;
  const scroll = list.scrollHeight - list.scrollTop;
  rows = [...older.slice(-Math.max(1,historyLimit - rows.length)),...rows];
  oldest = rows[0].id;
  $('follow').checked = false;
  render();
  list.scrollTop = Math.max(0,list.scrollHeight - scroll);
});
const visibleText = () => (filteredRows ?? rows).filter(matches).map(text).join('\n');
$('copy').onclick = action(() => navigator.clipboard.writeText(visibleText()));
$('export').onclick = () => {
  const url = URL.createObjectURL(new Blob([visibleText()], {type:'text/plain;charset=utf-8'}));
  const link = element('a');
  link.href = url;
  link.download = 'agentforge-console.txt';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};
$('fullscreen').onclick = action(() => document.fullscreenElement ? document.exitFullscreen() : $('console').requestFullscreen());
