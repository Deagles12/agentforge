import {$, action, api, cost, date, details, element, notice, num} from './api.js';
import {connectEvents} from './console.js';
import {inspect, loadTasks, stateLabel, taskLabel} from './tasks.js';

let page = 'overview';
let setup;
let status;
let pending = false;
let connected = false;
let timer;
let statusLoading = false;
let runsOffset = 0;
const activeStates = ['starting','running','stopping'];
const active = () => activeStates.includes(status?.run?.state);
const storage = {
  get(key) { try { return localStorage.getItem(key); } catch { return null; } },
  set(key,value) { try { localStorage.setItem(key,value); } catch {} },
};
function controls() {
  const ready = setup?.workspace_ready && setup.key_saved && setup.codex_installed && setup.opencode_installed;
  $('start').disabled = pending || active() || !connected || !ready || !$('prompt').value.trim() || !$('consent').checked;
  $('stop').disabled = pending || !connected || !(active() || status?.local_scheduler) || status.run.state === 'stopping';
  $('pause').disabled = pending || !connected || !(active() || status?.local_scheduler);
  $('pause').textContent = status?.queue === 'paused' ? 'Відновити чергу' : 'Пауза черги';
  let hint = 'Codex може залучити безкоштовних воркерів.';
  if (!connected) hint = 'Перевір підключення до AgentForge.';
  else if (active()) hint = 'Хід виконання видно в консолі.';
  else if (!ready) hint = 'Перевір робочу папку, CLI та ключ у налаштуваннях.';
  else if (!$('prompt').value.trim()) hint = 'Опиши завдання, щоб почати.';
  else if (!$('consent').checked) hint = 'Підтвердь дозвіл на використання OpenRouter.';
  $('run-hint').textContent = hint;
}
function setConnection(text, tone) {
  $('connection').textContent = text;
  $('connection').dataset.tone = tone;
}
function route(next) {
  page = next;
  for (const button of $('nav').querySelectorAll('button')) {
    if (button.dataset.page === next) button.setAttribute('aria-current','page');
    else button.removeAttribute('aria-current');
  }
  for (const id of ['compose','metrics','agents','desk','console','tasks','split','usage','history','settings']) {
    const shown = {
      overview:['compose','metrics','agents','desk','console','tasks','split'],
      agents:['agents'], tasks:['desk','tasks'], console:['desk','console'],
      usage:['usage'],history:['history'],settings:['settings'],
    };
    $(id).hidden = !shown[next].includes(id);
  }
  $('desk').classList.toggle('single',next!=='overview');
  if (next==='history') action(async () => { runsOffset=0; await loadHistory(); })();
  if (next==='usage') action(loadUsage)();
  if (next==='tasks') action(loadTasks)();
}
for (const button of $('nav').querySelectorAll('button')) button.onclick = () => route(button.dataset.page);
const toggleNav = compact => {
  document.body.classList.toggle('compact',compact);
  $('nav-toggle').setAttribute('aria-expanded',String(!compact));
  $('nav-toggle').setAttribute('aria-label',compact?'Розгорнути навігацію':'Згорнути навігацію');
  storage.set('agentforge.nav',compact?'1':'0');
};
toggleNav(storage.get('agentforge.nav')==='1');
$('nav-toggle').onclick = () => toggleNav(!document.body.classList.contains('compact'));

const split = $('split');
let width = Number(storage.get('agentforge.split')) || 62;
function resize(value) {
  width = Math.round(Math.min(75,Math.max(30,value)));
  $('desk').style.setProperty('--console-width',width+'%');
  split.setAttribute('aria-valuenow',String(width));
  storage.set('agentforge.split',String(width));
}
resize(width);
split.onpointerdown = event => split.setPointerCapture(event.pointerId);
split.onpointermove = event => {
  if (!split.hasPointerCapture(event.pointerId)) return;
  const bounds = $('desk').getBoundingClientRect();
  resize(100 * (event.clientX - bounds.left) / bounds.width);
};
split.onkeydown = event => {
  const delta = {ArrowLeft:-2,ArrowRight:2}[event.key];
  if (!delta) return;
  event.preventDefault();
  resize(width + delta);
};

