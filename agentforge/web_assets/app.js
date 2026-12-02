'use strict';

const $ = id => document.getElementById(id);
const buttons = [...document.querySelectorAll('[data-action]')];
const journal = $('journal');
const labels = {
  unselected: 'Без проєкту', running: 'Працює', paused: 'На паузі', stopped: 'Зупинено',
  queued: 'У черзі', starting: 'Запуск', completed: 'Готово', failed: 'Помилка',
  blocked: 'Заблоковано', passed: 'Тести пройшли', not_requested: '',
  cancelled: 'Скасовано', needs_rework: 'На доробку',
};
const name = value => labels[value] ?? value ?? '';
const number = value => value == null ? '—' : Number(value).toLocaleString('uk-UA');

let selected = null;
let lastTasks = null;
let statusBusy = false;
let actionBusy = false;
let ticket = 0;
let state = null;

async function request(path, options) {
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || 'Запит не виконано.');
  return data;
}

function showError(message = '') {
  $('notice').textContent = message;
  $('notice').hidden = !message;
}

function updateControls() {
  for (const button of buttons) {
    const action = button.dataset.action;
    button.disabled = !state?.project || actionBusy ||
      (action === 'pause' && state.queue !== 'running') ||
      (action === 'stop' && state.queue === 'stopped');
  }
}

function syncJournal() {
  const row = state?.tasks.find(task => task.id === selected);
  $('log-title').textContent = row ? 'Лог: ' + row.title : 'Лог черги';
  for (const button of $('tasks').querySelectorAll('button')) {
    button.setAttribute('aria-expanded', String(journal.open && selected === button.dataset.task));
  }
}

function span(cls, value) {
  const node = document.createElement('span');
  node.className = cls;
  node.textContent = value;
  return node;
}

function chooseTask(id) {
  if (selected === id && journal.open) {
    journal.open = false;
    return;
  }
  selected = id;
  const wasOpen = journal.open;
  journal.open = true;
  syncJournal();
  if (wasOpen) refreshLogs(true);
  journal.scrollIntoView({block: 'nearest'});
}

function renderTasks(s) {
  const rows = s.tasks.map(({id, title, model, status, validation_status, reviewed, accepted}) =>
    ({id, title, model, status, validation_status, reviewed, accepted}));
  const fingerprint = JSON.stringify([rows, Boolean(s.project)]);
  if (fingerprint === lastTasks) return;
  lastTasks = fingerprint;
  const list = $('tasks');
  const focus = list.contains(document.activeElement) ? document.activeElement.dataset.task : null;
  list.replaceChildren();
  $('task-count').textContent = rows.length ? number(rows.length) : '';
  if (!rows.length) {
    const empty = document.createElement('li');
    empty.className = 'empty';
    empty.textContent = s.project ? 'Черга порожня. Додай задачу в Codex.' : 'Вибери Git-проєкт у Codex і перезапусти панель.';
    list.append(empty);
  }
  for (const row of rows) {
    const li = document.createElement('li');
    li.className = 'job';
    const button = document.createElement('button');
    button.className = 'task';
    button.dataset.task = row.id;
    button.setAttribute('aria-controls', 'journal');
    const status = span('task-state', name(row.status));
    status.dataset.status = row.status;
    button.append(span('task-name', row.title), status);
    const review = row.reviewed ? (row.accepted ? 'Прийнято' : 'Не прийнято') : name(row.validation_status);
    if (row.model || review) button.append(span('task-model', row.model || ''), span('task-check', review));
    button.addEventListener('click', () => chooseTask(row.id));
    li.append(button);
    list.append(li);
    if (row.id === focus) button.focus({preventScroll:true});
  }
  if (!rows.some(row => row.id === selected)) selected = null;
  syncJournal();
}

function render(s) {
  state = s;
  $('project').textContent = s.project || 'Git-проєкт не вибрано';
  $('project').title = s.project || '';
  $('queue').textContent = name(s.queue) || 'Невідомо';
  $('queue').dataset.status = s.queue;
  $('workers').textContent = s.max_workers == null ? '—' : s.active + '/' + s.max_workers;
  $('tokens').textContent = s.usage.input_tokens == null && s.usage.output_tokens == null ?
    '—' : number(s.usage.input_tokens) + ' / ' + number(s.usage.output_tokens);
  $('cost').textContent = s.usage.cost_usd == null ? '—' : '$' + Number(s.usage.cost_usd).toFixed(4);
  updateControls();
  renderTasks(s);
  renderRun(s.run);
}

