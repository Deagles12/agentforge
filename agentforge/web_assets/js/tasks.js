import {$, action, api, cost, date, details, element, num} from './api.js';
import {setIconText, statusIcon} from './icons.js';
import {filterEvents} from './console.js';

const labels = {
  idle:'Очікування', starting:'Запуск', running:'Працює', stopping:'Зупинка',
  queued:'У черзі', testing:'Валідація', completed:'Роботу завершено',
  failed:'Помилка', validation_failed:'Тести не пройшли', cancelled:'Скасовано',
  blocked:'Заблоковано', interrupted:'Перервано',
  retry_wait:'Очікує повтор', recovery_exhausted:'Recovery exhausted / Coordinator fallback',
};
export function stateLabel(state) { return labels[state] || state || '—'; }
const retryLeft = until => Math.max(0,Math.ceil(until-Date.now()/1000));
const lastAttempt = task => Array.isArray(task.attempts) ? task.attempts.at(-1) : null;
// Tone 'exhausted' is its own state: never green, distinct from plain 'bad'.
export function lifecycle(task) {
  const status = task.status;
  if (status === 'recovery_exhausted') return {label:labels[status],tone:'exhausted'};
  if (status === 'retry_wait') {
    const last = lastAttempt(task);
    const label = task.error_category === 'model_rate_limit' ? 'Cooldown моделі'
      : last?.model && task.model && last.model !== task.model ? 'Перемикання моделі' : labels[status];
    return {label,tone:'warn'};
  }
  const tone = ['failed','validation_failed','blocked'].includes(status) ? 'bad'
    : status === 'completed' ? (task.reviewed ? (task.accepted ? 'good' : 'bad') : 'unknown')
    : status === 'running' ? 'good' : ['starting','testing'].includes(status) ? 'warn' : 'unknown';
  return {label:stateLabel(status),tone};
}
// Paints a state node; retry_wait gets a live countdown refreshed by tickCountdowns().
export function paintState(node, task) {
  const state = lifecycle(task);
  const waiting = task.status === 'retry_wait' && task.next_retry_at != null;
  node.dataset.tone = state.tone;
  if (waiting) { node.dataset.until = task.next_retry_at; node.dataset.prefix = state.label + ' · '; }
  else { delete node.dataset.until; delete node.dataset.prefix; }
  const text = taskLabel(task) + (waiting ? ' · через ' + retryLeft(task.next_retry_at) + ' с' : '');
  setIconText(node,statusIcon(task.status),text);
  return node;
}
export function tickCountdowns() {
  for (const node of document.querySelectorAll('[data-until]')) {
    setIconText(node,'retry',node.dataset.prefix + 'через ' + retryLeft(Number(node.dataset.until)) + ' с');
  }
}
export function taskDuration(task) {
  return task.started_at ? Math.max(0, Math.floor((task.ended_at || Date.now()/1000) - task.started_at)) + ' с' : null;
}
// N/M only while attempts remain; once exhausted show the attempts actually made.
export function attemptText(task) {
  const made = Array.isArray(task.attempts) ? task.attempts.length : task.attempt;
  if (made == null) return null;
  const live = ['queued','retry_wait','starting','running','testing'].includes(task.status);
  if (live && task.attempt != null && task.attempts_remaining != null) return 'спроба ' + task.attempt + '/' + (task.attempt + task.attempts_remaining);
  const count = Math.max(made, task.attempt ?? 0);
  if (!count) return null;
  return 'спроба ' + count + (task.status === 'recovery_exhausted' ? ' · вичерпано' : '');
}
export function taskDetail(task) {
  return [attemptText(task), task.harness,
    task.owner === 'coordinator' ? 'координатор' : null, task.error_category,
    task.fallback_reason, task.status === 'failed' || task.status === 'recovery_exhausted' ? task.error?.slice(0,120) : null,
    taskDuration(task)].filter(Boolean).join(' · ');
}
export function taskLabel(task) {
  if (['retry_wait','recovery_exhausted'].includes(task.status)) return lifecycle(task).label;
  if (task.integrated_at) return 'Інтегровано';
  if (task.reviewed) return task.accepted ? 'Прийнято' : 'Відхилено';
  return task.status === 'completed' ? 'Очікує рев’ю' : stateLabel(task.status);
}
let offset = 0;
let selection = null;
let version = 0;
let inspectorVersion = 0;
const pageSize = 30;
const buttons = new Map();