let swarmSignature = '';
function renderSwarm() {
  const run = status.run;
  const workers = (status.agents || status.tasks).filter(task => ['starting','running','testing'].includes(task.status));
  const signature = JSON.stringify([run.state,status.stages,workers.map(task => [task.id,task.model,task.status,task.worker_pid])]);
  if (signature === swarmSignature) return;
  swarmSignature = signature;
  const lead = element('div');
  lead.append(element('strong','Codex'),element('small',stateLabel(run.state)));
  const branch = element('div',null,'swarm-workers');
  for (const task of workers) {
    const button = element('button');
    button.append(element('strong',task.title),element('small',taskLabel(task)+' · '+(task.model||task.id)));
    button.onclick = action(async () => {
      route('tasks');
      await inspect(task.id);
    });
    branch.append(button);
  }
  if (!workers.length) branch.append(element('small','Немає активних воркерів.'));
  const nodes = [lead,branch];
  if (status.stages?.tasks) {
    const stages = status.stages;
    nodes.push(element('div',null,'swarm-stages'));
    nodes.at(-1).append(
      element('small','Тести: '+stages.tests_passed+' пройдено · '+stages.tests_failed+' помилок'),
      element('small','Рев’ю: '+stages.accepted+' / '+stages.reviewed+' прийнято'),
      element('small','Інтегровано: '+stages.integrated),
    );
  }
  $('swarm').replaceChildren(...nodes);
}
function render() {
  $('workers').textContent = status.max_workers == null ? '—' : status.active+' / '+status.max_workers;
  const counts = status.counts || {};
  const total = Object.values(counts).reduce((left,right)=>left+right,0);
  $('counts').textContent = status.project ? (counts.completed || 0)+' / '+total : '—';
  const {input_tokens:input,output_tokens:output,cost_usd:usd} = status.usage || {};
  $('tokens').textContent = input == null && output == null ? '—' : num((input ?? 0)+(output ?? 0));
  $('cost').textContent = cost(usd);
  $('run-state').textContent = stateLabel(status.run.state);
  renderSwarm();
  components();
  controls();
}
async function refresh() {
  if (statusLoading) return;
  statusLoading = true;
  try {
    status = await api('status?limit=5');
    connected = true;
    if (!setup) await loadSetup();
    render();
    if (page === 'overview' || page === 'tasks') await loadTasks();
  } catch (error) {
    connected = false;
    setConnection('Поза мережею','bad');
    controls();
  } finally { statusLoading = false; }
}
function scheduleRefresh() {
  clearTimeout(timer);
  timer = setTimeout(refresh,150);
}
function components() {
  const observed = value => value == null ? '—' : value ? '✓' : '×';
  $('components').textContent = [
    'MCP '+observed(setup?.mcp_connected), 'OpenRouter '+observed(setup?.key_saved),
    'Codex '+observed(setup?.codex_authenticated ?? setup?.codex_installed),'Git '+observed(setup?.git_installed),
  ].join(' · ');
}
async function loadSetup(withDiagnostics = false) {
  setup = await api(withDiagnostics?'diagnostics':'setup');
  $('workspace').title = setup.project;
  $('workspace').textContent = setup.project;
  $('health').replaceChildren();
  const checks = [
    ['Робоча папка',setup.workspace_ready,setup.workspace_error],
    ['Git',setup.git_installed,'Встанови Git і перевір PATH.'],
    ['SQLite',setup.sqlite_ready,setup.workspace_error],
    ['Codex CLI',setup.codex_installed,'Встанови Codex CLI.'],
    ['Вхід у ChatGPT',setup.codex_authenticated,setup.codex_error || 'Виконай codex login.'],
    ['OpenCode CLI',setup.opencode_installed,'Встанови OpenCode CLI.'],
    ['Ключ OpenRouter',setup.key_saved,setup.key_error || 'Збережи ключ.'],
    ['OpenRouter API',setup.openrouter_reachable,setup.openrouter_error],
    ['Перевірка ключа',setup.openrouter_key_valid,setup.openrouter_error],
    ['MCP',setup.mcp_connected,setup.mcp_error],
    ['Моделі',setup.models ? !!setup.models.length : null,setup.models_error || 'Перевір ключ та маршрути OpenRouter.'],
  ];
  for (const [label,value,hint] of checks) {
    const node = element('dd',value == null ? 'Не перевірено' : value ? 'Готово' : hint || 'Недоступно');
    node.dataset.tone = value == null ? '' : value ? 'good' : 'warn';
    $('health').append(element('dt',label),node);
  }
  $('models').replaceChildren(...(setup.models || []).map(model => element('li',model)));
  $('max-workers').value = setup.max_workers ?? '';
  $('retries').value = setup.retries ?? '';
  $('allowed-models').value = (setup.allowed_models || []).join('\n');
  $('open-workspace').disabled = !setup.workspace_ready;
  components();
  controls();
}
function sessionOperation(fn) {
  return action(async () => {
    if (pending) return;
    pending = true;
    controls();
    try { await fn(); await refresh(); }
    finally { pending = false; controls(); }
  });
}
$('start').onclick = sessionOperation(() => api('run',{task:$('prompt').value,approved:$('consent').checked}));
$('stop').onclick = sessionOperation(() => api('run/stop',{}));
$('pause').onclick = sessionOperation(() => api('run/queue',{action:status.queue==='paused'?'resume':'pause'}));
$('open-workspace').onclick = action(() => api('workspace/open',{}));
$('diagnostics').onclick = action(async () => {
  $('diagnostics').disabled = true;
  try { await loadSetup(true); } finally { $('diagnostics').disabled = false; }
});
$('save-key').onclick = action(async () => {
  await api('key',{key:$('key').value.trim()});
  $('key').value = '';
  await loadSetup();
  notice('Ключ збережено.');
});
$('save-settings').onclick = action(async () => {
  await api('settings',{
    max_workers:$('max-workers').valueAsNumber,retries:$('retries').valueAsNumber,
    allowed_models:$('allowed-models').value.split('\n').map(value => value.trim()).filter(Boolean),
  });
  await loadSetup();
  notice('Налаштування збережено.');
});
for (const id of ['prompt','consent']) $(id).addEventListener('input', controls);
setInterval(() => {
  const run = status?.run;
  if (!run?.started_at) return;
  const seconds = Math.max(0,Math.floor((run.ended_at || Date.now()/1000)-run.started_at));
  $('time').textContent = [Math.floor(seconds/3600),Math.floor(seconds/60)%60,seconds%60].map(n=>String(n).padStart(2,'0')).join(':');
},1000);

