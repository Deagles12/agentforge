import {$, action, api, cost, date, details, element, num} from './api.js';
import {filterEvents} from './console.js';

const labels = {
  idle:'Очікування', starting:'Запуск', running:'Працює', stopping:'Зупинка',
  queued:'У черзі', testing:'Тестування', completed:'Роботу завершено',
  failed:'Помилка', validation_failed:'Тести не пройшли', cancelled:'Скасовано',
  blocked:'Заблоковано', interrupted:'Перервано',
};
export function stateLabel(state) { return labels[state] || state || '—'; }
export function taskLabel(task) {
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
  });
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
  if (!page.length) list.append(element('p','Немає завдань за цим фільтром.'));
  for (let index = 0; index < page.length; index++) {
    const task = page[index];
    let button = buttons.get(task.id);
    if (!button) {
      button = element('button',null,'record');
      button.append(element('strong'),element('span'),element('small'));
      button.onclick = action(() => inspect(task.id));
      buttons.set(task.id,button);
    }
    [task.title,taskLabel(task),task.id + ' · ' + (task.model || 'Модель ще не обрано')]
      .forEach((value,i) => { if (button.children[i].textContent !== value) button.children[i].textContent = value; });
    button.setAttribute('aria-current', String(selection === task.id));
    if (list.children[index] !== button) list.insertBefore(button,list.children[index] || null);
  }
  $('prev').disabled = offset === 0;
  $('next').disabled = tasks.length <= pageSize;
  $('task-page').textContent = page.length ? (offset + 1) + '–' + (offset + page.length) : '—';
}

export async function inspect(id) {
  const ticket = ++inspectorVersion;
  const task = await api('task?id=' + encodeURIComponent(id));
  if (ticket !== inspectorVersion) return;
  selection = id;
  const panel = $('inspector');
  panel.hidden = false;
  for (const [key, button] of buttons) button.setAttribute('aria-current',String(key===id));
  const duration = task.started_at ? Math.max(0, Math.floor((task.ended_at || Date.now()/1000) - task.started_at)) + ' с' : '—';
  const actions = element('div',null,'row');
  const logs = element('button','Події завдання');
  logs.onclick = () => {
    filterEvents(id);
    document.querySelector('[data-page=console]').click();
  };
  actions.append(logs);
  if (task.worktree_available) {
    const open = element('button','Відкрити worktree');
    open.onclick = action(() => api('task/open',{id}));
    actions.append(open);
  }
  const operation = task.status === 'queued' ? 'cancel' : ['failed','validation_failed','cancelled','blocked'].includes(task.status) ? 'retry' : null;
  if (operation) {
    const button = element('button',operation === 'retry' ? 'Повторити' : 'Скасувати');
    button.onclick = action(async () => {
      button.disabled = true;
      try {
        const result = await api('task/action',{id,action:operation});
        await loadTasks();
        await inspect(result.id);
      } finally { button.disabled = false; }
    });
    actions.append(button);
  }
  panel.replaceChildren(element('h2',task.title),element('p',task.prompt),details([
    ['ID',task.id],['Сесія',task.run_id],['Повтор задачі',task.retry_of],['Модель',task.model],['Провайдер',task.model?.split('/')[0]],
    ['Стан',stateLabel(task.status)],['Початок',date(task.started_at)],['Тривалість',duration],
    ['Вхід / вихід',num(task.input_tokens)+' / '+num(task.output_tokens)],['Вартість',cost(task.cost_usd)],
    ['Кешований вхід',num(task.cached_input_tokens)],['PID воркера',task.worker_pid],
    ['Спроби',task.attempts],['Тести',task.validation_status],['Рев’ю',task.reviewed ? taskLabel(task) : '—'],
    ['Гілка',task.worktree ? 'agentforge/'+task.id : null],['Worktree',task.worktree],
    ['Змінені файли',task.changes == null ? null : (task.changes.join(', ') || 'Немає змін')],
    ['Кількість файлів',task.changed_count],
    ['Остання дія',task.last_event?.[0]?.message],
    ['Інтеграція',date(task.integrated_at)],['Залежності',task.dependencies.join(', ') || '—'],['Помилка',task.error],
  ]),actions);
}
for (const id of ['task-search','task-filter','task-sort']) $(id).addEventListener('input',action(async () => { offset=0; await loadTasks(); }));
$('prev').onclick = action(async () => { offset=Math.max(0,offset-pageSize); await loadTasks(); });
$('next').onclick = action(async () => { offset+=pageSize; await loadTasks(); });