export async function loadTasks() {
  const ticket = ++version;
  const query = new URLSearchParams({
    limit:pageSize + 1, offset, q:$('task-search').value.trim(),
    state:$('task-filter').value, sort:$('task-sort').value,
    session:$('task-session').value.trim(), model:$('task-model').value.trim(), attempt:$('task-attempt').value.trim(),
  });
  for (const [key, value] of [...query]) if (!value) query.delete(key);
  const tasks = await api('tasks?' + query);
  if (ticket !== version) return;
  const list = $('task-list');
  const page = tasks.slice(0,pageSize);
  const ids = new Set(page.map(task => task.id));
  for (const [id, button] of buttons) if (!ids.has(id)) {
    button.remove();
    buttons.delete(id);
  }
  list.querySelector('p')?.remove();
  if (!page.length) {
    const filtered = ['q','state','session','model','attempt'].some(key => query.has(key));
    const message = filtered ? 'Нічого не знайдено. Зміни пошук або фільтри.'
      : offset ? 'На цій сторінці немає завдань. Повернися на попередню.'
      : 'Завдань ще немає. Запусти завдання з робочого столу.';
    list.append(element('p',message,'execution-empty'));
  }
  for (let index = 0; index < page.length; index++) {
    const task = page[index];
    let button = buttons.get(task.id);
    if (!button) {
      button = element('button',null,'record');
      button.append(element('strong'),element('span'),element('small'));
      button.onclick = action(() => inspect(task.id));
      buttons.set(task.id,button);
    }
    [task.title,null,[task.id,task.model || 'Модель ще не обрано',taskDetail(task)].filter(Boolean).join(' · ')]
      .forEach((value,i) => { if (value != null && button.children[i].textContent !== value) button.children[i].textContent = value; });
    paintState(button.children[1],task);
    button.setAttribute('aria-current', String(selection === task.id));
    if (list.children[index] !== button) list.insertBefore(button,list.children[index] || null);
  }
  $('prev').disabled = offset === 0;
  $('next').disabled = tasks.length <= pageSize;
  $('task-page').textContent = page.length ? (offset + 1) + '–' + (offset + page.length) : '—';
}

const fileList = files => {
  const list = element('ul',null,'agent-files');
  for (const file of files) list.append(element('li',file));
  return list;
};
// Cancel / Retry for a task; `done(id)` refreshes in place (retry keeps the same id).
export function taskActions(task, done) {
  const operation = ['queued','retry_wait','starting','running','testing'].includes(task.status) ? 'cancel'
    : ['failed','validation_failed','cancelled','blocked','recovery_exhausted'].includes(task.status) ? 'retry' : null;
  if (!operation) return null;
  const button = setIconText(element('button'),operation === 'retry' ? 'retry' : 'stop',operation === 'retry' ? 'Повторити' : 'Скасувати');
  button.dataset.taskAction = operation;
  button.onclick = action(async () => {
    button.disabled = true;
    try {
      const body = {id:task.id,action:operation};
      const result = await api('task',body).catch(error => {
        if (![404,405].includes(error.status)) throw error;
        return api('task/action',body);
      });
      await done(result.id || task.id);
    } finally { button.disabled = false; }
  });
  return button;
}
// State, attempts history and acceptance blocks shared by the task and agent inspectors.
export function lifecycleSections(task) {
  const nodes = [details([
    ['Власник',task.owner === 'coordinator' ? 'Координатор (fallback)' : task.owner ? 'Воркер' : null],
    ['Причина fallback',task.fallback_reason],['Категорія помилки',task.error_category],
    ['Спроба',attemptText(task)?.replace('спроба ','')],
    ['Harness',task.harness],['Покоління',task.generation],
    ['Наступна спроба',task.next_retry_at ? date(task.next_retry_at) : null],
  ])];
  if (Array.isArray(task.attempts) && task.attempts.length) {
    const table = element('table',null,'attempts-table');
    const head = element('tr');
    for (const title of ['№','Модель','Harness','Початок','Тривалість','Exit','Категорія','Помилка']) head.append(element('th',title));
    const header = element('thead');
    header.append(head);
    const body = element('tbody');
    for (const attempt of task.attempts) {
      const row = element('tr');
      row.dataset.attempt = attempt.number;
      if (attempt.category || attempt.exit_code) row.dataset.tone = 'bad';
      const seconds = attempt.started_at ? Math.max(0,Math.floor((attempt.ended_at || Date.now()/1000) - attempt.started_at)) + ' с' : '—';
      for (const value of [attempt.number,attempt.model,attempt.harness,date(attempt.started_at),seconds,attempt.exit_code,
        attempt.category,attempt.error]) row.append(element('td',value ?? '—'));
      body.append(row);
    }
    table.append(header,body);
    nodes.push(element('h2','Історія спроб'),table);
  }
  if (task.acceptance && typeof task.acceptance === 'object') {
    const names = {changed_files:'Змінені файли',scope_violations:'Порушення scope',untracked:'Невідстежувані файли',untracked_files:'Невідстежувані файли'};
    nodes.push(element('h2','Приймання'));
    for (const [key, value] of Object.entries(task.acceptance)) {
      const bad = /violation/.test(key) && Array.isArray(value) && value.length > 0;
      const block = element('div',null,'acceptance-item');
      block.dataset.key = key;
      if (bad) block.dataset.tone = 'bad';
      block.append(element('strong',(names[key] || key) + (Array.isArray(value) ? ' · ' + value.length : '')));
      block.append(Array.isArray(value) ? (value.length ? fileList(value.map(String)) : element('small','Немає.'))
        : element('span',typeof value === 'object' && value ? JSON.stringify(value) : String(value ?? '—')));
      nodes.push(block);
    }
  }
  return nodes;
}