async function loadHistory() {
  const runs = await api('runs?limit=31&offset='+runsOffset);
  if (!runsOffset) $('run-list').replaceChildren();
  if (!runs.length && !runsOffset) $('run-list').append(element('p','Збережених сесій ще немає.'));
  for (const run of runs.slice(0,30)) {
    const button = element('button',null,'record');
    button.append(element('strong',run.prompt),element('span',stateLabel(run.state)),element('small',date(run.started_at)));
    button.onclick = action(async () => {
      const [tasks,events] = await Promise.all([
        api('tasks?limit=30&run='+run.id),api('events?limit=50&run='+run.id),
      ]);
      const panel = $('run-detail');
      panel.hidden = false;
      panel.replaceChildren(element('h2',run.prompt),details([
        ['Стан',stateLabel(run.state)],['ID',run.id],['Початок',date(run.started_at)],['Завершення',date(run.ended_at)],
        ['Токени Codex',num(run.usage?.input_tokens)+' / '+num(run.usage?.output_tokens)],['Результат',run.result],
      ]));
      for (const task of tasks) panel.append(element('p',task.title+' · '+taskLabel(task)));
      const pre = element('pre',events.map(event=>date(event.at)+' ['+event.source+'] '+event.message).join('\n'));
      panel.append(pre);
    });
    $('run-list').append(button);
  }
  $('more-runs').disabled = runs.length <= 30;
}
$('more-runs').onclick = action(async () => { runsOffset += 30; await loadHistory(); });
async function loadUsage() {
  const runs = await api('runs?limit=50');
  const select = $('usage-run');
  const chosen = select.value;
  select.replaceChildren(new Option('Усі воркери',''),...runs.map(run => new Option(date(run.started_at)+' · '+run.prompt.slice(0,75),run.id)));
  if (runs.some(run => run.id === chosen)) select.value = chosen;
  const models = await api('usage'+(select.value ? '?run='+encodeURIComponent(select.value) : ''));
  const body = $('usage-body');
  const run = runs.find(candidate => candidate.id === select.value) || runs[0];
  const usage = run?.usage;
  body.replaceChildren(element('h2',select.value?'Codex · вибрана сесія':'Codex · остання сесія'),details([
    ['Вхід',num(usage?.input_tokens)],['Кешований вхід',num(usage?.cached_input_tokens)],['Вихід',num(usage?.output_tokens)],
    ['Тривалість',run?.ended_at ? num(Math.round(run.ended_at-run.started_at))+' с' : '—'],
  ]),element('h2','Воркери · за моделлю'));
  if (!models.length) body.append(element('p','Даних про воркерів ще немає.'));
  const pct = (value,total) => total ? Math.round(100*value/total)+'%' : '—';
  for (const model of models) {
    const section = element('section',null,'usage-model');
    section.append(element('h2',model.model || 'Модель не призначено'),details([
      ['Завдання',num(model.tasks)],['Вхід / вихід',num(model.input_tokens)+' / '+num(model.output_tokens)],
      ['Вартість',cost(model.cost_usd)],['Прийнято',num(model.accepted)],
      ['Кешований вхід',num(model.cached_input_tokens)],
      ['Частка прийнятих',pct(model.accepted,model.reviewed)],['Невдалі',pct(model.failed,model.tasks)],
      ['З повторами',pct(model.retried,model.tasks)],['На доопрацювання',pct(model.rework,model.reviewed)],
    ]));
    if (model.reviewed) {
      const meter = element('meter');
      meter.max = model.reviewed;
      meter.value = model.accepted;
      meter.setAttribute('aria-label','Частка прийнятих після рев’ю');
      section.append(meter);
    }
    body.append(section);
  }
}
$('usage-run').onchange = action(loadUsage);
route('overview');
refresh();
connectEvents(scheduleRefresh,text => setConnection(text,text.includes('SSE')?'good':'warn'));
