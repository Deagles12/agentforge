import {$, action, api, cost, date, details, element, num} from './api.js';
import {eventIcon, setIconText} from './icons.js';
import {lifecycleSections, paintState, taskActions, taskDetail, taskLabel} from './tasks.js';

const running = new Set(['starting','running','testing','retry_wait']);
const pageSize = 24;
let rows = [];
let active = [];
let selected;
let selectionVersion = 0;
let listVersion = 0;
let offset = 0;
let before;
let detailSignature;
let eventSignature;
let listSignature;
let historySignature;

function duration(task) {
  if (task.started_at == null) return '—';
  const seconds = Math.max(0,Math.floor((task.ended_at ?? Date.now()/1000)-task.started_at));
  return Math.floor(seconds/60)+' хв '+(seconds%60)+' с';
}
function record(task, handler) {
  const button = element('button',null,'agent-record');
  button.type = 'button';
  button.dataset.agent = task.id;
  button.setAttribute('aria-pressed',String(selected===task.id));
  const state = paintState(element('span'),task);
  button.dataset.tone = state.dataset.tone;
  button.append(setIconText(element('strong'),'worker',task.model || task.id),state,element('small',task.title));
  const detail = taskDetail(task);
  if (detail) button.append(element('small',detail));
  button.onclick = handler;
  return button;
}
function renderList() {
  const list = $('agent-list');
  const scroll = list.scrollTop;
  const focused = list.contains(document.activeElement) ? document.activeElement.dataset.agent : null;
  const items = new Map(filtered() ? [] : active.map(task=>[task.id,task]));
  for (const task of rows) if (!items.has(task.id)) items.set(task.id,task);
  const signature = JSON.stringify([selected,[...items.values()]]);
  if (listSignature === signature) return;
  listSignature = signature;
  list.replaceChildren(...(items.size ? [...items.values()].map(task=>record(task,action(()=>selectAgent(task.id))))
    : [element('small','Записаних виконань ще немає.')]));
  list.scrollTop = scroll;
  if (focused) [...list.querySelectorAll('button')].find(node=>node.dataset.agent===focused)?.focus({preventScroll:true});
}
const filtered = () => $('agent-state').value || $('agent-model').value.trim();
const filterQuery = () => ($('agent-state').value ? '&state='+$('agent-state').value : '')
  + ($('agent-model').value.trim() ? '&model='+encodeURIComponent($('agent-model').value.trim()) : '');