export async function inspect(id) {
  const ticket = ++inspectorVersion;
  const task = await api('task?id=' + encodeURIComponent(id));
  if (ticket !== inspectorVersion) return;
  selection = id;
  const panel = $('inspector');
  panel.hidden = false;
  for (const [key, button] of buttons) button.setAttribute('aria-current',String(key===id));
  const duration = taskDuration(task) || '—';
  const actions = element('div',null,'row');
  const logs = element('button','Події завдання');
  logs.onclick = () => {
    filterEvents(id);
    const tab = $('execution-console');
    tab.click();
    tab.focus();
  };
  actions.append(logs);
  if (task.worktree_available) {
    const open = element('button','Відкрити worktree');
    open.onclick = action(() => api('task/open',{id}));
    actions.append(open);
  }
  const operation = taskActions(task, async next => { await loadTasks(); await inspect(next); });
  if (operation) actions.append(operation);
  const state = element('p',null,'task-state');
  paintState(state,task);
  const lines = (await api('logs?task='+encodeURIComponent(id)).catch(() => [])).filter(row => row.message.startsWith('Isolation'));
  if (ticket !== inspectorVersion) return;
  const isolation = lines.map((row, index) => {
    let report = {};
    try { report = JSON.parse(row.message.slice(row.message.indexOf('{'))); } catch {}
    const number = task.attempts?.[task.attempts.length - lines.length + index]?.number;
    return element('p',['Ізоляція' + (number ? ' · спроба ' + number : ''),report.mode,report.os_sandbox === false ? 'НЕ пісочниця ОС' : null,
      report.enforced ? 'перевірено ' + report.enforced.length : null,report.not_enforced ? 'не гарантовано ' + report.not_enforced.length : null].filter(Boolean).join(' · '));
  });
  panel.replaceChildren(element('h2',task.title),state,element('p',task.prompt),details([
    ['ID',task.id],['Сесія',task.run_id],['Повтор задачі',task.retry_of],['Модель',task.model],['Провайдер',task.model?.split('/')[0]],
    ['Стан',taskLabel(task)],['Початок',date(task.started_at)],['Тривалість',duration],
    ['Вхід / вихід',num(task.input_tokens)+' / '+num(task.output_tokens)],['Вартість',cost(task.cost_usd)],
    ['Кешований вхід',num(task.cached_input_tokens)],['PID воркера',task.worker_pid],
    ['Спроби',Array.isArray(task.attempts) ? task.attempts.length : task.attempts],['Тести',task.validation_status],['Рев’ю',task.reviewed ? taskLabel(task) : '—'],
    ['Гілка',task.worktree ? 'agentforge/'+task.id : null],['Worktree',task.worktree],
    ['Змінені файли',task.changes == null ? null : (task.changes.join(', ') || 'Немає змін')],
    ['Кількість файлів',task.changed_count],
    ['Остання дія',task.last_event?.[0]?.message],
    ['Інтеграція',date(task.integrated_at)],['Залежності',(task.dependencies || []).join(', ') || '—'],['Помилка',task.error],
  ]),...lifecycleSections(task),...isolation,actions);
}
for (const id of ['task-search','task-filter','task-sort','task-session','task-model','task-attempt']) $(id).addEventListener('input',action(async () => { offset=0; await loadTasks(); }));
$('prev').onclick = action(async () => { offset=Math.max(0,offset-pageSize); await loadTasks(); });
$('next').onclick = action(async () => { offset+=pageSize; await loadTasks(); });
