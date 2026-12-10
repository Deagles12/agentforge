import {iconAction, setIconText} from './icons.js';
import {loadHistory,historyRepeat} from './history.js';
import {$, action, api, element, getProject, notice, num, setProject} from './api.js';
import {connectEvents, recentStreamRows, showConsole} from './console.js';
import {loadTasks, stateLabel, taskLabel} from './tasks.js';
import {updateMcpHealth, renderOverviewStatus, setOverviewHealth, setOverviewStream, tickOverview} from './overview.js';
import {refreshAgents, selectAgent} from './agents.js';

let page = 'overview';
let setup;
let status;
let pending = false;
let connected = false;
let timer;
let statusLoading = false;
let splitConsole = false;
let streamOnline = false;
const activeStates = ['starting','running','stopping'];
const active = () => activeStates.includes(status?.run?.state);
const hasLiveWorkers = () => active() || Boolean(status?.local_scheduler && status?.active);
const showsSession = () => ['overview','tasks','agents','console'].includes(page);
const coordinatorName = value => ({claude:'Claude Code',openrouter:'OpenRouter',codex:'Codex'})[value] || 'Codex';
const storage = {
  get(key) { try { return localStorage.getItem(key); } catch { return null; } },
  set(key,value) { try { localStorage.setItem(key,value); } catch {} },
};
const openrouterCommand = 'python -m agentforge.cli openrouter-chat';
const catalogs = {codex: [], account: [], api: []};
const customMode = new Set();
const modelScope = coordinator => coordinator === 'claude' ? ($('claude-auth').value === 'api' ? 'api' : 'account') : 'codex';
function modelKey(scope) { return 'agentforge.model.'+scope; }
function modelValue(coordinator) { return storage.get(modelKey(modelScope(coordinator))) || ''; }
const modelPickers = new WeakMap();
function updateModelPicker(select, label = 'Модель координатора', {onChoose, allOptions = false} = {}) {
  let sync = modelPickers.get(select);
  if (sync) { sync(); return; }
  select.hidden = true;
  const pane = element('div',null,'model-picker');
  const search = element('input');
  search.type = 'search';
  search.setAttribute('aria-label','Пошук: '+label);
  search.autocomplete = 'off';
  const results = element('div',null,'choice-buttons model-results');
  results.setAttribute('role','group');
  results.setAttribute('aria-label',label);
  const note = element('small',null,'model-note');
  pane.append(search,results,note);
  select.after(pane);
  let signature;
  function listOptions() {
    const query = search.value.trim().toLocaleLowerCase();
    const options = [...select.options].filter(o=>!o.disabled && (!allOptions || o.value));
    const selected = options.find(o=>o.value===select.value);
    const found = options.filter(o=>[o.text,o.value].some(s=>s.toLocaleLowerCase().includes(query)));
    const shown = allOptions ? found : query ? found.slice(0,5) : options.length <= 3 ? options :
      [...new Set([selected,options[0],options.find(o=>o.value==='__custom'),...options.slice(1,3)].filter(Boolean))].slice(0,3);
    return {shown,total:found.length,query};
  }
  function choose(option) {
    if (select.disabled) return;
    if (select.value !== option.value) {
      select.value = option.value;
      select.dispatchEvent(new Event('change',{bubbles:true}));
    }
    search.value = '';
    sync();
    if (onChoose) onChoose();
    else results.querySelector('[aria-pressed=true]')?.focus();
  }
  sync = () => {
    const {shown,total,query} = listOptions();
    search.hidden = !allOptions && select.options.length <= 3;
    search.disabled = select.disabled;
    search.placeholder = allOptions ? 'Знайти модель…' : 'Пошук серед '+select.options.length+' моделей…';
    const next = JSON.stringify([shown.map(o=>[o.value,o.text]),total,query,select.value,select.disabled]);
    if (signature === next) return;
    signature = next;
    results.replaceChildren(...shown.map(option=>{
      const button = setIconText(element('button'),option.value === '__custom' ? 'pencil' : option.value ? 'model' : 'auto',option.text);
      button.type = 'button';
      button.disabled = select.disabled;
      button.title = option.text;
      button.setAttribute('aria-pressed',String(select.value===option.value));
      button.onclick = () => choose(option);
      return button;
    }));
    note.textContent = allOptions && !total && !query ? 'Немає моделей. Онови каталог.' : query && !total ? 'Нічого не знайдено.' : query && total > shown.length ? 'Уточни пошук: '+total+' збігів.' : '';
    note.hidden = !note.textContent;
  };
  search.oninput = sync;
  search.onkeydown = event => {
    if (event.key !== 'Enter') return;
    event.preventDefault();
    event.stopPropagation();
    if (!event.repeat && event.target.value.trim()) {
      const first = listOptions().shown[0];
      if (first) choose(first);
    }
  };
  modelPickers.set(select,sync);
  sync();
}
function renderModelFields() {
  for (const [id,coordinator] of [['codex-model','codex'],['claude-model','claude']]) {
    const scope = modelScope(coordinator);
    const model = modelValue(coordinator);
    const known = catalogs[scope].some(option=>option.id===model);
    const custom = customMode.has(scope) || Boolean(model && !known);
    const controls = [new Option('Стандартна модель CLI',''),
      ...catalogs[scope].map(option=>new Option(option.name+' · '+option.id+
        (option.availability==='unverified'?' · перевірка під час запуску':''),option.id)),
      new Option('Власний ідентифікатор','__custom')];
    $(id).replaceChildren(...controls);
    $(id).value = custom?'__custom':model;
    const input = $(id+'-custom');
    input.hidden = !custom;
    if (document.activeElement!==input || input.dataset.scope!==scope) input.value = custom?model:'';
    input.dataset.scope = scope;
  }
  const match = catalogs[modelScope('claude')].find(model=>model.id===modelValue('claude'));
  $('claude-effort-status').textContent = match?.effort==null?'Доступні рівні effort не підтверджено.':
    match.effort.length?'Effort: '+match.effort.join(', '):'CLI визначає стандартний effort.';
  for (const option of $('claude-effort').options) {
    option.disabled = Boolean(option.value && Array.isArray(match?.effort) && !match.effort.includes(option.value));
  }
  if ($('claude-effort').selectedOptions[0]?.disabled) $('claude-effort').value='';
  renderLaunchChoices();

}
function selectModel(coordinator,value,custom=false) {
  const scope = modelScope(coordinator);
  if (custom) customMode.add(scope); else customMode.delete(scope);
  storage.set(modelKey(scope),value);
  workerSelectionDirty = true;
  $('anthropic-approved').checked = false;
  renderModelFields();
  controls();
}
let apiCatalogRequest;
async function loadModelCatalog(refresh=false) {
  if ($('claude-auth').value!=='api') {
    if (refresh || !setup?.claude_checked_at) {
      const account = await api('claude/account');
      setup = {...setup,...account};
      catalogs.account = account.claude_account_models;
      setOverviewHealth(setup);
      $('claude-diagnostics').textContent = [account.claude_version,
        account.claude_authenticated?'Вхід Claude підтверджено':account.claude_error || (!account.claude_installed?'CLI відсутній':'Вхід не підтверджено')].filter(Boolean).join(' · ');
    }
    renderModelFields();
    $('claude-model-status').textContent = 'Aliases CLI · доступність визначає акаунт.';
    controls();
    return;
  }
  if (catalogs.api.length && !refresh) return;
  if (apiCatalogRequest) return apiCatalogRequest;
  if (!setup?.anthropic_api_configured) {
    $('claude-model-status').textContent = 'ANTHROPIC_API_KEY відсутній у середовищі AgentForge.';
    return;
  }
  apiCatalogRequest = (async () => {
    try {
      catalogs.api = await api('claude/models',{approved:true});
      if ($('claude-auth').value==='api') $('claude-model-status').textContent = num(catalogs.api.length)+' моделей у каталозі API';
    } catch (error) {
      if ($('claude-auth').value==='api') $('claude-model-status').textContent = error.message;
    } finally {
      apiCatalogRequest = null;
      renderModelFields();
    }
  })();
  return apiCatalogRequest;
}
function coordinatorOptions(coordinator) {
  if (coordinator==='openrouter') return {model:openrouterModel,effort:'',auth:'account',api_approved:false};
  return {model:modelValue(coordinator),effort:$(coordinator+'-effort').selectedOptions[0]?.disabled?'':$(coordinator+'-effort').value,
    auth:coordinator==='claude'?$('claude-auth').value:'account',api_approved:$('anthropic-approved').checked};
}
function startBlocker() {
  const coordinator = $('default-coordinator').value;
  const options = coordinatorOptions(coordinator);
  if (!connected || !setup) return 'Сервер AgentForge ще недоступний. Перевір запущене вікно сервера.';
  if (!setup.workspace_ready) return setup.workspace_error || 'Робоча папка недоступна.';
  if (coordinator==='openrouter') return 'OpenRouter запускається окремо. У папці проєкту виконай: '+openrouterCommand;
  if (!setup[coordinator+'_installed']) return 'CLI '+coordinatorName(coordinator)+' не знайдено в PATH.';
  if (!setup.opencode_installed) return 'OpenCode CLI не знайдено в PATH.';
  if (!setup.key_saved) return 'Збережи ключ OpenRouter у налаштуваннях.';
  if (options.auth==='api' && !setup.anthropic_api_configured) return 'Встанови ANTHROPIC_API_KEY у середовищі AgentForge.';
  if (!$('prompt').value.trim()) return 'Введи завдання.';
  if (customMode.has(modelScope(coordinator)) && !options.model) return 'Вкажи власний ідентифікатор моделі.';
  if (!setup.openrouter_consent) return 'Дозволь безкоштовних воркерів OpenRouter у налаштуваннях.';
  if (requiresBilling(coordinator,options) && !options.api_approved) return 'Підтвердь платне використання для цієї сесії.';
  return '';
}
function requiresBilling(coordinator,options) {
  return options.auth==='api' || (coordinator==='claude' && /^(?:claude-)?fable(?:$|[-\[])/i.test(options.model));
}
function feedback(message='',tone='unknown') {
  setIconText($('run-feedback'),tone === 'bad' ? 'error' : tone === 'warn' ? 'wait' : 'system',message);
  $('run-feedback').hidden = !message;
  $('run-feedback').dataset.tone = tone;
}
const choiceGlyphs = {
  'provider-choices': {codex:'terminal',claude:'coordinator',openrouter:'cloud'},
  'effort-choices': {'':'settings',low:'low',medium:'medium',high:'high',xhigh:'xhigh',max:'xhigh'},
  'mode-choices': {auto:'auto',swarm:'agents',direct:'direct'},
  'auth-choices': {account:'profile',api:'key'},
};
function choiceGlyph(group,value) {
  if (group.id === 'project-choices') return 'folder';
  if (group.id === 'profile-choices') return 'profile';
  return choiceGlyphs[group.id]?.[value] || 'settings';
}
function renderChoiceBar(select, group) {
  const options = [...select.options];
  const key = JSON.stringify([select.id,options.map(o=>[o.value,o.text,o.disabled])]);
  if (key !== group.dataset.options) {
    group.dataset.options = key;
    group.replaceChildren(...options.map(option=>{
      const button = setIconText(element('button'),choiceGlyph(group,option.value),option.text);
      button.type = 'button';
      button.title = option.title || option.text;
      button.onclick = () => {
        if (select.disabled || option.disabled || select.value === option.value) return;
        select.value = option.value;
        select.dispatchEvent(new Event('change',{bubbles:true}));
        renderChoiceBar(select,group);
      };
      return button;
    }));
  }
  options.forEach((option,index)=>{
    const button = group.children[index];
    button.disabled = select.disabled || option.disabled;
    button.setAttribute('aria-pressed',String(select.value === option.value));
  });
}
function renderLaunchChoices() {
  const provider = $('default-coordinator').value;
  const effort = provider === 'openrouter' ? null : $(provider+'-effort');
  $('effort-control').hidden = !effort;
  if (effort) renderChoiceBar(effort,$('effort-choices'));
  renderChoiceBar($('native-mode'),$('mode-choices'));
  renderChoiceBar($('claude-auth'),$('auth-choices'));
}
function syncWorkAreas() {
  if (page === 'overview') {
    $('agents').hidden = !hasLiveWorkers();
    $('swarm-config').hidden = hasLiveWorkers();
    $('worker-jump').href = hasLiveWorkers() ? '#agents' : '#swarm-config';
  }
  $('top-panel').hidden = !showsSession() || !(active() || status?.local_scheduler);
}
function controls() {
  const coordinator = $('default-coordinator').value;
  const options = coordinatorOptions(coordinator);
  const apiMode = options.auth==='api';
  $('anthropic-consent').hidden = !requiresBilling(coordinator,options);
  $('anthropic-consent-text').textContent = apiMode?'Дозволяю платні запити Anthropic API для цієї сесії.':'Дозволяю можливе використання платних кредитів Claude для Fable.';
  for (const id of ['default-coordinator','claude-auth','claude-model','codex-model','claude-effort','codex-effort',
                    'claude-model-custom','codex-model-custom','openrouter-model','native-mode']) {
    $(id).disabled = pending || active();
  }
  const hasTask = Boolean($('prompt').value.trim());
  const opensChat = coordinator === 'openrouter';
  $('start').hidden = opensChat;
  $('start').disabled = pending || active() || !hasTask || opensChat;
  const hint = opensChat ? 'Для OpenRouter відкрий чат кнопкою нижче.' :
    active() ? 'Уже виконується задача.' :
    !hasTask ? 'Спочатку опиши бажаний результат.' : 'Поточні налаштування застосуються під час запуску.';
  if ($('start-hint').textContent !== hint) $('start-hint').textContent = hint;
  $('tp-launch').hidden = coordinator!=='openrouter';
  $('launch-chat').disabled = pending || !connected || !setup?.chat_launch;
  $('launch-chat').title = setup?.chat_launch ? '' : 'Автозапуск доступний на Windows. Скопіюй команду.';
  renderChoiceBar($('default-coordinator'),$('provider-choices'));
  renderLaunchChoices();
  syncWorkAreas();
  renderTopPanel();
  $('stop').hidden = !(active() || status?.local_scheduler);
  $('stop').disabled = pending || !connected || !(active() || status?.local_scheduler) || status.run.state === 'stopping';
  $('pause').disabled = pending || !connected || !(active() || status?.local_scheduler);
  const paused = status?.queue === 'paused';
  setIconText($('pause'),paused ? 'launch' : 'pause',paused ? 'Відновити чергу' : 'Пауза черги');
}
function renderTopPanel() {
  const text = (id,value) => { if ($(id).textContent!==value) $(id).textContent = value; };
  $('tp-queue').dataset.tone = status?.queue === 'paused' ? 'warn' : status?.queue ? 'good' : 'unknown';
  text('tp-queue',status?.queue==='paused'?'на паузі':status?.queue ? 'працює' : '—');
}
function renderRunStatus() {
  const run = status.run;
  $('live-reply').hidden = !run.reply;
  if (run.reply) $('run-reply').textContent = run.reply;
  if (!run.id) return;
  if (run.error) { feedback(stateLabel(run.state)+' · '+run.error,'bad'); return; }
  if (run.state==='starting') { feedback('Перевірка авторизації '+coordinatorName(run.coordinator)+'…','warn'); return; }
  if (run.state==='running') {
    const workers = status.agents || [];
    const stages = status.stages || {};
    const phase = workers.some(task=>task.status==='testing')?'Тестування':
      workers.length?'Виконання воркерами':stages.reviewed?'Рев’ю':
      stages.tasks?'Делегування':'Координатор працює';
    const mcp = run.mcp_state==='connected'?'MCP підключено':run.mcp_state==='error'?'Помилка MCP':'Очікується подія MCP';
    feedback(phase+' · '+mcp,'warn');
    return;
  }
  feedback(stateLabel(run.state),run.state==='failed'?'bad':run.state==='completed'?'good':'unknown');
}
function setConnection(text, tone) {
  setIconText($('connection'),tone === 'good' ? 'online' : tone === 'bad' ? 'offline' : 'warning',text);
  $('connection').dataset.tone = tone;
}
let nativeLoading = false;
async function loadNativeSessions() {
  if (page!=='overview' || nativeLoading) return;
  nativeLoading=true;
  try {
    const rows=await api('native/sessions');
    $('native-sessions').hidden = page!=='overview' || (!rows.length && !['swarm','direct'].includes(setup?.native_mode));
    $('native-session-list').replaceChildren(...(rows.length ? rows.map(row=>element('p',
      [coordinatorName(row.coordinator),row.model,row.project || setup?.project,num(row.active)+' активних',num(row.tasks?.completed)+' завершено'].filter(Boolean).join(' · ')))
      : [element('small','Активних нативних сесій немає.')]));
  } finally {nativeLoading=false;}
}
const executionPages = new Set(['tasks','agents','console','history']);
let lastExecutionPage = 'tasks';
const primaryNav = [...$('nav').querySelectorAll('[data-page]')];
const executionNav = [...$('execution-menu').querySelectorAll('[data-execution-page]')];
function currentButton(button, current) {
  if (current) button.setAttribute('aria-current','page');
  else button.removeAttribute('aria-current');
}
function route(next, load = true) {
  if (next === 'execution') next = lastExecutionPage;
  const inExecution = executionPages.has(next);
  if (inExecution) lastExecutionPage = next;
  page = next;
  $('main').dataset.view = next;
  $('execution-header').hidden = !inExecution;
  const section = inExecution ? 'execution' : next;
  primaryNav.forEach(button => currentButton(button,button.dataset.page === section));
  executionNav.forEach(button => currentButton(button,inExecution && button.dataset.executionPage === next));
  const shown = {
    overview:['launch-board','work-status','swarm-config','compose','native-sessions','agents','session'],
    agents:['work-status','session','agents','agent-inspector'],
    tasks:['work-status','session','desk','tasks','console'],
    console:splitConsole?['work-status','session','desk','console','tasks','split']:['work-status','session','desk','console'],
    history:['history'],settings:['settings','system'],
  };
  for (const id of ['launch-board','work-status','top-panel','swarm-config','native-sessions','compose','system','agents','session','agent-inspector','desk','console','tasks','split','history','settings']) {
    $(id).hidden = !shown[next].includes(id);
  }
  syncWorkAreas();
  $('desk').classList.toggle('single',next!=='console' || !splitConsole);
  $('console-tasks').setAttribute('aria-pressed',String(splitConsole));
  if (next==='history') action(()=>loadHistory())();
  if (next==='console' || next==='tasks') showConsole();
  if (next==='overview') { action(()=>loadModelCatalog())(); action(()=>loadWorkerCatalog())(); }
  if (next==='tasks' || next==='console' && splitConsole) action(loadTasks)();
  if (connected && showsSession()) renderOverviewStatus(status,overviewActions);
  if (next==='overview' && connected) loadNativeSessions().catch(error=>notice(error.message));
  if (next==='agents' && load) action(()=>refreshAgents(status))();
}
for (const button of primaryNav) button.onclick = () => route(button.dataset.page);
for (const button of executionNav) button.onclick = () => route(button.dataset.executionPage);
const toggleNav = compact => {
  document.body.classList.toggle('compact',compact);
  $('nav-toggle').setAttribute('aria-expanded',String(!compact));
  $('nav-toggle').setAttribute('aria-label',compact?'Розгорнути навігацію':'Згорнути навігацію');
  storage.set('agentforge.nav',compact?'1':'0');
};
toggleNav(storage.get('agentforge.nav')==='1');
$('nav-toggle').onclick = () => toggleNav(!document.body.classList.contains('compact'));

const separator = $('split');
let width = Number(storage.get('agentforge.split')) || 62;
function resize(value) {
  width = Math.round(Math.min(75,Math.max(30,value)));
  $('desk').style.setProperty('--console-width',width+'%');
  separator.setAttribute('aria-valuenow',String(width));
  storage.set('agentforge.split',String(width));
}
resize(width);
separator.onpointerdown = event => separator.setPointerCapture(event.pointerId);
separator.onpointermove = event => {
  if (!separator.hasPointerCapture(event.pointerId)) return;
  const bounds = $('desk').getBoundingClientRect();
  resize(100*(event.clientX-bounds.left)/bounds.width);
};
separator.onkeydown = event => {
  const delta = {ArrowLeft:-2,ArrowRight:2}[event.key];
  if (!delta) return;
  event.preventDefault();
  resize(width+delta);
};
$('console-tasks').onclick = () => { splitConsole = !splitConsole; route('console'); };

function setupFilterBar(scope, all, advanced, trigger) {
  const panel = $(scope === 'task' ? 'tasks' : 'console');
  const count = $(scope+'-filter-count');
  const reset = $(scope+'-reset');
  const isActive = id => $(id).value.trim() !== (id === 'task-sort' ? 'new' : '');
  const update = () => {
    const n = advanced.filter(isActive).length;
    count.textContent = String(n);
    count.hidden = !n;
    reset.hidden = !all.some(isActive);
  };
  panel.addEventListener('input', event => {
    if (all.includes(event.target.id)) update();
  });
  reset.onclick = () => {
    for (const id of all) $(id).value = id === 'task-sort' ? 'new' : '';
    $(trigger).dispatchEvent(new Event('input',{bubbles:true}));
    $(scope+'-search').focus();
  };
  update();
}
const taskAdvanced = ['task-session','task-model','task-attempt','task-sort'];
const eventAdvanced = ['event-task','event-session','event-model','event-attempt'];
setupFilterBar('task',['task-search','task-filter',...taskAdvanced],taskAdvanced,'task-search');
setupFilterBar('event',['event-search','source',...eventAdvanced],eventAdvanced,'event-model');

const openAgent = id => action(async () => { route('agents',false); await selectAgent(id); await refreshAgents(status); })();
const overviewActions = {
  openAgent,
  openSession: () => {
    if (page !== 'overview') route('overview');
    $('session').scrollIntoView({block:'nearest'});
  },
};
let lastAgentRefresh = 0;
let lastNativeRefresh = 0;

let refreshAgain = false;
async function refresh() {
  if (statusLoading) { refreshAgain = true; return; }
  statusLoading = true;
  try {
    status = await api('status?limit=5');
    const limits = status.run.subscription_limits;
    $('claude-limits').textContent = limits?.length ? limits.map(row=>[
      row.scope?.model?.display_name || row.kind, num(row.percent)+'%',
      row.resets_at ? new Date(row.resets_at).toLocaleString('uk-UA') : '',
    ].filter(Boolean).join(' · ')).join(' | ') : 'Ліміти підписки: недоступно';
    connected = true;
    if (!setup) await loadSetup();
    if (showsSession()) renderOverviewStatus(status,overviewActions);
    renderRunStatus();
    components();
    controls();
    if (showsSession()) updateMcpHealth(recentStreamRows());
    if (page === 'overview') {
      if (Date.now()-lastNativeRefresh >= 4000) {
        lastNativeRefresh = Date.now();
        loadNativeSessions().catch(error=>notice(error.message));
      }
    }
    if (page === 'agents' && Date.now()-lastAgentRefresh>=1500) {
      lastAgentRefresh = Date.now();
      action(()=>refreshAgents(status))();
    }
    if (page === 'tasks' || page === 'console' && splitConsole) await loadTasks();
  } catch (error) {
    connected = false;
    setConnection('Поза мережею','bad');
    controls();
  } finally {
    statusLoading = false;
    if (refreshAgain) { refreshAgain = false; scheduleRefresh(); }
  }
}
// ~4 refreshes/s at most however many SSE events arrive
function scheduleRefresh() {
  if (timer || document.hidden) return;
  timer = setTimeout(() => { timer = undefined; if (!document.hidden) refresh(); },250);
}
function components() {
  const coordinator = $('default-coordinator').value;
  const statuses = [
    ['MCP',setup?.mcp_connected],['OpenRouter',setup?.key_saved],
    [coordinatorName(coordinator),setup?.[coordinator+'_authenticated']],['Git',setup?.git_verified],
  ];
  const strip = $('components');
  const signature = JSON.stringify(statuses);
  if (strip.dataset.signature === signature) return;
  strip.dataset.signature = signature;
  strip.replaceChildren(...statuses.map(([name,value]) => {
    const chip = setIconText(element('span'),value == null ? 'wait' : value ? 'ready' : 'error',name);
    chip.title = value == null ? name+' · Не перевірено' : name+(value?' · Готово':' · Не готово');
    chip.setAttribute('aria-label',chip.title);
    chip.dataset.tone = value == null ? 'unknown' : value ? 'good' : 'bad';
    return chip;
  }));
}
async function loadSetup(withDiagnostics = false) {
  const result = await api(withDiagnostics?'diagnostics':'setup');
  setup = withDiagnostics ? result : {...setup,...result};
  setOverviewHealth(setup);
  $('workspace').title = setup.project;
  $('workspace').textContent = setup.project;
  $('health').replaceChildren();
  const checks = [
    ['Робоча папка',setup.workspace_ready,setup.workspace_error],
    ['Git',setup.git_installed,'Встанови Git і перевір PATH.'],
    ['SQLite',setup.sqlite_ready,setup.workspace_error],
    ['Codex CLI',setup.codex_installed,'Встанови Codex CLI.'],
    ['Вхід у ChatGPT',setup.codex_authenticated,setup.codex_error || 'Виконай codex login.'],
    ['Claude Code CLI',setup.claude_installed,'Встанови Claude Code CLI.'],
    ['Вхід у Claude Code',setup.claude_authenticated,setup.claude_error || 'Виконай claude auth login.'],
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
  const mcp = setup.mcp_connected == null?'MCP не перевірено':setup.mcp_connected?'MCP готовий':'MCP недоступний';
  $('codex-diagnostics').textContent = [setup.codex_authenticated?'Вхід у ChatGPT підтверджено':setup.codex_error || 'Перевір вхід у ChatGPT',mcp].join(' · ');
  if (setup.codex_models) catalogs.codex = setup.codex_models.map(id=>({id,name:id}));
  if (setup.claude_account_models) catalogs.account = setup.claude_account_models;
  renderModelFields();
  if ($('claude-auth').value==='api' && setup.anthropic_api_configured && !catalogs.api.length) loadModelCatalog();
  $('claude-diagnostics').textContent = [setup.claude_version,
    setup.claude_authenticated?'Вхід підтверджено · '+setup.claude_auth_method:setup.claude_error || (setup.claude_installed?'Перевір вхід Claude':'CLI відсутній'),mcp].filter(Boolean).join(' · ');
  $('retries').value = setup.retries ?? '';
  $('worker-isolation').value = setup.worker_isolation || 'best_effort';
  $('openrouter-consent').checked = setup.openrouter_consent === true;
  $('access-mode').value = setup.access_mode || 'workspace';
  $('access-paths').value = (setup.access_directories || []).join('\n');
  $('access-mode').onchange();
  if (!workerSelectionDirty) {
    workerCount = setup.max_workers ?? 3;
    $('native-mode').value = setup.native_mode || 'auto';
    $('default-coordinator').value = setup.coordinator || $('default-coordinator').value;
    openrouterModel = setup.openrouter_model || '';
    const provider = $('default-coordinator').value;
    const saved = setup.coordinator_options;
    if (saved && provider!=='openrouter') {
      if (provider==='claude') $('claude-auth').value = saved.auth;
      storage.set(modelKey(modelScope(provider)),saved.model);
      $(provider+'-effort').value = saved.effort;
      renderModelFields();
    }
    workerModels = [...(setup.worker_models || [])];
    workerFallbacks = [...(setup.worker_fallbacks || [])];
    workerNames = [...(setup.worker_names || [])];
    workerRoles = [...(setup.worker_roles || [])];
  }
  showCoordinatorSettings();
  renderWorkerCatalog();
  renderProfiles();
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
$('default-coordinator').value = storage.get('agentforge.coordinator') === 'claude' ? 'claude' : 'codex';
function showCoordinatorSettings() {
  const provider = $('default-coordinator').value;
  for (const name of ['codex','claude','openrouter']) $(name+'-settings').hidden = name!==provider;
}
$('default-coordinator').onchange = () => {
  workerSelectionDirty = true;
  showCoordinatorSettings();
  $('anthropic-approved').checked = false;
  controls();
  if ($('default-coordinator').value==='claude') action(()=>loadModelCatalog())();
  if ($('default-coordinator').value==='openrouter') action(()=>loadWorkerCatalog())();
};
$('native-mode').onchange = () => { workerSelectionDirty = true; };
for (const id of ['codex-effort','claude-effort','claude-auth']) {
  const control = $(id);
  const saved = storage.get('agentforge.'+id);
  if (saved != null) control.value = saved;
  control.onchange = () => {
    storage.set('agentforge.'+id,control.value);
    workerSelectionDirty = true;
    $('anthropic-approved').checked = false;
    renderModelFields();
    if (id==='claude-auth') action(()=>loadModelCatalog())();
    controls();
  };
}
for (const [id,type] of [['codex-model','codex'],['claude-model','claude']]) {
  $(id).onchange = () => {
    const coordinator = type || $('default-coordinator').value;
    if ($(id).value === '__custom') {
      selectModel(coordinator,modelValue(coordinator),true);
      $(id+'-custom').focus();
    } else selectModel(coordinator,$(id).value);
  };
  $(id+'-custom').onchange = () => {
    const value = $(id+'-custom').value.trim();
    if (/^sk-/i.test(value) || !/^(?:[a-z0-9][a-z0-9_.:-]*(?:\[[a-z0-9-]+\])?)?$/i.test(value) || value.length>100) {
      notice('Вкажи ідентифікатор або alias моделі.');
      renderModelFields();
      return;
    }
    selectModel(type || $('default-coordinator').value,value,true);
  };
}
$('claude-model-list').onclick = action(()=>loadModelCatalog(true));
for (const coordinator of ['codex','claude']) {
  const key = modelKey(modelScope(coordinator));
  const legacy = storage.get('agentforge.'+coordinator+'-model');
  if (!storage.get(key) && legacy && !/^sk-/i.test(legacy) && /^[a-z0-9][a-z0-9_.:-]{0,99}$/i.test(legacy)) storage.set(key,legacy);
}
renderModelFields();
setInterval(() => {
  if (!document.hidden && page==='overview' && $('claude-auth').value==='account' && !setup?.claude_authenticated) loadModelCatalog(true).catch(()=>{});
},20000);
$('compose').onsubmit = async event => {
  event.preventDefault();
  if (pending || active()) return;
  const blocker = startBlocker();
  if (blocker) { feedback(blocker,'bad'); return; }
  pending = true;
  feedback('Перевіряю налаштування та надсилаю завдання…','warn');
  $('live-reply').hidden = true;
  controls();
  try {
    await applySwarm();
    workerSelectionDirty = false;
    await api('run',{task:$('prompt').value,configured:true,api_approved:$('anthropic-approved').checked});
    $('anthropic-approved').checked = false;
    feedback('Завдання прийнято. Очікується запуск координатора…','warn');
    await refresh();
  } catch (error) {
    feedback(error.message,'bad');
    console.error('AgentForge:',error.message);
  } finally {
    pending = false;
    controls();
  }
};
$('compose').onkeydown = event => {
  if (event.key==='Enter' && event.ctrlKey && !event.repeat) {
    event.preventDefault();
    $('compose').requestSubmit();
  }
};
$('stop').onclick = sessionOperation(async () => {
  feedback('Надсилаю запит на зупинку…','warn');
  try { await api('run/stop',{}); }
  catch (error) { feedback(error.message,'bad'); throw error; }
});
$('pause').onclick = sessionOperation(() => api('run/queue',{action:status.queue==='paused'?'resume':'pause'}));
$('launch-chat').onclick = action(async () => {
  await api('openrouter/launch',{});
  notice('Чат OpenRouter відкрито в окремому вікні консолі.');
});
$('copy-command').onclick = action(async () => {
  await navigator.clipboard.writeText(openrouterCommand);
  notice('Команду скопійовано. Виконай її в папці проєкту.');
});
$('open-workspace').onclick = action(() => api('workspace/open',{}));
$('diagnostics').onclick = action(async () => {
  $('diagnostics').disabled = true;
  try { await loadSetup(true); } finally { $('diagnostics').disabled = false; }
});
$('save-key').onclick = action(async () => {
  await api('key',{key:$('key').value.trim()});
  $('key').value = '';
  await loadSetup(true);
  notice('Ключ збережено.');
});
let workerCatalog;
let workerCatalogRequest;
let workerSelectionDirty = false;
let workerCount = 3;
let openrouterModel = "";
let workerModels = [];
let workerFallbacks = [];
let workerNames = [];
let workerRoles = [];
let openWorkerEditor = -1;
const activeSlots = values => Array.from({length:workerCount}, (_,index)=>values[index] || '');

function renderWorkerCatalog() {
  const rows = workerCatalog || [];
  const coordinator = $('openrouter-model');
  coordinator.replaceChildren(new Option('Оберіть модель',''),
    ...rows.filter(row=>row.tools===true).map(row=>new Option(row.name,row.id)));
  if (openrouterModel && ![...coordinator.options].some(option=>option.value===openrouterModel)) {
    coordinator.append(new Option(openrouterModel+' · маршрут не підтверджено',openrouterModel));
  }
  coordinator.value = openrouterModel;
  const showStatus = () => {
    const compatible = rows.some(row=>row.id===openrouterModel && row.tools===true);
    const text = !openrouterModel?'Оберіть безкоштовну модель з інструментами':
      !compatible?'Моделі немає в завантаженому каталозі':
      !setup?.key_saved?'Збережи ключ OpenRouter у розширених налаштуваннях':
      !setup?.opencode_installed?'OpenCode CLI не знайдено':'Безкоштовна модель у каталозі · ключ збережено';
    const status = $('openrouter-coordinator-status');
    status.textContent = text;
    status.classList.toggle('good',Boolean(compatible && setup?.key_saved && setup?.opencode_installed));
  };
  coordinator.onchange = () => { openrouterModel = coordinator.value; workerSelectionDirty = true; showStatus(); };
  showStatus();
  const syncCount = () => {
    const manual = activeSlots(workerModels).filter(Boolean).length;
    $('worker-count').textContent = workerCount+' / 5 · Автовибір: '+(workerCount-manual)+' · Вручну: '+manual;
  };
  syncCount();
  const catalogNote = $('catalog-status');
  if (workerCatalog && !catalogNote.dataset.error) {
    catalogNote.textContent = rows.length ? 'У каталозі: '+rows.length : 'Каталог порожній. Спробуй оновити.';
  }
  $('add-worker').disabled = workerCount >= 5;
  $('worker-model-slots').replaceChildren(...Array.from({length:workerCount}, (_, index)=>{
    const label = element('div', null, 'catalog-model');
    const workerTitle = setIconText(element('strong'),'worker',workerNames[index] || 'Воркер '+(index+1));
    label.append(workerTitle);
    const field = element('div');
    const select = element('select');
    const model = workerModels[index] || '';
    select.setAttribute('aria-label', 'Модель воркера '+(index+1));
    select.append(new Option('Автовибір', ''));
    for (const row of rows) select.append(new Option(row.name, row.id));
    if (model && !rows.some(row=>row.id===model)) select.append(new Option(model,model));
    select.value = model;
    const details = element('small',null,'worker-model-hint');
    details.setAttribute('aria-live','polite');
    const reserve = element('small',null,'worker-reserve');
    const updateDetails = () => {
      const row = rows.find(entry=>entry.id===select.value);
      details.textContent = row ? 'Модель вибрано вручну' :
        select.value ? 'Моделі немає в поточному каталозі' : 'Автовибір підбирає модель під завдання.';
      details.dataset.tone = select.value && !row ? 'warn' : 'unknown';
      const id = workerFallbacks[index];
      reserve.textContent = id ? 'Резерв: '+(rows.find(row=>row.id===id)?.name || id) : '';
      reserve.hidden = !id || openWorkerEditor === index;
    };
    select.onchange = () => {
      workerModels[index] = select.value;
      workerSelectionDirty = true;
      updateDetails();
      syncCount();
      syncModelActions();
    };
    updateDetails();
    const advanced = element('div',null,'worker-fields');
    advanced.id = 'worker-options-'+index;
    const fallback = select.cloneNode(true);
    fallback.setAttribute('aria-label', 'Резервна модель воркера '+(index+1));
    fallback.options[0].textContent = 'Без резервної моделі';
    const fallbackId = workerFallbacks[index] || '';
    if (fallbackId && ![...fallback.options].some(option=>option.value===fallbackId)) {
      fallback.append(new Option(fallbackId,fallbackId));
    }
    fallback.value = fallbackId;
    fallback.onchange = () => {
      workerFallbacks[index] = fallback.value;
      workerSelectionDirty = true;
      updateDetails();
    };
    let nameInput;
    for (const [title, values] of [['Назва',workerNames],['Роль',workerRoles]]) {
      const input = element('input');
      input.maxLength = 80;
      input.value = values[index] || '';
      input.placeholder = values === workerNames ? 'Напр. Рев’юер' : 'Напр. перевіряє тести';
      if (values === workerNames) nameInput = input;
      input.oninput = () => {
        values[index] = input.value;
        if (values === workerNames) setIconText(workerTitle,'worker',input.value || 'Воркер '+(index+1));
        workerSelectionDirty = true;
      };
      const row = element('label',title);
      row.append(input);
      advanced.append(row);
    }
    const fallbackLabel = element('div',null,'model-control');
    fallbackLabel.append(element('span','Резервна модель'));
    fallbackLabel.append(fallback);
    advanced.append(fallbackLabel);
    const remove = element('button',null,'remove-worker');
    remove.type = 'button';
    iconAction(remove,'trash','Видалити воркера '+(index+1));
    remove.disabled = workerCount <= 1;
    remove.onclick = () => {
      for (const list of [workerModels, workerFallbacks, workerNames, workerRoles]) list.splice(index,1);
      workerCount--;
      if (openWorkerEditor === index) openWorkerEditor = -1;
      else if (openWorkerEditor > index) openWorkerEditor--;
      workerSelectionDirty = true;
      renderWorkerCatalog();
      const next = $('worker-model-slots').children[Math.min(index,workerCount-1)];
      (next.querySelector('.remove-worker:not(:disabled)') || $('add-worker')).focus();
    };
    const modelLabel = element('div',null,'model-control');
    const modelChoices = element('div',null,'worker-model-actions');
    const autoModel = setIconText(element('button'),'auto','Автовибір');
    autoModel.type = 'button';
    const manualModel = element('button',null,'choose-worker-model');
    manualModel.type = 'button';
    const modelPanel = element('div',null,'worker-model-panel');
    modelPanel.id = 'worker-model-picker-'+index;
    modelPanel.hidden = true;
    manualModel.setAttribute('aria-controls',modelPanel.id);
    const syncModelActions = () => {
      const modelName = select.value ? select.selectedOptions[0]?.text : '';
      autoModel.setAttribute('aria-pressed',String(!select.value));
      setIconText(manualModel,'model',modelName || 'Вибрати модель');
      manualModel.dataset.selected = String(Boolean(select.value));
      manualModel.setAttribute('aria-label',modelName ? 'Змінити модель: '+modelName : 'Вибрати модель воркера '+(index+1));
      manualModel.title = modelName || '';
    };
    const showModels = (open,returnFocus = false) => {
      modelPanel.hidden = !open;
      manualModel.setAttribute('aria-expanded',String(open));
      if (open) modelPanel.querySelector('input')?.focus();
      else if (returnFocus) manualModel.focus();
    };
    autoModel.onclick = () => {
      if (select.value) {
        select.value = '';
        select.dispatchEvent(new Event('change',{bubbles:true}));
        updateModelPicker(select);
      }
      showModels(false);
    };
    manualModel.onclick = () => showModels(modelPanel.hidden);
    modelPanel.onkeydown = event => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      event.stopPropagation();
      showModels(false,true);
    };
    syncModelActions();
    showModels(false);
    modelChoices.append(autoModel,manualModel);
    modelPanel.append(select);
    modelLabel.append(modelChoices,modelPanel,details,reserve);
    updateModelPicker(select,'Модель воркера '+(index+1),{allOptions:true,onChoose:()=>showModels(false,true)});
    updateModelPicker(fallback,'Резерв воркера '+(index+1));
    field.className = 'worker-controls';
    field.append(modelLabel,advanced);
    const edit = iconAction(element('button'),'pencil','Додаткові параметри воркера '+(index+1));
    edit.type = 'button';
    edit.setAttribute('aria-controls',advanced.id);
    const setOpen = open => {
      advanced.hidden = !open;
      edit.setAttribute('aria-expanded',String(open));
      reserve.hidden = open || !workerFallbacks[index];
    };
    setOpen(openWorkerEditor === index);
    edit.onclick = () => {
      const open = advanced.hidden;
      if (open) {
        const previous = $('worker-model-slots').querySelector('[aria-expanded="true"]');
        previous?.click();
      }
      openWorkerEditor = open ? index : -1;
      setOpen(open);
      if (open) nameInput.focus();
    };
    advanced.onkeydown = event => {
      if (event.key !== 'Escape') return;
      openWorkerEditor = -1;
      setOpen(false);
      edit.focus();
    };
    const tools = element('div',null,'worker-icon-actions');
    tools.append(edit,remove);
    label.append(field,tools);
    return label;
  }));
}
async function loadWorkerCatalog(force=false) {
  if (workerCatalog && !force) return;
  if (workerCatalogRequest) return workerCatalogRequest;
  delete $('catalog-status').dataset.error;
  $('catalog-status').textContent='Завантаження каталогу…';
  workerCatalogRequest=(async()=>{
    try {
      workerCatalog=await api('model-catalog');
    } catch(error) { $('catalog-status').dataset.error='true'; $('catalog-status').textContent=error.message; }
    finally { workerCatalogRequest=null;renderWorkerCatalog(); }
  })();
  return workerCatalogRequest;
}
$('add-worker').onclick = () => {
  if (workerCount>=5) return;
  for (const list of [workerModels,workerFallbacks,workerNames,workerRoles]) list[workerCount] = '';
  workerCount++;
  workerSelectionDirty = true;
  renderWorkerCatalog();
  $('worker-model-slots').lastElementChild.querySelector('.choose-worker-model')?.focus();
};
$('catalog-reload').onclick=action(()=>loadWorkerCatalog(true));
$('access-mode').onchange = () => { $('access-paths-label').hidden = $('access-mode').value!=='custom'; };
const profileKey = () => 'agentforge.swarm-profiles:'+setup?.project;
function readProfiles() {
  try { return JSON.parse(storage.get(profileKey()) || '[]'); }
  catch { return []; }
}
function renderProfiles() {
  const profile = $('swarm-profile');
  const previous = profile.value;
  profile.replaceChildren(new Option('Своя конфігурація',''),
    ...readProfiles().map((row,index)=>new Option(row.name,String(index))));
  profile.value = [...profile.options].some(option=>option.value===previous) ? previous : '';
  renderChoiceBar(profile,$('profile-choices'));
}
$('save-profile').onclick = action(() => {
  const name = $('profile-name').value.trim();
  if (!name) throw new Error('Вкажи назву профілю.');
  const profiles = readProfiles().filter(profile=>profile.name!==name);
  profiles.push({
    name, coordinator:$('default-coordinator').value, openrouterModel,
    mode:$('native-mode').value, workers:workerCount,
    models:activeSlots(workerModels), fallbacks:activeSlots(workerFallbacks),
    names:activeSlots(workerNames), roles:activeSlots(workerRoles),
    codex:modelValue('codex'), claude:modelValue('claude'),
    codexEffort:$('codex-effort').value, claudeEffort:$('claude-effort').value, claudeAuth:$('claude-auth').value,
  });
  storage.set(profileKey(),JSON.stringify(profiles));
  $('profile-name').value = '';
  renderProfiles();
  $('swarm-profile').value = String(profiles.length-1);
  renderChoiceBar($('swarm-profile'),$('profile-choices'));
  notice('Профіль збережено.');
});
$('swarm-profile').onchange = () => {
  if ($('swarm-profile').value==='') return;
  const profile = readProfiles()[Number($('swarm-profile').value)];
  if (!profile) return;
  $('default-coordinator').value = profile.coordinator;
  $('native-mode').value = profile.mode;
  workerCount = Math.max(1,Math.min(5,Number(profile.workers) || 3));
  openrouterModel = profile.openrouterModel;
  workerModels = [...profile.models];
  workerFallbacks = [...profile.fallbacks];
  workerNames = [...profile.names];
  workerRoles = [...profile.roles];
  if (profile.claudeAuth) $('claude-auth').value = profile.claudeAuth;
  if (profile.codexEffort != null) $('codex-effort').value = profile.codexEffort;
  if (profile.claudeEffort != null) $('claude-effort').value = profile.claudeEffort;
  storage.set(modelKey('codex'),profile.codex);
  storage.set(modelKey(modelScope('claude')),profile.claude);
  workerSelectionDirty = true;
  showCoordinatorSettings();
  renderModelFields();
  renderWorkerCatalog();
  controls();
  notice('Профіль завантажено.');
};
function saveConfiguration(button, update) {
  return async () => {
    if (!setup?.workspace_ready) throw Error('Робоча папка ще недоступна.');
    button.disabled = true;
    try {
      const changes = update();
      await api('settings',{max_workers:setup.max_workers,retries:setup.retries,
        allowed_models:setup.allowed_models || [],...changes});
      Object.assign(setup,changes);
    } finally {
      button.disabled = false;
    }
  };
}
const applySwarm = saveConfiguration($('save-settings'),()=>({
  max_workers:workerCount,native_mode:$('native-mode').value,
  coordinator:$('default-coordinator').value,openrouter_model:openrouterModel,
  coordinator_options:coordinatorOptions($('default-coordinator').value),
  worker_models:activeSlots(workerModels),worker_fallbacks:activeSlots(workerFallbacks),
  worker_names:activeSlots(workerNames),worker_roles:activeSlots(workerRoles),
}));
$('save-settings').onclick = async () => {
  const message = $('swarm-feedback');
  message.hidden = false;
  message.dataset.tone = 'unknown';
  message.textContent = 'Зберігаю…';
  try {
    await applySwarm();
    workerSelectionDirty = false;
    await loadSetup();
    message.dataset.tone = 'good';
    message.textContent = 'Налаштування збережено.';
  } catch (error) {
    message.dataset.tone = 'bad';
    message.textContent = error.message;
  }
};
const saveAccess = saveConfiguration($('save-access'),()=>({
  retries:$('retries').valueAsNumber,worker_isolation:$('worker-isolation').value,openrouter_consent:$('openrouter-consent').checked,
  access_mode:$('access-mode').value,
  access_directories:$('access-paths').value.split('\n').map(value=>value.trim()).filter(Boolean),
}));
$('save-access').onclick = action(async () => {
  await saveAccess();
  await loadSetup();
  notice('Налаштування збережено.');
});
for (const id of ['prompt','anthropic-approved']) $(id).addEventListener('input', controls);
setInterval(() => {
  if (page !== 'overview' || document.hidden) return;
  tickOverview();
  const run = status?.run;
  if (!run?.started_at) return;
  const seconds = Math.max(0,Math.floor((run.ended_at || Date.now()/1000)-run.started_at));
  $('time').textContent = [Math.floor(seconds/3600),Math.floor(seconds/60)%60,seconds%60].map(n=>String(n).padStart(2,'0')).join(':');
},1000);

historyRepeat(run=>{
  route('overview');
  $('prompt').value=run.prompt;
  $('prompt').dispatchEvent(new Event('input'));
  $('prompt').focus();
});

route('overview');
setInterval(() => {
  if (!document.hidden && !streamOnline) loadNativeSessions().catch(()=>{});
},4000);
document.addEventListener('visibilitychange', () => {
  if (document.hidden) return;
  if (page === 'console' || page === 'tasks') showConsole();
  scheduleRefresh();
});
refresh();
const checkComponents = action(async () => {
  $('component-check').disabled = true;
  try { await loadSetup(true); } finally { $('component-check').disabled = false; }
});
$('component-check').onclick = checkComponents;
checkComponents();
connectEvents(scheduleRefresh,text => {
  streamOnline = text.includes('SSE');
  setConnection(text,streamOnline?'good':'warn');
  setOverviewStream(text.includes('SSE')?'online':'fallback');
});

const projectSelect = $('project-select');
async function loadProjects() {
  let rows;
  try { rows = await api('projects'); } catch { return; }
  if (!Array.isArray(rows) || !rows.length) return;
  const chosen = getProject();
  const known = rows.some(row=>row.root===chosen);
  const def = rows.find(row=>row.default)?.root;
  const options = rows.map(row=>{
    const option = new Option(row.name+(row.tasks_active?' · '+row.tasks_active+' активних':''),row.default?'':row.root);
    option.title = row.root;
    return option;
  });
  if (!def) options.unshift(new Option('Робоча папка',''));
  const signature = options.map(option=>option.value+option.text).join('|');
  if (projectSelect.dataset.signature!==signature) {
    projectSelect.dataset.signature = signature;
    projectSelect.replaceChildren(...options);
  }
  projectSelect.value = known && chosen !== def ? chosen : '';
  const group = $('project-choices');
  renderChoiceBar(projectSelect,group);
  group.hidden = !options.length;
}
// Reload resets per-project state (event cursor, caches) and reconnects SSE with the new project=.
projectSelect.onchange = () => { setProject(projectSelect.value); location.reload(); };
loadProjects();
setInterval(()=>{ if (!document.hidden) loadProjects(); },30000);
