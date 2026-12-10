import {eventIcon, setIconText} from './icons.js';
import {$, action, api, element, projectQuery, streamTicket} from './api.js';

let rows = [];
let last = 0;
let oldest;
let archive = null;
let unread = 0;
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

const list = $('events');

const notableTypes = new Set(['run.starting','run.running','run.completed','run.cancelled','run.failed','run.interrupted','task.changed','task.integrated','usage.snapshot']);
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
  return time + ' [' + row.source.toUpperCase() + ' · ' + row.level + '] ' +
    (row.task_id ? row.task_id + ' ' : '') + row.message;
}
const localFilters = () => ['source','event-task','event-session','event-search'].map(id=>$(id).value.trim().toLowerCase());
function matches(row, [source,task,session,search] = localFilters()) {
  return (!source || source === row.source || source === row.level || (source==='warning' && row.level==='warn')) &&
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
  for (const row of archive ?? filteredRows ?? rows) append(row, fragment);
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
  if (consoleVisible()) showUnread();
  if (consoleVisible() && $('follow').checked && ($('event-model').value.trim() || $('event-attempt').value.trim())) queueNarrow();
}
function queueNarrow() {
  if (narrowTimer || !consoleVisible()) return;
  narrowTimer = setTimeout(() => {
    narrowTimer = undefined;
    if (consoleVisible() && $('follow').checked) narrow().catch(() => {});
  }, 500);
}
function trimRows() {
  return rows.length > maxRows ? rows.splice(0, rows.length - maxRows) : [];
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
  if (!$('follow').checked || archive) {
    unread += inserted.filter(row=>matches(row)).length;
    if (consoleVisible()) showUnread();
    return fresh;
  }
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
  return fresh;
}
export async function connectEvents(onUpdate, onConnection) {
  const initial = await api('events?limit=100').catch(() => []);
  ingest(initial);
  showConsole();
  const refresh = async () => {
    if (refreshing || document.hidden) return;
    refreshing = true;
    try {
      const batch = await api('events?after=' + last + '&limit=200');
      const fresh = ingest(batch);
      if (fresh) onUpdate(fresh);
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
        const fresh = ingest([JSON.parse(event.data)]);
        if (fresh) onUpdate(fresh);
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
  if (!model && !attempt) { filteredRows = null; needsRender = true; showConsole(); return; }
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
function showUnread() {
  const button = $('unread');
  const hidden = $('follow').checked && !archive;
  if (button.hidden !== hidden) button.hidden = hidden;
  const label = unread ? unread+' нових · До кінця' : 'До кінця';
  if (button.textContent !== label) button.textContent = label;
}
function resetWindow() {
  archive = null;
  unread = 0;
  needsRender = true;
  showConsole();
}
list.addEventListener('scroll', () => {
  if (!$('follow').checked || list.scrollHeight-list.scrollTop-list.clientHeight < 24) return;
  $('follow').checked = false;
  showUnread();
});
$('unread').onclick = () => {
  $('follow').checked = true;
  resetWindow();
};
for (const id of ['source','event-task','event-session','event-search','follow']) $(id).addEventListener('input', resetWindow);
for (const id of ['event-model','event-attempt']) $(id).addEventListener('input', action(async () => { resetWindow(); await narrow(); }));
function eventQuery(params) {
  const query = new URLSearchParams(params);
  for (const field of ['model','attempt']) {
    const value = $('event-'+field).value.trim();
    if (value) query.set(field,value);
  }
  return 'events?'+query;
}
$('older').onclick = action(async () => {
  const button = $('older');
  if (button.disabled) return;
  const before = (archive ?? filteredRows ?? rows)[0]?.id ?? oldest;
  if (!before) return;
  const signature = ['source','event-task','event-session','event-search','event-model','event-attempt'].map(key=>$(key).value).join('\0');
  button.disabled = true;
  try {
    const older = await api(eventQuery({before,limit:150}));
    if (signature !== ['source','event-task','event-session','event-search','event-model','event-attempt'].map(key=>$(key).value).join('\0')) return;
    if (!older.length) { button.title = 'Старіших подій немає'; return; }
    $('follow').checked = false;
    archive = older;
    render();
    showUnread();
    list.scrollTop = 0;
  } finally { button.disabled = false; }
});
const visibleText = () => (archive ?? filteredRows ?? rows).filter(row=>matches(row)).map(text).join('\n');
$('copy').onclick = action(() => navigator.clipboard.writeText(visibleText()));
$('export').onclick = action(async () => {
  const button = $('export');
  button.disabled = true;
  try {
    const query = eventQuery({limit:200});
    const filters = localFilters();
    const through = last;
    const chunks = [];
    let before = through ? through+1 : undefined;
    while (true) {
      const page = await api(query+(before ? '&before='+before : ''));
      if (!page.length) break;
      chunks.unshift(page.filter(row=>matches(row,filters)).map(text).join('\n'));
      if (page.length < 200) break;
      const next = page[0].id;
      if (before && next>=before) break;
      before = next;
    }
    const url = URL.createObjectURL(new Blob([chunks.filter(Boolean).join('\n') || visibleText()], {type:'text/plain;charset=utf-8'}));
    const link = element('a');
    link.href = url;
    link.download = 'agentforge-console.txt';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } finally { button.disabled = false; }
});
const consolePanel = $('console');
const fullScreen = $('fullscreen');
function updateFullscreen() {
  const expanded = Boolean(document.fullscreenElement===consolePanel || consolePanel.dataset.expanded);
  const label = expanded ? 'Вийти з повноекранного режиму' : 'На весь екран';
  fullScreen.setAttribute('aria-label',label);
  fullScreen.setAttribute('aria-pressed',String(expanded));
  fullScreen.dataset.tooltip = label;
}
fullScreen.onclick = action(async () => {
  if (document.fullscreenElement===consolePanel) await document.exitFullscreen();
  else if (consolePanel.dataset.expanded) delete consolePanel.dataset.expanded;
  else {
    try { await consolePanel.requestFullscreen(); }
    catch { consolePanel.dataset.expanded = 'true'; }
  }
  updateFullscreen();
});
consolePanel.addEventListener('keydown', event => {
  if (event.key!=='Escape' || !consolePanel.dataset.expanded) return;
  delete consolePanel.dataset.expanded;
  updateFullscreen();
  fullScreen.focus();
});
document.addEventListener('fullscreenchange',updateFullscreen);
