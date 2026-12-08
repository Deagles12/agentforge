import {$, action, api, element, projectQuery, streamTicket} from './api.js';

let rows = [];
let last = 0;
let oldest;
let connection;
let fallback;
let refreshing = false;
let allowed = null; // ids the server matched for the model/attempt filters (events carry neither field)
let narrowTimer;
const maxRows = 500;
const list = $('events');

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
  return (!allowed || allowed.has(row.id)) && (!source || source === row.source || source === row.level) &&
    (!task || row.task_id?.toLowerCase().includes(task)) &&
    (!session || row.run_id?.toLowerCase().includes(session)) &&
    (!search || text(row).toLowerCase().includes(search));
}
function append(row) {
  if (!matches(row)) return;
  const item = element('li', text(row));
  item.dataset.tone = row.level === 'error' ? 'bad' : ['warn','warning'].includes(row.level) ? 'warn' : '';
  list.append(item);
}
function render() {
  list.replaceChildren();
  rows.forEach(append);
  if (!list.children.length) list.append(element('li', 'Подій за цим фільтром ще немає.'));
  if ($('follow').checked) list.scrollTop = list.scrollHeight;
}
function ingest(batch) {
  for (const row of batch) {
    if (row.id <= last) continue;
    last = row.id;
    rows.push(row);
    // Cap only while following the tail; 'older' loads may exceed it until the next cap.
    const excess = $('follow').checked ? rows.length - maxRows : 0;
    if (excess > 1) { rows.splice(0,excess); render(); continue; }
    if (excess === 1 && matches(rows.shift())) list.firstElementChild?.remove();
    if (allowed) clearTimeout(narrowTimer), narrowTimer = setTimeout(() => narrow().catch(() => {}), 500);
    if (matches(row)) {
      if (list.firstElementChild?.textContent === 'Подій за цим фільтром ще немає.') list.replaceChildren();
      append(row);
    }
  }
  oldest = rows[0]?.id;
  if ($('follow').checked) list.scrollTop = list.scrollHeight;
}
export async function connectEvents(onUpdate, onConnection) {
  const initial = await api('events?limit=100').catch(() => []);
  ingest(initial);
  render();
  const refresh = async () => {
    if (refreshing) return;
    refreshing = true;
    try {
      const batch = await api('events?after=' + last + '&limit=200');
      ingest(batch);
      onUpdate();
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
      ingest([JSON.parse(event.data)]);
      onUpdate();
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
  }, {once:true});
}
export function filterEvents(task) {
  $('event-task').value = task;
  render();
}
async function narrow() {
  const model = $('event-model').value.trim(), attempt = $('event-attempt').value.trim();
  if (!model && !attempt) { allowed = null; render(); return; }
  const query = new URLSearchParams({limit:200, model, attempt});
  for (const [key, value] of [...query]) if (!value) query.delete(key);
  const found = await api('events?' + query);
  const known = new Set(rows.map(row => row.id));
  rows = [...rows, ...found.filter(row => !known.has(row.id))].sort((a, b) => a.id - b.id);
  last = Math.max(last, rows.at(-1)?.id ?? 0);
  oldest = rows[0]?.id;
  allowed = new Set(found.map(row => row.id));
  render();
}
for (const id of ['source','event-task','event-session','event-search','follow']) $(id).addEventListener('input', render);
for (const id of ['event-model','event-attempt']) $(id).addEventListener('input', action(narrow));
$('older').onclick = action(async () => {
  if (!oldest) return;
  const older = await api('events?before=' + oldest + '&limit=100');
  if (!older.length) return;
  const scroll = list.scrollHeight - list.scrollTop;
  rows = [...older,...rows];
  oldest = rows[0].id;
  $('follow').checked = false;
  render();
  list.scrollTop = Math.max(0,list.scrollHeight - scroll);
});
const visibleText = () => rows.filter(matches).map(text).join('\n');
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
