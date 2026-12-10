import {$, date, details, element, num} from './api.js';
import {attemptText, lifecycle, paintState, stateLabel, tickCountdowns} from './tasks.js';
import {icon} from './icons.js';
import {isDashboardEvent} from './console.js';
import {runWorkers, topologyWorkers} from './topology.js';

let snapshot;
let health;
let stream = 'connecting';
let streamAt;
let activeComponent;
let recentMcp;
let healthSignature;

const display = (id,value) => { if ($(id).textContent !== value) $(id).textContent = value; };
const active = state => ['starting','running','testing'].includes(state);
const fallback = (id,text) => $(id).replaceChildren(element('small',text));
const modelName = value => value?.split('/').at(-1)?.replace(/:free$/,'');
const coordinatorName = value => ({claude:'Claude Code',openrouter:'OpenRouter',codex:'Codex'})[value] || 'Codex';
const selectedCoordinator = () => snapshot?.run?.id && active(snapshot.run.state) ? snapshot.run.coordinator : $('default-coordinator').value;
const tokenText = source => source?.input_tokens == null && source?.output_tokens == null ? '—' : num(source?.input_tokens)+' / '+num(source?.output_tokens);
function duration(from,to) {
  if (from == null) return '—';
  const seconds = Math.max(0,Math.floor((to ?? Date.now()/1000)-from));
  const hh = Math.floor(seconds/3600);
  const clock = [Math.floor(seconds/60)%60,seconds%60].map(value => String(value).padStart(2,'0')).join(':');
  return hh ? hh+':'+clock : clock;
}
function condition(verified,missing) {
  return verified === true ? 'good' : verified === false || missing === true ? 'bad' : 'unknown';
}
function components() {
  const h = health || {};
  const queue = snapshot?.queue;
  const workers = snapshot?.active || 0;
  const mcpFailed = recentMcp;
  const mcpError = mcpFailed?.level === 'error' && mcpFailed.run_id === snapshot?.run?.id ? mcpFailed.message : null;
  const configured = h.allowed_models || [];
  const eligible = h.models?.filter(model => !configured.length || configured.includes(model));
  const openrouter = h.openrouter_reachable === false || h.openrouter_key_valid === false ? 'bad'
    : h.key_saved === false || (eligible && !eligible.length) ? 'warn'
    : h.openrouter_key_valid && eligible?.length ? 'good' : 'unknown';
  const checked = h.checked_at;
  const current = observedAt;
  const paid = $('claude-auth').value==='api';
  return [
    ['claude','◈','Claude Code',h.claude_installed===false?'unknown':paid?(h.anthropic_api_configured?'warn':'bad'):condition(h.claude_authenticated),
      h.claude_installed===false?'CLI відсутній':paid?(h.anthropic_api_configured?'Потрібна згода на API':'ANTHROPIC_API_KEY відсутній'):
      h.claude_authenticated?'Авторизовано':h.claude_error || 'Авторизацію не перевірено',
      paid?'Перевір Anthropic API в налаштуваннях.':'Виконай claude auth login і повтори перевірку.',checked],
    ['codex','◈','Codex',condition(h.codex_authenticated,h.codex_installed===false),
      h.codex_authenticated?'Авторизовано в ChatGPT':h.codex_error || (h.codex_installed===false?'CLI відсутній':h.codex_authenticated===false?'Потрібен вхід у ChatGPT':'Авторизацію не перевірено'),'Виконай codex login і повтори перевірку.',checked],
    ['openrouter','◇','OpenRouter',openrouter,
      h.openrouter_error || h.models_error || (h.key_saved===false?'Ключ не збережено':eligible?.length?eligible.length+' безкоштовних моделей':eligible?'Немає дозволених моделей':'Доступність не перевірено'),
      'Перевір ключ, мережу й перелік дозволених моделей у налаштуваннях.',checked],
    ['mcp','⌘','MCP',mcpError?'bad':condition(h.mcp_connected),
      mcpError || h.mcp_error || (h.mcp_connected?(h.mcp_tools?.length || 0)+' інструментів доступно':'Інструменти не перевірено'),
      'Перевір журнал MCP у консолі та запусти діагностику знову.',mcpError?mcpFailed.at:checked],
    ['opencode','›_','OpenCode',condition(h.opencode_verified,h.opencode_installed===false),
      h.opencode_version || 'Версію CLI не перевірено','Перевір, чи команда opencode --version працює в терміналі.',checked],
    ['git','⑂','Git',condition(h.git_verified,h.git_installed===false),h.git_version || 'Версію Git не перевірено',
      'Перевір Git у PATH та перезапусти AgentForge.',checked],
    ['sqlite','▤','SQLite',condition(h.sqlite_verified,h.sqlite_ready===false),h.sqlite_verified?'Читання бази працює':'Базу не перевірено',
      'Перевір доступ до workspace/.agentforge і вільне місце на диску.',checked],
    ['workspace','▱','Workspace',condition(h.workspace_writable,h.workspace_ready===false),
      h.workspace_error || (h.workspace_writable?'Читання і запис працюють':'Запис не перевірено'),
      'Перевір права запису до робочої папки.',checked],
    ['scheduler','◷','Планувальник',queue==='paused' && active(snapshot?.run?.state)?'warn':queue==='running' && workers?'good':'unknown',
      queue==='paused'?'Чергу призупинено':workers?workers+' активних задач':'Немає активних задач',
      'Перевір стан черги та останні події в консолі.',current],
    ['sse','↔','SSE',stream==='online'?'good':stream==='connecting'?'unknown':'warn',
      stream==='online'?'Потік подій підключено':stream==='connecting'?'Підключення…':'Перепідключення · резервні запити',
      'Перевір, чи відкрито локальний сервер AgentForge.',streamAt],
  ];
}
let observedAt;
function showComponent() {
  const row = components().find(item => item[0] === activeComponent);
  if (!row) return;
  const [,,name,,description,help,at] = row;
  display('component-name',name);
  const info = [['Стан',description],['Перевірено',date(at)],['Дія',help]];
  if (activeComponent==='claude') {
    const run = snapshot?.run?.coordinator==='claude'?snapshot.run:null;
    info.push(['Версія',health?.claude_version],['Сесія',run?stateLabel(run.state):null],
      ['Активна модель',run?.model],['Спосіб входу',run?.auth_method || health?.claude_auth_method],
      ['MCP сесії',run?.mcp_state]);
  }
  $('component-detail').replaceChildren(details(info));
}
function renderHealth() {
  const rows = components();
  const signature = JSON.stringify(rows.map(row=>row.slice(0,6)));
  if (signature !== healthSignature) {
    healthSignature = signature;
    const glyphs = {codex:'terminal',claude:'terminal',openrouter:'cloud',mcp:'agents',opencode:'terminal',git:'branch',sqlite:'database',workspace:'folder',scheduler:'clock',sse:'stream'};
    const buttons = rows.map(([key,,name,tone,description]) => {
      const button = element('button',null,'system-component');
      button.type = 'button';
      button.dataset.tone = tone;
      button.onclick = () => {
        activeComponent = key;
        showComponent();
        $('component-dialog').showModal();
      };
      const short = key==='scheduler' ? description : {good:'Справний',bad:'Помилка',warn:'Обмежено',unknown:'Не перевірено'}[tone];
      button.append(icon(glyphs[key]),element('strong',name),element('span',short));
      button.title = description;
      return button;
    });
    const queueIndex = rows.findIndex(row=>row[0]==='scheduler');
    $('queue-component').replaceChildren(...buttons.splice(queueIndex,1));
    $('system-components').replaceChildren(...buttons);
  }
  const services = rows.filter(row=>row[0]!=='scheduler' &&
    (!['codex','claude'].includes(row[0]) || row[0]===selectedCoordinator()));
  const overall = services.some(row=>row[3]==='bad') ? ['Потрібна увага','bad']
    : services.every(row=>row[3]==='good') ? ['Система справна','good'] : ['Обмежена працездатність','warn'];
  display('system-state',overall[0]);
  $('system-state').dataset.tone = overall[1];
  display('system-readiness',snapshot?.queue==='paused' ? 'Черга на паузі' : overall[1]==='good' ? 'Готова до запуску' : 'Готовність не підтверджено');
  if ($('component-dialog').open) showComponent();
}
export function setOverviewHealth(value) {
  health = value;
  healthSignature = null;
  renderHealth();
}
export function setOverviewStream(value) {
  stream = value;
  streamAt = Date.now()/1000;
  healthSignature = null;
  renderHealth();
}
function createTopology() {
  const root = element('div',null,'topology');
  const lead = element('button',null,'topology-node coordinator');
  lead.type = 'button';
  lead.dataset.nodeKey = 'coordinator';
  const leadKind = element('span','Координатор','topology-node-eyebrow');
  const leadName = element('strong');
  const leadModel = element('small');
  const leadState = element('span');
  lead.append(leadKind,leadName,leadState,leadModel);
  const mcp = element('div',null,'topology-node mcp-node');
  const mcpState = element('small');
  mcp.append(element('strong','AgentForge MCP'),mcpState);
  const trunk = element('div',null,'topology-trunk');
  const junction = element('div',null,'topology-junction');
  [trunk,junction].forEach(node=>node.setAttribute('aria-hidden','true'));
  const workers = element('div',null,'topology-workers');
  workers.setAttribute('role','list');
  workers.setAttribute('aria-label','Воркери');
  const validation = element('div',null,'topology-node validation');
  const tests = element('small');
  const reviewing = element('small');
  validation.append(element('strong','Перевірка результатів'),tests,reviewing);
  root.append(lead,mcp,trunk,junction,workers,validation);
  $('swarm').replaceChildren(root);
  return {root,lead,leadName,leadModel,leadState,mcp,mcpState,trunk,junction,workers,validation,tests,reviewing,nodes:new Map()};
}
const put = (node,value) => { if (node.textContent !== value) node.textContent = value; };
function workerBranch(worker,key) {
  const branch = element('div',null,'topology-branch');
  branch.setAttribute('role','listitem');
  const node = element(worker ? 'button' : 'div',null,'topology-node');
  if (worker) {
    node.type = 'button';
    node.dataset.nodeKey = key;
  } else {
    node.dataset.slot = 'idle';
  }
  const title = element('strong');
  const state = element('span',null,'topology-worker-state');
  const task = element('small');
  const detail = element('small');
  const time = element('small');
  const tokens = element('small');
  const metrics = element('span',null,'node-metrics');
  metrics.append(time,tokens);
  node.append(title,state,task,detail,metrics);
  branch.append(node);
  return {branch,node,title,state,task,detail,time,tokens,metrics};
}
let topology;
function diagram(workers,run,openAgent,openSession) {
  const graph = topology ||= createTopology();
  const maximum = Math.max(workers.length,snapshot?.max_workers || health?.max_workers || 0);
  const stages = snapshot?.stages;
  const coordinator = run.id ? run.coordinator : $('default-coordinator').value;
  const tone = run.state === 'running' ? 'good' : run.state === 'failed' ? 'bad'
    : ['starting','stopping'].includes(run.state) ? 'warn' : 'unknown';
  graph.lead.dataset.tone = tone;
  graph.lead.onclick = openSession;
  graph.lead.disabled = !run.id;
  put(graph.leadName,coordinatorName(coordinator));
  put(graph.leadState,run.id ? stateLabel(run.state) : 'Немає вебсесії');
  put(graph.leadModel,run.model || '');
  graph.leadModel.hidden = !run.model;
  graph.mcp.dataset.tone = run.mcp_state === 'connected'?'good':run.mcp_state === 'error'?'bad':'unknown';
  put(graph.mcpState,{connected:'Підключено',error:'Помилка підключення',pending:'Підключення'}[run.mcp_state] || 'Немає даних');
  graph.trunk.dataset.flow = workers.some(worker=>active(worker.status)) ? 'active' : 'idle';
  [graph.trunk,graph.junction,graph.workers].forEach(node=>{node.hidden = maximum === 0;});
  const keys = new Set();
  for (let index = 0; index < maximum; index++) {
    const worker = workers[index];
    const key = worker ? 'worker:'+worker.id : 'slot:'+index;
    keys.add(key);
    if (!graph.nodes.has(key)) graph.nodes.set(key,workerBranch(worker,key));
    const row = graph.nodes.get(key);
    const {node,state,branch} = row;
    put(row.title,modelName(worker?.model) || (worker ? 'Воркер '+worker.id : 'Слот '+(index+1)));
    row.metrics.hidden = !worker;
    if (worker) {
      node.dataset.tone = lifecycle(worker).tone;
      node.onclick = () => openAgent(worker.id);
      branch.dataset.flow = worker.status === 'testing' ? 'returning' : active(worker.status) ? 'active' : 'idle';
      paintState(state,worker);
      put(row.task,worker.title || '');
      // Keep elapsed time out of the descriptive fragment: it's updated in tickOverview.
      const detail = [attemptText(worker),worker.error_category,worker.fallback_reason].filter(Boolean).join(' · ');
      put(row.detail,detail);
      node.title = worker.error || worker.last_action || worker.title || row.title.textContent;
      put(row.time,worker.ended_at != null || active(worker.status) ? duration(worker.started_at,worker.ended_at) : '—');
      if (worker.started_at != null && worker.ended_at == null && active(worker.status)) row.time.dataset.since = worker.started_at;
      else delete row.time.dataset.since;
      put(row.tokens,tokenText(worker)==='—' ? 'Токени: —' : tokenText(worker)+' токенів');
    } else put(state,'Вільний');
    row.task.hidden = !row.task.textContent;
    row.detail.hidden = !row.detail.textContent;
    const current = graph.workers.children[index] || null;
    if (current !== branch) graph.workers.insertBefore(branch,current);
  }
  for (const [key,node] of graph.nodes) {
    if (keys.has(key)) continue;
    node.branch.remove();
    graph.nodes.delete(key);
  }
  const testing = workers.some(worker=>worker.status === 'testing');
  graph.validation.hidden = !(stages?.tasks || testing);
  graph.validation.dataset.tone = stages?.tests_failed ? 'bad' : testing ? 'warn' : stages?.tests_passed ? 'good' : 'unknown';
  put(graph.tests,'Тести: '+(stages?.tests_passed || 0)+' пройшло · '+(stages?.tests_failed || 0)+' збоїв');
  put(graph.reviewing,'Рев’ю: '+(stages?.accepted || 0)+' / '+(stages?.reviewed || 0)+' прийнято · '+(stages?.integrated || 0)+' інтегровано');
}
let sessionSignature;
function session(run,workers) {
  const stages = snapshot?.stages;
  if (!run.id) {
    if (sessionSignature !== 'idle') {
      fallback('session-summary','Запусти задачу, щоб побачити етапи вебсесії.');
      $('session-timeline').replaceChildren();
      sessionSignature = 'idle';
    }
    return;
  }
  const running = workers.filter(worker=>active(worker.status)).length;
  const retrying = stages?.retry_wait ?? workers.filter(worker=>worker.status === 'retry_wait').length;
  const exhausted = Math.max(stages?.recovery_exhausted || 0,workers.filter(worker=>worker.status === 'recovery_exhausted').length);
  const signature = JSON.stringify([run.id,run.prompt,run.started_at,run.state,running,retrying,exhausted,stages]);
  if (signature === sessionSignature) return;
  sessionSignature = signature;
  const evidence = [
    ['Запуск',run.started_at != null],
    ['Делегування',stages?.tasks>0],
    ['Виконання',running>0 || stages?.completed>0],
    ['Тести',stages?.tests_passed>0 || stages?.tests_failed>0 || workers.some(worker=>worker.status==='testing')],
    ['Рев’ю',stages?.reviewed>0],['Інтеграція',stages?.integrated>0],
  ];
  const last = evidence.reduce((step,[label,seen])=>seen?label:step,stateLabel(run.state));
  const prompt = element('p',run.prompt || 'Промпт недоступний','session-prompt');
  prompt.title = run.prompt || '';
  const recovery = element('div',null,'session-retry-summary');
  const waiting = element('span','Очікують повтору: '+retrying);
  waiting.dataset.tone = retrying ? 'warn' : 'unknown';
  const depleted = element('span','Вичерпано спроби: '+exhausted);
  depleted.dataset.tone = exhausted ? 'exhausted' : 'unknown';
  recovery.append(waiting,depleted);
  $('session-summary').replaceChildren(prompt,details([
    ['Початок',date(run.started_at)],['Стан',stateLabel(run.state)],['Підтверджений етап',last],
    ['Воркери в роботі',num(running)],
    ['Завершені задачі',num(stages?.completed)+' / '+num(stages?.tasks)],
    ['Тести',stages?stages.tests_passed+' пройшло · '+stages.tests_failed+' збоїв':'—'],
  ]),recovery);
  $('session-timeline').replaceChildren(...evidence.map(([label,seen]) => {
    const item = element('li',label);
    item.dataset.observed = String(Boolean(seen));
    return item;
  }));
}
export function renderOverviewStatus(value,{openAgent,openSession}) {
  snapshot = value;
  observedAt = Date.now()/1000;
  const run = value.run;
  display('run-state',stateLabel(run.state));
  diagram(topologyWorkers(value),run,openAgent,openSession);
  session(run,runWorkers(value));
  renderHealth();
  tickOverview();
}
export function tickOverview() {
  tickCountdowns();
  for (const node of document.querySelectorAll('#swarm [data-since]')) {
    node.textContent = duration(Number(node.dataset.since));
  }
}
let recentSignature;
export function renderRecentEvents(rows) {
  const mcp = rows.findLast(row=>row.source==='mcp' && row.run_id===snapshot?.run?.id);
  if (recentMcp?.id !== mcp?.id) {
    recentMcp = mcp;
    renderHealth();
  }
  const picked = new Map();
  for (const row of [...rows].reverse()) {
    if (!isDashboardEvent(row)) continue;
    const key = JSON.stringify([row.run_id,row.task_id,row.type,row.source,row.message]);
    if (!picked.has(key)) picked.set(key,row);
    if (picked.size === 8) break;
  }
  const signature = [...picked.values()].map(row=>row.id).join(",");
  if (signature === recentSignature) return;
  recentSignature = signature;
  const events = [...picked.values()].map(event=>{
    const item = element('li');
    const clock = element('time',new Date(event.at*1000).toLocaleTimeString('uk-UA'));
    clock.dateTime = new Date(event.at*1000).toISOString();
    const label = {
      'run.starting':'Сесію створено','run.running':'Координатора запущено',
      'run.completed':'Сесію завершено','run.cancelled':'Сесію зупинено',
      'run.failed':'Помилка сесії','run.interrupted':'Сесію перервано',
    }[event.type] || event.message;
    item.append(clock,element('span',label));
    item.dataset.tone = event.level==='error'?'bad':['warn','warning'].includes(event.level)?'warn':'unknown';
    return item;
  });
  $('overview-events').replaceChildren(...(events.length?events:[element('li','Важливих подій ще немає.')]));
}
