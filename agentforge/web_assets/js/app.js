import {iconAction, setIconText} from './icons.js';
import {loadHistory,historyRepeat} from './history.js';
import {$, action, api, element, getProject, notice, num, setProject} from './api.js';
import {connectEvents, filterEvents, isDashboardEvent, recentStreamRows, showConsole} from './console.js';
import {loadTasks, stateLabel, taskLabel} from './tasks.js';
import {updateMcpHealth, renderOverviewStatus, setOverviewHealth, setOverviewStream, tickOverview} from './overview.js';
import {refreshAgents, selectAgent} from './agents.js';

let page = 'overview';
let setup;
let accessDirty = false;
let status;
let pending = false;
let configurationSaving = false;
let connected = false;
let timer;
let statusLoading = false;

let streamOnline = false;
const activeStates = ['starting','running','stopping'];
const active = () => activeStates.includes(status?.run?.state);
const showsSession = () => ['overview','tasks'].includes(page);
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
    const found = options.filter(o=>[o.text,o.value].some(s=>s.toLocaleLowerCase().includes(query)));
    const shown = allOptions ? found : query ? found.slice(0,8) : options;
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
      button.title = option.title || [option.text, option.value].filter(Boolean).join(' · ');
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
const compactModelPickers = new WeakMap();
function compactModelPicker(select,label) {
  let refresh = compactModelPickers.get(select);
  if (!refresh) {
    const disclosure = element('details',null,'model-select');
    const summary = element('summary');
    const close = () => { disclosure.open = false; summary.focus(); };
    select.after(disclosure);
    disclosure.append(summary,select);
    disclosure.addEventListener('toggle',()=>{
      if (disclosure.open) disclosure.querySelector('input[type=search]:not([hidden])')?.focus();
    });
    disclosure.addEventListener('keydown',event=>{
      if (event.key!=='Escape') return;
      event.preventDefault();
      event.stopPropagation();
      close();
    });
    refresh = () => {
      const option = select.selectedOptions[0];
      summary.textContent = option?.text || label;
      summary.title = option?.value || label;
      if (select.disabled) disclosure.open = false;
      summary.setAttribute('aria-disabled',String(select.disabled));
      updateModelPicker(select,label,{onChoose:()=>{
        if (select.value==='__custom') disclosure.open = false;
        else close();
      }});
    };
    summary.onclick = event => { if (select.disabled) event.preventDefault(); };
    compactModelPickers.set(select,refresh);
  }
  refresh();
}
function renderModelFields() {
  for (const [id,coordinator] of [['codex-model','codex'],['claude-model','claude']]) {
    const scope = modelScope(coordinator);
    const model = modelValue(coordinator);
    const known = catalogs[scope].some(option=>option.id===model);
    const custom = customMode.has(scope) || Boolean(model && !known);
    const controls = [new Option('Стандартна модель CLI',''),
      ...catalogs[scope].map(option=>new Option(option.name+
        (option.availability==='unverified'?' · перевірка під час запуску':''),option.id)),
      new Option('Власний ідентифікатор','__custom')];
    $(id).replaceChildren(...controls);
    $(id).value = custom?'__custom':model;
    const input = $(id+'-custom');
    input.hidden = !custom;
    if (document.activeElement!==input || input.dataset.scope!==scope) input.value = custom?model:'';
    input.dataset.scope = scope;
    compactModelPicker($(id),'Модель координатора');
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
  if (getProject()) return 'Вебсесію можна запустити з основного проєкту.';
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
  $('effort-control').hidden = !effort || ![...effort.options].some(option=>option.value && !option.disabled);
  if (effort) renderChoiceBar(effort,$('effort-choices'));
  renderChoiceBar($('native-mode'),$('mode-choices'));
  renderChoiceBar($('claude-auth'),$('auth-choices'));
}
function syncWorkAreas() {
  if (page === 'overview') {
    $('agents').hidden = !(status?.agents?.length || status?.finished_agents?.length);
    $('main').classList.toggle('running',active());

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
  const primaryProject = !getProject();
  $('save-access').disabled = !primaryProject || active() || pending || configurationSaving;
  $('save-settings').disabled = !primaryProject || active() || pending || configurationSaving;
  const opensChat = coordinator === 'openrouter';
  $('start').hidden = opensChat;
  $('prompt-label').hidden = opensChat;
  $('prompt').hidden = opensChat;
  $('compose-shortcut').hidden = opensChat;
  $('start-hint').hidden = opensChat;
  const launchLabel = opensChat ? 'Чат OpenRouter' : 'Нове завдання';
  if ($('launch-label').textContent !== launchLabel) $('launch-label').textContent = launchLabel;
  $('start').disabled = pending || configurationSaving || active() || !primaryProject || !hasTask || opensChat;
  const hint = !primaryProject && !opensChat ? 'Вебсесії запускаються з основного проєкту.' :
    active() ? 'Уже виконується завдання.' :
    !hasTask ? 'Спочатку опиши бажаний результат.' : startBlocker() || 'Поточні налаштування застосуються під час запуску.';
  if ($('start-hint').textContent !== hint) $('start-hint').textContent = hint;
  $('tp-launch').hidden = coordinator!=='openrouter';
  const chatBlocker = openRouterBlocker();
  $('launch-chat').disabled = pending || Boolean(chatBlocker);
  $('launch-chat').title = chatBlocker;
  const command = openrouterLaunchCommand();
  if ($('launch-command').textContent !== command) $('launch-command').textContent = command;
  $('copy-command').disabled = !validOpenRouterModel();
  if (opensChat) renderOpenRouterStatus();
  renderChoiceBar($('default-coordinator'),$('provider-choices'));
  renderLaunchChoices();
  for (const id of ['codex-model','claude-model','openrouter-model']) compactModelPickers.get($(id))?.();
  updateSummary();
  syncWorkAreas();
  renderTopPanel();
  $('stop').hidden = !(active() || status?.local_scheduler);
  $('stop').disabled = pending || !connected || !(active() || status?.local_scheduler) || status?.run?.state === 'stopping';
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
  const sameProvider = run.coordinator === $('default-coordinator').value;
  $('live-reply').hidden = !sameProvider || !run.reply;
  if (!run.id || !sameProvider) return;
  if (run.reply) $('run-reply').textContent = run.reply;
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
    const sessions = await api('native/sessions');
    const rows = sessions.filter(row=>!row.project || !status?.project || row.project.toLowerCase()===status.project.toLowerCase());
    $('native-sessions').hidden = page!=='overview' || !rows.length;
    const signature = JSON.stringify(rows);
    if ($('native-session-list').dataset.rows === signature) return;
    $('native-session-list').dataset.rows = signature;
    $('native-session-list').replaceChildren(...(rows.length ? rows.map(row=>element('p',
      [coordinatorName(row.coordinator),row.model,row.project || setup?.project,'Нативна сесія',row.active == null ? 'Телеметрія недоступна' : num(row.active)+' активних',row.tasks?.completed != null ? num(row.tasks.completed)+' завершено' : ''].filter(Boolean).join(' · ')))
      : [element('small','Активних нативних сесій немає.')]));
  } finally {nativeLoading=false;}
}
const primaryNav = [...$('nav').querySelectorAll('[data-page]')];
function route(next) {
  page = next === 'execution' ? 'tasks' : next;
  $('main').dataset.view = page;
  $('overview-heading').hidden = page !== 'overview';
  $('execution-header').hidden = page !== 'tasks';
  $('console').hidden = page !== 'tasks';
  for (const button of primaryNav) {
    if (button.dataset.page === (page === 'tasks' ? 'execution' : page)) button.setAttribute('aria-current','page');
    else button.removeAttribute('aria-current');
  }
  const areas = {overview:['launch-board','work-status','native-sessions','agents'],tasks:['desk'],settings:['settings']};
  for (const ids of Object.values(areas)) for (const id of ids) $(id).hidden = !areas[page].includes(id);
  syncWorkAreas();
  if (page==='tasks') { showConsole(); action(loadTasks)(); }
  if (page==='overview' && connected) {
    renderOverviewStatus(status,overviewActions);
    action(loadNativeSessions)();
  }
}
for (const button of primaryNav) button.onclick = () => route(button.dataset.page);
for (const button of document.querySelectorAll('[data-dismiss]')) button.onclick = () => button.closest('dialog').close();
function showWorkerConfig(expanded, restoreFocus = false) {
  $('swarm-config').hidden = !expanded;
  $('worker-jump').setAttribute('aria-expanded',String(expanded));
  if (expanded) action(()=>loadWorkerCatalog())();
  else if (restoreFocus) $('worker-jump').focus();
}
$('worker-jump').onclick = () => showWorkerConfig($('swarm-config').hidden);
$('close-worker-config').onclick = () => showWorkerConfig(false,true);
$('swarm-config').onkeydown = event => {
  if (event.key !== 'Escape' || event.defaultPrevented) return;
  event.preventDefault();
  showWorkerConfig(false,true);
};
let historyLoaded = false;
$('execution-history').onclick = () => {
  $('history').showModal();
  if (!historyLoaded) action(async()=>{ await loadHistory(); historyLoaded = true; })();
};
$('browse-agents').onclick = () => { $('agent-inspector').showModal(); action(()=>refreshAgents(status))(); };
const toggleNav = compact => {
  document.body.classList.toggle('compact',compact);
  $('nav-toggle').setAttribute('aria-expanded',String(!compact));
  $('nav-toggle').setAttribute('aria-label',compact?'Розгорнути навігацію':'Згорнути навігацію');
  storage.set('agentforge.nav',compact?'1':'0');
};
toggleNav(storage.get('agentforge.nav')!=='0');
$('nav-toggle').onclick = () => toggleNav(!document.body.classList.contains('compact'));

const separator = $('split');
let width = Number(storage.get('agentforge.split')) || 44;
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

const openAgent = id => action(async () => {
  if (!$('agent-inspector').open) $('agent-inspector').showModal();
  await selectAgent(id);
})();
document.addEventListener('inspect-task',event=>openAgent(event.detail));
$('inspector-log').onclick = () => {
  $('agent-inspector').close();
  route('tasks');
  filterEvents($('agent-inspector').dataset.task || '');
  $('events').focus();
};
document.querySelector('.agent-catalog').addEventListener('toggle',event=>{
  if (event.target.open) action(()=>refreshAgents(status))();
});
const overviewActions = {openAgent};
let lastNativeRefresh = 0;

let refreshAgain = false;
let lastSnapshot;
let tasksInvalid = false;
async function refresh() {
  if (statusLoading) { refreshAgain = true; return; }
  statusLoading = true;
  try {
    status = await api('status?limit=5');
    const {log, ...run} = status.run;
    const signature = JSON.stringify({...status,run});
    const changed = lastSnapshot !== signature || !connected;
    lastSnapshot = signature;
    const limits = status.run.subscription_limits;
    const limitText = limits?.length ? limits.map(row=>[
      row.scope?.model?.display_name || row.kind, num(row.percent)+'%',
      row.resets_at ? new Date(row.resets_at).toLocaleString('uk-UA') : '',
    ].filter(Boolean).join(' · ')).join(' | ') : 'Ліміти підписки: недоступно';
    if ($('claude-limits').textContent!==limitText) $('claude-limits').textContent=limitText;
    connected = true;
    if (!setup?.project) await loadSetup();
    if (changed) {
      if (showsSession()) renderOverviewStatus(status,overviewActions);
      renderRunStatus();
      controls();
    }
    if (showsSession()) updateMcpHealth(recentStreamRows());
    if (page === 'overview') {
      if (Date.now()-lastNativeRefresh >= 4000) {
        lastNativeRefresh = Date.now();
        loadNativeSessions().catch(error=>notice(error.message));
      }
    }
    const updateTasks = changed || tasksInvalid;
    tasksInvalid = false;
    if (updateTasks && $('agent-inspector').open) action(()=>refreshAgents(status))();
    if (updateTasks && page === 'tasks') action(loadTasks)();
  } catch (error) {
    connected = false;
    setConnection('Поза мережею','bad');
    controls();
  } finally {
    statusLoading = false;
    if (refreshAgain) { refreshAgain = false; scheduleRefresh(); }
  }
}
// Collapse bursts of state changes into a single snapshot.
function scheduleRefresh() {
  if (timer || document.hidden) return;
  timer = setTimeout(() => { timer = undefined; if (!document.hidden) refresh(); },600);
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
  if ($('default-coordinator').value==='claude' && $('claude-auth').value==='api' && setup.anthropic_api_configured && !catalogs.api.length) action(()=>loadModelCatalog())();
  $('claude-diagnostics').textContent = [setup.claude_version,
    setup.claude_authenticated?'Вхід підтверджено · '+setup.claude_auth_method:setup.claude_error || (setup.claude_installed?'Перевір вхід Claude':'CLI відсутній'),mcp].filter(Boolean).join(' · ');
  if (!accessDirty) {
    $('max-attempts').value = setup.recovery_max_attempts ?? setup.recovery?.max_attempts ?? 4;
    $('retries').value = setup.retries ?? '';
    $('worker-isolation').value = setup.worker_isolation || 'best_effort';
    $('openrouter-consent').checked = setup.openrouter_consent === true;
    $('access-mode').value = setup.access_mode || 'workspace';
    $('access-paths').value = (setup.access_directories || []).join('\n');
    $('access-mode').onchange();
  }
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
    workerHarnesses = [...(setup.worker_harnesses || [])];
  }
  showCoordinatorSettings();
  if ($('default-coordinator').value==='openrouter') action(()=>loadWorkerCatalog())();
  renderWorkerCatalog();
  renderProfiles();
  $('open-workspace').disabled = !setup.workspace_ready;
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
  feedback();
  notice();
  $('live-reply').hidden = true;
  workerSelectionDirty = true;
  showCoordinatorSettings();
  $('anthropic-approved').checked = false;
  controls();
  if ($('default-coordinator').value==='claude') action(()=>loadModelCatalog())();
  if ($('default-coordinator').value==='openrouter') action(()=>loadWorkerCatalog())();
};
$('native-mode').onchange = () => { workerSelectionDirty = true; updateSummary(); };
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
  if (!document.hidden && page==='overview' && $('default-coordinator').value==='claude' && $('claude-auth').value==='account' && !setup?.claude_authenticated) loadModelCatalog(true).catch(()=>{});
},20000);
$('compose').onsubmit = async event => {
  event.preventDefault();
  if (pending || configurationSaving || active()) return;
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
  if (!$('start').hidden && event.key==='Enter' && event.ctrlKey && !event.repeat) {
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
$('launch-chat').onclick = sessionOperation(async () => {
  const blocker = openRouterBlocker();
  if (blocker) throw new Error(blocker);
  await api('openrouter/launch',{model:openrouterModel});
  notice('Чат OpenRouter відкрито в окремому вікні консолі.');
});
$('copy-command').onclick = action(async () => {
  await navigator.clipboard.writeText(openrouterLaunchCommand());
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
let workerCatalogAt = 0;
let workerSelectionDirty = false;
let workerCount = 3;
let openrouterModel = "";
let workerModels = [];
let workerFallbacks = [];
let workerNames = [];
let workerRoles = [];
let workerHarnesses = [];
let openWorkerEditor = -1;
const activeSlots = values => Array.from({length:workerCount}, (_,index)=>values[index] || '');

function updateSummary() {
  const models = [...new Set(activeSlots(workerModels).map(id=>id ? id.split('/').at(-1) : 'Авто'))];
  const profile = $('swarm-profile').value ? $('swarm-profile').selectedOptions[0]?.text : '';
  const mode = $('native-mode').selectedOptions[0]?.text;
  const summary = [workerCount+' ворк.',models.join(', '),mode,profile,workerSelectionDirty?'Є зміни':''].filter(Boolean).join(' · ');
  if ($('config-summary').textContent !== summary) $('config-summary').textContent = summary;
}
function validOpenRouterModel() {
  return Boolean(openrouterModel && openrouterModel.length<=160 && /^openrouter\/[A-Za-z0-9][A-Za-z0-9._/-]*:free$/.test(openrouterModel));
}
function openRouterBlocker() {
  if (!connected || !setup) return 'Сервер AgentForge ще недоступний.';
  if (!setup.key_saved) return 'Збережи ключ OpenRouter у налаштуваннях.';
  if (!setup.opencode_installed) return 'OpenCode CLI не знайдено в PATH.';
  if (!validOpenRouterModel()) return 'Обери безкоштовну модель координатора з підтримкою інструментів.';
  if (workerCatalog && !workerCatalog.some(row=>row.id===openrouterModel && row.tools===true)) {
    return 'Обрана модель недоступна в каталозі. Вибери іншу.';
  }
  if (!setup.chat_launch) return 'Автозапуск доступний на Windows. Скопіюй команду.';
  return '';
}
function renderOpenRouterStatus() {
  const node = $('openrouter-coordinator-status');
  const text = workerCatalogRequest && !openrouterModel ? 'Завантажую моделі OpenRouter…' :
    $('catalog-status').dataset.error ? $('catalog-status').textContent : openRouterBlocker();
  if (node.textContent!==text) node.textContent = text;
}
function openrouterLaunchCommand() {
  return validOpenRouterModel() ? openrouterCommand+' '+openrouterModel : openrouterCommand;
}
function renderWorkerCatalog() {
  const rows = workerCatalog || [];
  const coordinator = $('openrouter-model');
  coordinator.replaceChildren(new Option('Оберіть модель',''),
    ...rows.filter(row=>row.tools===true).map(row=>new Option(row.name,row.id)));
  if (openrouterModel && ![...coordinator.options].some(option=>option.value===openrouterModel)) {
    coordinator.append(new Option(openrouterModel+' · маршрут не підтверджено',openrouterModel));
  }
  coordinator.value = openrouterModel;
  coordinator.onchange = () => {
    openrouterModel = coordinator.value;
    workerSelectionDirty = true;
    notice();
    controls();
  };
  compactModelPicker(coordinator,'Модель OpenRouter');
  const syncCount = () => {
    const manual = activeSlots(workerModels).filter(Boolean).length;
    $('worker-count').textContent = workerCount+' із 5 · '+(workerCount-manual)+' авто'+(manual?' · '+manual+' вручну':'');
  };
  updateSummary();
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
    for (const row of rows) {
      const capabilities = row.tools == null ? '' : row.tools ? ' · tools' : ' · без tools';
      const option = new Option(row.name+' · free'+capabilities,row.id);
      option.title = row.id;
      select.append(option);
    }
    if (model && !rows.some(row=>row.id===model)) select.append(new Option(model,model));
    select.value = model;
    const details = element('small',null,'worker-model-hint');
    details.setAttribute('aria-live','polite');
    const reserve = element('small',null,'worker-reserve');
    const updateDetails = () => {
      const row = rows.find(entry=>entry.id===select.value);
      details.textContent = row ? row.id + (row.tools == null ? '' : row.tools ? ' · tools' : ' · без tools') :
        select.value ? 'Моделі немає в поточному каталозі' : '';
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
      updateSummary();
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
      updateSummary();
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
    const harnessLabel = element('label','Harness');
    const harness = element('select');
    for (const name of setup?.available_harnesses || ['opencode']) harness.append(new Option(name,name));
    harness.value = workerHarnesses[index] || 'opencode';
    harness.onchange = () => { workerHarnesses[index]=harness.value; workerSelectionDirty=true; updateSummary(); };
    harnessLabel.append(harness);
    advanced.append(harnessLabel);
    const remove = element('button',null,'remove-worker');
    remove.type = 'button';
    iconAction(remove,'trash','Видалити воркера '+(index+1));
    remove.disabled = workerCount <= 1;
    remove.onclick = () => {
      for (const list of [workerModels, workerFallbacks, workerNames, workerRoles, workerHarnesses]) list.splice(index,1);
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
    autoModel.title = 'Автовибір підбирає модель під завдання.';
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
        const previous = $('worker-model-slots').querySelector('.worker-icon-actions [aria-expanded="true"]');
        previous?.click();
      }
      openWorkerEditor = open ? index : -1;
      setOpen(open);
      if (open) nameInput.focus();
    };
    advanced.onkeydown = event => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      event.stopPropagation();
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
  if (workerCatalog && !force && Date.now()-workerCatalogAt<600000) return;
  if (workerCatalogRequest) return workerCatalogRequest;
  delete $('catalog-status').dataset.error;
  $('catalog-status').textContent='Завантаження каталогу…';
  workerCatalogRequest=(async()=>{
    try {
      workerCatalog=await api('model-catalog');
      workerCatalogAt=Date.now();
    } catch(error) { $('catalog-status').dataset.error='true'; $('catalog-status').textContent=error.message; }
    finally { workerCatalogRequest=null;renderWorkerCatalog();controls(); }
  })();
  if ($('default-coordinator').value==='openrouter') renderOpenRouterStatus();
  return workerCatalogRequest;
}
$('add-worker').onclick = () => {
  if (workerCount>=5) return;
  for (const list of [workerModels,workerFallbacks,workerNames,workerRoles,workerHarnesses]) list[workerCount] = '';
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

}
$('save-profile').onclick = action(() => {
  const name = $('profile-name').value.trim();
  if (!name) throw new Error('Вкажи назву профілю.');
  const profiles = readProfiles().filter(profile=>profile.name!==name);
  profiles.push({
    name, coordinator:$('default-coordinator').value, openrouterModel,
    mode:$('native-mode').value, workers:workerCount,
    models:activeSlots(workerModels), fallbacks:activeSlots(workerFallbacks),
    names:activeSlots(workerNames), roles:activeSlots(workerRoles),harnesses:activeSlots(workerHarnesses),
    codex:modelValue('codex'), claude:modelValue('claude'),
    codexEffort:$('codex-effort').value, claudeEffort:$('claude-effort').value, claudeAuth:$('claude-auth').value,
  });
  storage.set(profileKey(),JSON.stringify(profiles));
  $('profile-name').value = '';
  renderProfiles();
  $('swarm-profile').value = String(profiles.length-1);
  $('profile-editor').open = false;
  updateSummary();
  notice('Профіль збережено.');
});
$('swarm-profile').onchange = () => {
  if ($('swarm-profile').value==='') return;
  const profile = readProfiles()[Number($('swarm-profile').value)];
  if (!profile) return;
  if ($('default-coordinator').value !== profile.coordinator) {
    feedback();
    $('live-reply').hidden = true;
  }
  $('default-coordinator').value = profile.coordinator;
  $('native-mode').value = profile.mode;
  workerCount = Math.max(1,Math.min(5,Number(profile.workers) || 3));
  openrouterModel = profile.openrouterModel;
  workerModels = [...profile.models];
  workerFallbacks = [...profile.fallbacks];
  workerNames = [...profile.names];
  workerRoles = [...profile.roles];
  workerHarnesses = [...(profile.harnesses || [])];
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
  if ($('default-coordinator').value==='openrouter') action(()=>loadWorkerCatalog())();
  notice('Профіль завантажено.');
};
function saveConfiguration(update) {
  return async () => {
    if (getProject()) throw Error('Налаштування виконання належать основному проєкту.');
    if (configurationSaving) throw Error('Зачекай, поки завершиться збереження.');
    if (!setup?.workspace_ready) throw Error('Робоча папка ще недоступна.');
    configurationSaving = true;
    controls();
    try {
      const changes = update();
      await api('settings',{max_workers:setup.max_workers,retries:setup.retries,
        allowed_models:setup.allowed_models || [],...changes});
      Object.assign(setup,changes);
    } finally {
      configurationSaving = false;
      controls();
    }
  };
}
const applySwarm = saveConfiguration(()=>({
  max_workers:workerCount,native_mode:$('native-mode').value,
  coordinator:$('default-coordinator').value,openrouter_model:openrouterModel,
  coordinator_options:coordinatorOptions($('default-coordinator').value),
  worker_models:activeSlots(workerModels),worker_fallbacks:activeSlots(workerFallbacks),
  worker_names:activeSlots(workerNames),worker_roles:activeSlots(workerRoles),worker_harnesses:activeSlots(workerHarnesses).map(h=>h || 'opencode'),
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
const saveAccess = saveConfiguration(()=>({
  recovery:{...setup.recovery,max_attempts:$('max-attempts').valueAsNumber},retries:$('retries').valueAsNumber,worker_isolation:$('worker-isolation').value,openrouter_consent:$('openrouter-consent').checked,
  access_mode:$('access-mode').value,
  access_directories:$('access-paths').value.split('\n').map(value=>value.trim()).filter(Boolean),
}));
const accessFeedback = $('access-feedback');
$('settings').addEventListener('input',event=>{
  if (event.target.id==='key') return;
  accessDirty = true;
  accessFeedback.textContent='Є незбережені зміни';
});
$('save-access').onclick = async () => {
  for (const id of ['max-attempts','retries']) if (!$(id).reportValidity()) return;
  accessFeedback.textContent='Збереження…';
  try {
    await saveAccess();
    accessDirty = false;
    accessFeedback.textContent='Збережено';
  } catch (error) { accessFeedback.textContent=error.message; }
};
for (const id of ['prompt','anthropic-approved']) $(id).addEventListener('input', controls);
setInterval(() => {
  if (document.hidden) return;
  tickOverview();
  const run = status?.run;
  if (!run?.started_at) { if ($('time').textContent !== '—') $('time').textContent='—'; return; }
  const seconds = Math.max(0,Math.floor((run.ended_at || Date.now()/1000)-run.started_at));
  const elapsed = [Math.floor(seconds/3600),Math.floor(seconds/60)%60,seconds%60].map(n=>String(n).padStart(2,'0')).join(':');
  if ($('time').textContent !== elapsed) $('time').textContent=elapsed;
},1000);

historyRepeat(run=>{
  $('history').close();
  route('overview');
  $('prompt').value=run.prompt;
  $('prompt').dispatchEvent(new Event('input'));
  $('prompt').focus();
});

route('overview');
setInterval(() => {
  if (document.hidden) return;
  if (!streamOnline || active() || status?.local_scheduler) scheduleRefresh();
  else if (page==='overview') loadNativeSessions().catch(()=>{});
},4000);
document.addEventListener('visibilitychange', () => {
  if (document.hidden) return;
  if (page === 'tasks') showConsole();
  scheduleRefresh();
});
const checkComponents = action(async () => {
  $('component-check').disabled = true;
  try { await loadSetup(true); } finally { $('component-check').disabled = false; }
});
$('component-check').onclick = checkComponents;
refresh().then(checkComponents);
connectEvents(batch => {
  if (!batch || batch.some(row=>row.type?.startsWith('task.') || row.message==='Task queued')) tasksInvalid = true;
  if (!batch || batch.some(row=>isDashboardEvent(row) || row.source==='mcp' || row.source==='scheduler' || row.source==='native')) scheduleRefresh();
},text => {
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
  projectSelect.hidden = false;
  projectSelect.title = projectSelect.selectedOptions[0]?.title || '';
  $('workspace').hidden = true;
}
// Reload resets per-project state (event cursor, caches) and reconnects SSE with the new project=.
projectSelect.onchange = () => { setProject(projectSelect.value); location.reload(); };
loadProjects();
setInterval(()=>{ if (!document.hidden) loadProjects(); },30000);
