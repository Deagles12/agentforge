'use strict';
const el = id => document.getElementById(id);
const buttons = [...document.querySelectorAll('[data-action]')];
const names = {unselected:'Без проєкту',running:'Запущено',paused:'Пауза',stopped:'Зупинено',queued:'У черзі',starting:'Запуск',completed:'Завершено',failed:'Помилка',blocked:'Заблоковано',passed:'Пройшла',not_requested:'Не задана',cancelled:'Скасовано'};
const number = v => v == null ? '—' : Number(v).toLocaleString('uk-UA');
const name = v => names[v] || v || '—';
let selected = null, busy = false, last = '', notice = '';
async function get(path, options) {
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || 'Запит не виконано.');
  return data;
}
function set(id, text) { el(id).textContent = text; }
function render(s) {
  set('project', s.project || 'Git-проєкт не вибрано');
  set('queue', name(s.queue));
  set('workers', s.max_workers == null ? '—' : s.active + ' / ' + s.max_workers);
  set('tokens', number(s.usage.input_tokens) + ' / ' + number(s.usage.output_tokens));
  set('cost', s.usage.cost_usd == null ? '—' : '$' + Number(s.usage.cost_usd).toFixed(4));
  buttons.forEach(b => { b.disabled = !s.project || (b.dataset.action === 'pause' && s.queue !== 'running') || (b.dataset.action === 'stop' && s.queue === 'stopped'); });
  if (!s.tasks.some(t => t.id === selected)) selected = null;
  const next = JSON.stringify([selected, s.tasks, s.project]);
  if (last === next) return;
  last = next;
  el('tasks').replaceChildren();
  for (const task of s.tasks) {
    const row = el('tasks').insertRow();
    if (task.id === selected) row.classList.add('selected');
    const b = document.createElement('button');
    b.textContent = task.title;
    b.setAttribute('aria-pressed', task.id === selected);
    b.addEventListener('click', () => { selected = selected === task.id ? null : task.id; render(s); refresh(); });
    row.insertCell().append(b);
    row.insertCell().textContent = task.model || '—';
    row.insertCell().textContent = name(task.status);
    row.insertCell().textContent = task.reviewed ? (task.accepted ? 'Прийнято рев’ю' : 'Не прийнято') : name(task.validation_status);
  }
  if (!s.tasks.length) {
    const cell = el('tasks').insertRow().insertCell();
    cell.colSpan = 4; cell.textContent = s.project ? 'Поки немає задач.' : 'Запусти панель із --project або вибери проєкт у Codex.';
  }
  set('log-title', selected ? 'Лог вибраної задачі' : 'Лог черги');
}
async function refresh() {
  if (busy) return;
  busy = true;
  try {
    render(await get('/api/status'));
    const id = selected;
    const logs = await get('/api/logs' + (id ? '?task=' + encodeURIComponent(id) : ''));
    if (id === selected) set('logs', logs.map(row => row.level + '  ' + row.message).join('\n') || 'Записів немає.');
    set('notice', notice);
  } catch (e) {
    buttons.forEach(b => { b.disabled = true; });
    set('notice', 'Панель не отримала дані: ' + e.message);
  } finally { busy = false; }
}
buttons.forEach(b => b.addEventListener('click', async () => {
  const action = b.dataset.action;
  if (action === 'stop' && !confirm('Зупинити чергу й воркерів, запущених із цієї панелі?')) return;
  try { await get('/api/' + action, {method:'POST', headers:{'X-AgentForge':'dashboard'}}); notice = ''; }
  catch (e) { notice = e.message; }
  refresh();
}));
refresh();
setInterval(refresh, 1500);