export async function refreshAgents(status) {
  active = status?.agents || [];
  const version = ++listVersion;
  const result = await api('tasks?executions=1&limit='+(pageSize+1)+'&offset='+offset+filterQuery());
  if (version!==listVersion) return;
  rows = result.slice(0,pageSize);
  $('agent-prev').hidden = offset===0;
  $('agent-more').hidden = result.length<=pageSize;
  renderList();
  const first = filtered() ? rows[0] : active[0] || rows[0];
  if (!selected && first) await selectAgent(first.id);
  else if (selected) await loadAgent(selected,false);
}
export async function selectAgent(id) {
  selected = id;
  $('agent-inspector').dataset.task = id;
  detailSignature = null;
  eventSignature = null;
  historySignature = null;
  before = undefined;
  $('agent-title').textContent = 'Завантаження…';
  $('agent-last-action').textContent = '';
  $('agent-open-worktree').hidden = true;
  $('agent-older').hidden = true;
  for (const field of ['agent-fields','agent-stats','agent-history','agent-events']) $(field).replaceChildren();
  renderList();
  await loadAgent(id,true);
}
function logRows(events) {
  return events.map(row=>{
    const item = element('li');
    item.dataset.tone = row.level==='error'?'bad':row.level==='warning' || row.level==='warn'?'warn':'unknown';
    item.append(element('time',new Date(row.at*1000).toLocaleTimeString('uk-UA')),setIconText(element('span'),eventIcon(row),row.message));
    return item;
  });
}
async function loadAgent(id, resetLog) {
  const version = ++selectionVersion;
  const query = encodeURIComponent(id);
  const [task,events] = await Promise.all([api('task?id='+query),api('events?task='+query+'&limit=40')]);
  if (version!==selectionVersion || id!==selected) return;
  const {last_event, ...facts} = task;
  const signature = JSON.stringify(facts);
  const lastAction = last_event?.[0]?.message || '—';
  if ($('agent-last-action').textContent !== lastAction) $('agent-last-action').textContent = lastAction;
  if (signature!==detailSignature) {
    detailSignature = signature;
    renderDetail(task,id,query);
  }
  const latest = events.at(-1)?.id;
  if (resetLog || latest!==eventSignature) {
    eventSignature = latest;
    renderLog(events,resetLog);
  }
  const modelHistory = task.model ? await api('tasks?model='+encodeURIComponent(task.model)+'&limit=12') : [];
  if (version!==selectionVersion || id!==selected) return;
  const previous = modelHistory.filter(row=>row.id!==id && !running.has(row.status) && row.status!=='queued');
  const history = JSON.stringify(previous);
  if (history===historySignature) return;
  historySignature = history;
  $('agent-history').replaceChildren(...(previous.length?previous.map(row=>record(row,action(()=>selectAgent(row.id))))
    : [element('small','Попередніх виконань моделі немає.')]));
}
function renderDetail(task,id,query) {
  const changes = task.changes;
  $('agent-title').textContent = task.title;
  const worktree = $('agent-open-worktree');
  worktree.hidden = !task.worktree_available;
  worktree.onclick = action(()=>api('task/open',{id}));
  const files = element('ul',null,'agent-files');
  for (const file of changes || []) files.append(element('li',file));
  $('agent-fields').replaceChildren(details([
    ['Модель',task.model],['Провайдер',task.model?.split('/')[0]],['Стан',taskLabel(task)],
    ['Завдання',task.title],
    ['Гілка Git',task.worktree?'agentforge/'+id:null],['Worktree',task.worktree],
    ['ID',task.id],['Сесія',task.run_id],['Залежності',task.dependencies?.join(', ') || null],
    ['Scope',task.files_json],['Сценарії тестів',task.tests_json],
  ]),element('p',task.prompt,'task-prompt'),element('h2','Змінені файли'+(task.changed_count!=null?' · '+num(task.changed_count):'')),
  files.children.length?files:element('small',changes?'Змін немає.':'Звіт про файли недоступний.'),...lifecycleSections(task));
  const control = taskActions(task,async next => { await selectAgent(next); await refreshAgents({agents:active}); });
  if (control) $('agent-fields').append(control);
  if (task.status==='completed' && !task.integrated_at) {
    const review = element('div',null,'row');
    const choices = task.reviewed && task.accepted ? [['integrate','Підтвердити інтеграцію']] : [['accept','Прийняти'],['rework','На доопрацювання']];
    for (const [operation,label] of choices) {
      const button = element('button',label);
      button.disabled = operation==='integrate' && !task.integration_available;
      if (button.disabled) button.title = 'Робоча копія проєкту недоступна.';
      button.onclick = action(async()=>{
        if (operation==='integrate' && !window.confirm('Підтвердити, що зміни інтегровано в робочу копію?')) return;
        for (const control of review.children) control.disabled = true;
        try {
          await api('task/action',{id,action:operation});
          await loadAgent(id,false);
        } finally {
          for (const control of review.children) control.disabled = false;
        }
      });
      review.append(button);
    }
    $('agent-fields').append(review);
  }
  if (task.worktree_available && task.base_commit) {
    const diff = element('button','Показати diff');
    const output = element('pre');
    output.hidden = true;
    diff.onclick = action(async () => {
      diff.disabled = true;
      try {
        const result = await api('task?id='+query+'&diff=1');
        output.textContent = result.diff || 'Змін немає.';
        if (result.diff_truncated) output.textContent += '\n… Повний diff доступний у worktree.';
        output.hidden = false;
      } finally { diff.disabled = false; }
    });
    $('agent-fields').append(diff,output);
  }
  $('agent-stats').replaceChildren(details([
    ['Час роботи',duration(task)],['Вхід / вихід',num(task.input_tokens)+' / '+num(task.output_tokens)],
    ['Кешовані токени',num(task.cached_input_tokens)],['Витрати',cost(task.cost_usd)],
    ['Спроби',num(Array.isArray(task.attempts) ? task.attempts.length : task.attempts)],['Тести',task.validation_status],['Рев’ю',task.reviewed?taskLabel(task):null],
    ['Інтеграція',date(task.integrated_at)],['Помилка',task.error],
  ]));
}
function renderLog(events,resetLog) {
  const journal = $('agent-events');
  if (resetLog || before===undefined) {
    journal.replaceChildren(...(events.length?logRows(events):[element('li','Подій ще немає.')]));
    $('agent-older').hidden = events.length<40;
    journal.scrollTop = journal.scrollHeight;
  } else {
    const old = Number(journal.dataset.latest || 0);
    const nearEnd = journal.scrollHeight-journal.scrollTop-journal.clientHeight<30;
    journal.append(...logRows(events.filter(event=>event.id>old)));
    if (nearEnd) journal.scrollTop = journal.scrollHeight;
  }
  journal.dataset.latest = events.at(-1)?.id || 0;
  if (resetLog || before===undefined) before = events[0]?.id;
}
for (const id of ['agent-state','agent-model']) $(id).addEventListener('input',action(async () => { offset=0; await refreshAgents({agents:active}); }));
$('agent-prev').onclick = action(async () => { offset=Math.max(0,offset-pageSize); await refreshAgents({agents:active}); });
$('agent-more').onclick = action(async () => { offset+=pageSize; await refreshAgents({agents:active}); });
$('agent-older').onclick = action(async () => {
  if (!selected || before==null) return;
  const id = selected;
  const events = await api('events?task='+encodeURIComponent(id)+'&before='+before+'&limit=40');
  if (id!==selected) return;
  const journal = $('agent-events');
  const height = journal.scrollHeight;
  journal.prepend(...logRows(events));
  journal.scrollTop += journal.scrollHeight-height;
  before = events[0]?.id ?? before;
  $('agent-older').hidden = events.length<40;
});