async function refreshLogs(reset = false) {
  const token = ++ticket;
  if (!journal.open) return;
  if (reset) $('logs').textContent = 'Завантаження…';
  try {
    const rows = await request('/api/logs' + (selected ? '?task=' + encodeURIComponent(selected) : ''));
    if (token === ticket && journal.open) {
      const value = rows.length ? rows.map(row => row.level + '  ' + row.message).join('\n') : 'Поки немає записів.';
      if ($('logs').textContent !== value) $('logs').textContent = value;
    }
  } catch {
    if (token === ticket && journal.open) $('logs').textContent = 'Не вдалося завантажити лог.';
  }
}

async function refresh() {
  if (statusBusy) return;
  statusBusy = true;
  try {
    render(await request('/api/status'));
    if ($('notice').dataset.connection === 'lost') {
      $('notice').dataset.connection = '';
      showError();
    }
    if (journal.open && !actionBusy) refreshLogs();
  } catch {
    state = null;
    updateControls();
    $('notice').dataset.connection = 'lost';
    showError('Немає з’єднання з AgentForge.');
  } finally {
    statusBusy = false;
  }
}
journal.addEventListener('toggle', () => {
  syncJournal();
  if (!journal.open) selected = null;
  refreshLogs(journal.open);
});
for (const button of buttons) {
  button.addEventListener('click', async () => {
    const action = button.dataset.action;
    if (action === 'stop' && !confirm('Зупинити чергу й воркерів цієї панелі?')) return;
    actionBusy = true;
    updateControls();
    try {
      await request('/api/' + action, {method:'POST', headers:{'X-AgentForge':'dashboard'}});
      showError();
    } catch (error) {
      showError(error.message);
    } finally {
      actionBusy = false;
      updateControls();
      refresh();
    }
  });
}
let setup = null;
let runState = 'idle';
let busy = false;
const activeRun = () => ['starting','running','stopping'].includes(runState);
function controls() {
  $('run-start').disabled = busy || activeRun() || !setup?.key_saved ||
    !setup?.codex_installed || !setup?.opencode_installed || !$('run-project').value.trim() ||
    !$('run-task').value.trim() || !$('approve-provider').checked;
  $('run-stop').disabled = busy || !activeRun();
  for (const id of ['run-project','run-task','approve-provider','api-key','save-key','browse-project']) $(id).disabled = busy || activeRun();
}
async function loadSetup() {
  try {
    setup = await request('/api/setup');
    $('setup-state').textContent = setup.codex_installed && setup.opencode_installed ? 'CLI доступні' : 'Встанови Codex та OpenCode CLI';
    $('key-state').textContent = setup.key_saved ? '· Збережено' : '· Не задано';
    if (!$('run-project').value) $('run-project').value = setup.project || '';
  } catch { $('setup-state').textContent = 'Не вдалося перевірити налаштування'; }
  controls();
}
function renderRun(run) {
  if (!run) return;
  runState = run.state;
  $('run-state').textContent = ({idle:'Очікування',starting:'Запуск Codex',running:'Codex працює',stopping:'Зупинка',completed:'Сесію завершено',failed:'Помилка',cancelled:'Зупинено'})[runState] || runState;
  const log = $('run-log');
  log.hidden = !run.log.length;
  log.textContent = run.log.join('\n');
  controls();
}
async function post(path, data) {
  return request(path, {method:'POST',headers:{'X-AgentForge':'dashboard','Content-Type':'application/json'},body:JSON.stringify(data)});
}
async function perform(action) {
  if (busy) return;
  busy = true;
  controls();
  $('run-notice').textContent = '';
  try { await action(); }
  catch (error) { $('run-notice').textContent = error.message; }
  finally { busy = false; controls(); refresh(); }
}
$('save-key').addEventListener('click', () => perform(async () => {
  if (!$('api-key').value.trim()) throw new Error('Введи ключ OpenRouter.');
  await post('/api/key',{key:$('api-key').value.trim()});
  $('api-key').value = '';
  $('run-notice').textContent = 'Ключ перевірено та збережено.';
  await loadSetup();
}));
$('browse-project').addEventListener('click', () => perform(async () => {
  $('run-notice').textContent = 'Вибери папку у вікні провідника Windows.';
  const result = await post('/api/browse', {});
  if (result.path) $('run-project').value = result.path;
  $('run-notice').textContent = '';
}));
$('run-start').addEventListener('click', () => perform(async () => {
  if (!$('approve-provider').checked) return;
  await post('/api/run',{project:$('run-project').value,task:$('run-task').value});
  runState = 'starting';
}));
$('run-stop').addEventListener('click', () => perform(async () => {
  if (confirm('Зупинити поточну сесію Codex та її процеси?')) await post('/api/run/stop',{});
}));
for (const id of ['run-project','run-task','approve-provider']) $(id).addEventListener('input',controls);
loadSetup();
refresh();
setInterval(refresh, 1500);
