import {$, api, cost, date, details, element, num} from './api.js';
import {lifecycle, paintState, stateLabel, taskDetail, tickCountdowns} from './tasks.js';
import {icon} from './icons.js';

const svgNS = 'http://www.w3.org/2000/svg';
const colors = ['#758198','#85a9d8','#e8c17b','#bca5dc','#83cba4','#f29a9e','#cf9d92','#48525e','#e08a4a'];
const categories = [
  ['queued','У черзі'],['running','Виконуються'],['testing','Тестуються'],
  ['reviewing','Очікують рев’ю'],['accepted','Прийняті'],['failed','Помилки'],
  ['rejected','Відхилені'],['cancelled','Скасовані'],['recovery_exhausted','Recovery exhausted'],
];
let overview;
let snapshot;
let health;
let stream = 'connecting';
let streamAt;
let activeComponent;
let requestId = 0;
let healthSignature;
let graphSignature;
const display = (id,value) => { if ($(id).textContent !== value) $(id).textContent = value; };
const active = state => ['starting','running','testing'].includes(state);
const fallback = (id,text) => $(id).replaceChildren(element('small',text));
const modelName = value => value?.split('/').at(-1)?.replace(/:free$/,'');
const coordinatorName = value => ({claude:'Claude Code',openrouter:'OpenRouter',codex:'Codex'})[value] || 'Codex';
const selectedCoordinator = () => snapshot?.run?.id && active(snapshot.run.state) ? snapshot.run.coordinator : $('default-coordinator').value;
const sum = values => {
  const known = values.filter(value => typeof value === 'number' && Number.isFinite(value));
  return known.length ? known.reduce((a,b) => a+b,0) : null;
};
const ratio = (part,total) => total ? Math.round(100*part/total)+'%' : '—';
const tokenText = source => num(source?.input_tokens)+' / '+num(source?.output_tokens);
function duration(from,to) {
  if (from == null) return '—';
  const seconds = Math.max(0,Math.floor((to ?? Date.now()/1000)-from));
  const hh = Math.floor(seconds/3600);
  const clock = [Math.floor(seconds/60)%60,seconds%60].map(value => String(value).padStart(2,'0')).join(':');
  return hh ? hh+':'+clock : clock;
}
function svg(tag,attrs) {
  const node = document.createElementNS(svgNS,tag);
  for (const [key,value] of Object.entries(attrs)) node.setAttribute(key,value);
  return node;
}
function chart(box,label) {
  return svg('svg',{viewBox:box,role:'img','aria-label':label});
}
function condition(verified,missing) {
  return verified === true ? 'good' : verified === false || missing === true ? 'bad' : 'unknown';
}
function components() {
  const h = health || {};
  const queue = snapshot?.queue;
  const workers = snapshot?.active || 0;
  const mcpFailed = overview?.recent.find(row => row.source === 'mcp');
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
function metricValues() {
  const totals = overview?.totals;
  display('workers',snapshot?.max_workers == null?'—':snapshot.active+' / '+snapshot.max_workers);
  display('counts',totals ? num(totals.completed)+' / '+num(totals.total) : '—');
  display('accepted-total',num(totals?.accepted));
  display('failed-total',num(totals?.failed));
  const rows = new Map([...(snapshot?.tasks || []),...(snapshot?.finished_agents || []),...(snapshot?.agents || [])].map(task=>[task.id,task]));
  const count = status => [...rows.values()].filter(task=>task.status===status).length;
  display('retrying-total',num(count('retry_wait')));
  display('exhausted-total',num(totals?.recovery_exhausted ?? count('recovery_exhausted')));
  const input = sum([totals?.input_tokens,overview?.codex_totals?.input_tokens]);
  const output = sum([totals?.output_tokens,overview?.codex_totals?.output_tokens]);
  display('tokens',num(input)+' / '+num(output));
  display('cost',cost(totals?.cost_usd));
}
function diagram(workers,run,openAgent,openSession) {
  const maximum = Math.max(workers.length,snapshot?.max_workers || health?.max_workers || 0);
  const stages = snapshot?.stages;
  const coordinator = run.id ? run.coordinator : $('default-coordinator').value;
  const signature = JSON.stringify([run.state,run.id,coordinator,run.model,run.mcp_state,workers,stages,maximum]);
  if (signature === graphSignature) return;
  graphSignature = signature;
  const focused = $('swarm').contains(document.activeElement) ? document.activeElement.dataset.nodeKey : null;
  const graph = element('div',null,'topology');
  const lead = element('button',null,'topology-node coordinator');
  lead.dataset.nodeKey = 'codex';
  lead.dataset.tone = active(run.state) ? 'good' : 'unknown';
  lead.append(element('strong',coordinatorName(coordinator)),element('span',stateLabel(run.state)));
  if (run.model) lead.append(element('small',run.model));
  lead.onclick = openSession;
  graph.append(lead);
  const mcp = element('div',null,'topology-node mcp-node');
  mcp.dataset.tone = run.mcp_state==='connected'?'good':run.mcp_state==='error'?'bad':'unknown';
  mcp.append(element('strong','AgentForge MCP'),element('small',{
    connected:'Підключено',error:'Помилка підключення',pending:'Підключення',
  }[run.mcp_state] || 'Очікує виклику'));
  graph.append(mcp);
  if (maximum) {
    const trunk = element('div',null,'topology-trunk');
    trunk.dataset.flow = workers.some(worker=>active(worker.status)) ? 'active' : 'idle';
    const junction = element('div',null,'topology-junction');
    const row = element('div',null,'topology-workers');
    for (let index=0; index<maximum; index++) {
      const worker = workers[index];
      const branch = element('div',null,'topology-branch');
      const node = element(worker?'button':'div',null,'topology-node');
      if (worker) {
        node.dataset.nodeKey = worker.id;
        node.dataset.tone = lifecycle(worker).tone;
        branch.dataset.flow = worker.status==='testing' || worker.status==='completed'?'returning':active(worker.status)?'active':'idle';
        node.onclick = () => openAgent(worker.id);
      }
      const label = element('span',worker ? null : 'Очікування');
      if (worker) paintState(label,worker);
      node.append(element('strong',modelName(worker?.model) || (worker ? 'Воркер '+worker.id : 'Слот '+(index+1))),label);
      if (worker) {
        const clock = element('small',duration(worker.started_at,worker.ended_at));
        if (worker.started_at && worker.ended_at==null) clock.dataset.since = worker.started_at;
        const metrics = element('span',null,'node-metrics');
        metrics.append(clock,element('small',tokenText(worker)+' токенів'));
        const detail = taskDetail(worker);
        node.append(element('small',worker.title),...(detail?[element('small',detail)]:[]),metrics);
      }
      branch.append(node);
      row.append(branch);
    }
    graph.append(trunk,junction,row);
    const validation = element('div',null,'topology-node validation');
    validation.dataset.tone = stages?.tests_failed?'bad':workers.some(worker=>worker.status==='testing')?'warn':stages?.tests_passed?'good':'unknown';
    validation.append(element('strong','Перевірка результатів'));
    if (stages?.tasks) {
      validation.append(element('small','Тести: '+stages.tests_passed+' пройдено · '+stages.tests_failed+' помилок'),
        element('small','Рев’ю: '+stages.accepted+' / '+stages.reviewed+' прийнято · '+stages.integrated+' інтегровано'));
    }
    graph.append(validation);
  }
  $('swarm').replaceChildren(graph);
  if (focused) [...graph.querySelectorAll('button')].find(button=>button.dataset.nodeKey===focused)?.focus({preventScroll:true});
}
function session(run,workers) {
  const stages = snapshot?.stages;
  if (!run.id) {
    fallback('session-summary','Активної сесії немає.');
    $('session-timeline').replaceChildren();
    return;
  }
  const execution = workers.some(worker=>worker.run_id===run.id && active(worker.status));
  const evidence = [
    ['Запуск',run.started_at != null],
    ['Делегування',stages?.tasks>0],
    ['Виконання',execution || stages?.completed>0],
    ['Тести',stages?.tests_passed>0 || stages?.tests_failed>0 || workers.some(worker=>worker.status==='testing')],
    ['Рев’ю',stages?.reviewed>0],['Інтеграція',stages?.integrated>0],
  ];
  const last = evidence.reduce((step,[label,seen])=>seen?label:step,stateLabel(run.state));
  $('session-summary').replaceChildren(element('p',run.prompt || 'Запит недоступний'),details([
    ['Початок',date(run.started_at)],['Стан',stateLabel(run.state)],['Останній підтверджений етап',last],
    ['Активні агенти',num(workers.filter(worker=>worker.run_id===run.id).length)],
    ['Завершені завдання',num(stages?.completed)+' / '+num(stages?.tasks)],
    ['Тести',stages?stages.tests_passed+' пройдено · '+stages.tests_failed+' помилок':'—'],
  ]));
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
  const workers = value.agents || [];
  display('run-state',stateLabel(run.state));
  diagram([...workers,...(value.finished_agents || [])],run,openAgent,openSession);
  session(run,workers);
  renderHealth();
  metricValues();
  tickOverview();
}
export function tickOverview() {
  tickCountdowns();
  const run = snapshot?.run;
  display('session-duration',duration(run?.started_at,run?.ended_at));
  for (const node of document.querySelectorAll('#swarm [data-since], #worker-chart [data-since]')) {
    node.textContent = duration(Number(node.dataset.since));
  }
}
function taskChart(totals) {
  if (!totals.total) return fallback('task-chart','За цей період завдань немає.');
  const drawing = chart('0 0 150 150','Кількість завдань: '+totals.total);
  drawing.append(svg('circle',{cx:75,cy:75,r:57,fill:'none',stroke:'#30343c','stroke-width':15}));
  const circumference = 2*Math.PI*57;
  let offset = 0;
  const legend = element('ul',null,'chart-legend');
  categories.forEach(([key,label],index) => {
    const count = totals[key];
    if (!count) return;
    const length = circumference*count/totals.total;
    drawing.append(svg('circle',{cx:75,cy:75,r:57,fill:'none',stroke:colors[index],'stroke-width':15,
      'stroke-dasharray':length+' '+(circumference-length),'stroke-dashoffset':-offset,transform:'rotate(-90 75 75)'}));
    offset += length;
    const item = element('li');
    const swatch = svg('svg',{viewBox:'0 0 10 10','aria-hidden':'true'});
    swatch.append(svg('circle',{cx:5,cy:5,r:4,fill:colors[index]}));
    item.append(swatch,element('span',label),element('strong',num(count)));
    legend.append(item);
  });
  const text = svg('text',{x:75,y:83,'text-anchor':'middle',class:'chart-total'});
  text.textContent = num(totals.total);
  drawing.append(text);
  $('task-chart').replaceChildren(drawing,legend);
}
const seriesNames = {codex:'Codex',claude:'Claude Code',openrouter:'OpenRouter'};
const seriesColors = {codex:'#85a9d8',claude:'#e8c17b',openrouter:'#83cba4'};
function metricValue(point,metric) {
  if (metric==='cache_creation_tokens') return point.cache_creation_tokens ?? point.cache_creation_input_tokens;
  if (metric!=='total') return point[metric];
  const values = [point.input_tokens,point.output_tokens];
  if (point.provider==='claude') values.push(point.cached_input_tokens,point.cache_creation_input_tokens);
  return sum(values);
}
function chartFilter(id,values,label) {
  const select = $(id);
  const chosen = select.value;
  const unique = [...new Set(values.filter(Boolean))].sort();
  const signature = JSON.stringify(unique);
  if (select.dataset.signature!==signature) {
    select.dataset.signature=signature;
    select.replaceChildren(new Option(label,''),...unique.map(value=>new Option(value,value)));
    if (unique.includes(chosen)) select.value=chosen;
  }
}
function tokenChart() {
  if (!overview) return;
  const metric = $('token-kind').value;
  const source = $('token-provider').value;
  const measurements = (overview.usage_series || []).filter(row=>!source || row.provider===source);
  chartFilter('token-model',measurements.map(row=>row.model),'Усі моделі');
  chartFilter('token-agent',measurements.map(row=>row.task_id),'Усі агенти');
  const model = $('token-model').value;
  const agent = $('token-agent').value;
  const points = measurements.filter(row=>(!model || row.model===model) && (!agent || row.task_id===agent) &&
    metricValue(row,metric)!=null);
  $('token-sparkline').replaceChildren();
  if (!points.length) {
    display('token-updated','');
    return fallback('token-chart','Очікується статистика провайдера.');
  }
  const groups = new Map();
  for (const point of points) {
    if (!groups.has(point.provider)) groups.set(point.provider,[]);
    const series = groups.get(point.provider);
    series.push({at:point.at,value:(series.at(-1)?.value ?? 0)+metricValue(point,metric)});
  }
  const values = [...groups.values()].flat().map(point=>point.value);
  const max = Math.max(1,...values), min = Math.min(0,...values);
  const start = points.at(0).at, end = points.at(-1).at;
  const drawing = chart('0 0 320 115','Підтверджені показники використання у часі');
  for (const y of [10,40,70,100]) drawing.append(svg('line',{x1:8,x2:310,y1:y,y2:y,class:'chart-grid'}));
  const legend = element('div',null,'chart-range');
  const formatter = metric==='cost_usd'?cost:num;
  for (const [provider,series] of groups) {
    const color = seriesColors[provider] || '#a4aab5';
    const coords = series.map(point=>[start===end?159:8+302*(point.at-start)/(end-start),100-90*(point.value-min)/(max-min)]);
    const path = {points:coords.map(pair=>pair.join(',')).join(' '),fill:'none',stroke:color,'stroke-width':2};
    drawing.append(svg('polyline',path));
    if (coords.length>=2) {
      let mini=$('token-sparkline').querySelector('svg');
      if (!mini) {
        mini=chart('0 0 320 115','Тренд використання');
        $('token-sparkline').append(mini);
      }
      mini.append(svg('polyline',path));
    }
    coords.forEach(([x,y],index)=>{
      const dot=svg('circle',{cx:x,cy:y,r:coords.length>25?1.5:3,fill:color});
      const title=svg('title',{});
      title.textContent=date(series[index].at)+' · '+formatter(series[index].value);
      dot.append(title);
      drawing.append(dot);
    });
    legend.append(element('small',(seriesNames[provider]||provider)+' · '+formatter(series.at(-1).value)));
  }
  const range = element('div',null,'chart-range');
  range.append(element('small',date(start)),element('small',end!==start?date(end):''));
  $('token-chart').replaceChildren(drawing,range,legend);
  const active = ['starting','running','stopping'].includes(snapshot?.run?.state) || snapshot?.active>0;
  display('token-updated','Оновлено '+date(end)+(active?' · Очікується наступна статистика провайдера':'')+
    (metric==='cost_usd' && groups.has('claude')?' · Claude: оцінка CLI':''));
}
function usageByModel(points) {
  const groups = new Map();
  for (const point of points) {
    const key = JSON.stringify([point.provider,point.model]);
    if (!groups.has(key)) groups.set(key,{provider:point.provider,model:point.model,rows:[],tasks:new Set()});
    const group = groups.get(key);
    group.rows.push(point);
    if (point.task_id) group.tasks.add(point.task_id);
  }
  if (!groups.size) return fallback('usage-by-model','Провайдери ще не повідомили статистику.');
  const table = element('table',null,'model-usage-table');
  const head = element('tr');
  for (const title of ['Модель','Джерело','Вхід','Вихід','Кеш','Вартість','Завдання']) head.append(element('th',title));
  const header=element('thead');
  header.append(head);
  const body=element('tbody');
  for (const group of groups.values()) {
    const row=element('tr');
    const model=element('td');
    if (group.model) {
      const button=element('button',group.model);
      button.type='button';
      button.onclick=()=>{
        if ([...$('token-provider').options].some(option=>option.value===group.provider)) $('token-provider').value=group.provider;
        $('token-agent').value='';
        tokenChart();
        $('token-model').value=group.model;
        tokenChart();
        $('token-chart').scrollIntoView({block:'nearest'});
      };
      model.append(button);
    } else model.textContent='—';
    row.append(model);
    for (const value of [seriesNames[group.provider]||group.provider,num(sum(group.rows.map(point=>point.input_tokens))),
      num(sum(group.rows.map(point=>point.output_tokens))),num(sum(group.rows.map(point=>point.cached_input_tokens))),
      cost(sum(group.rows.map(point=>point.cost_usd)))+(group.provider==='claude'?' · оцінка':''),
      group.tasks.size?num(group.tasks.size):'—']) row.append(element('td',value));
    body.append(row);
  }
  table.append(header,body);
  $('usage-by-model').replaceChildren(table);
}
function bar(value,max,label) {
  const meter = element('meter');
  meter.max = Math.max(1,max);
  meter.value = value;
  meter.setAttribute('aria-label',label);
  return meter;
}
function workerChart() {
  const workers = snapshot?.agents || [];
  if (!workers.length) return fallback('worker-chart','Немає активних воркерів.');
  const elapsed = worker => worker.started_at==null?0:Math.max(0,(Date.now()/1000)-worker.started_at);
  const max = Math.max(...workers.map(elapsed));
  $('worker-chart').replaceChildren(...workers.map(worker=>{
    const row = element('div',null,'chart-row');
    const heading = element('div',null,'heading');
    const clock = element('small',duration(worker.started_at));
    if (worker.started_at != null) clock.dataset.since = worker.started_at;
    heading.append(element('strong',modelName(worker.model) || worker.id),clock);
    const state = paintState(element('small'),worker);
    row.append(heading,state);
    if (worker.started_at!=null) row.append(bar(elapsed(worker),max,'Тривалість відносно найдовшого активного воркера'));
    return row;
  }));
}
function modelChart(models) {
  if (!models.length) return fallback('model-chart','Статистики моделей за цей період немає.');
  const maximum = Math.max(...models.map(model=>model.completed));
  $('model-chart').replaceChildren(...models.map(model=>{
    const row = element('div',null,'chart-row');
    row.append(element('strong',modelName(model.model)),bar(model.completed,maximum,'Завершені завдання'),
      element('small',num(model.completed)+' завершено · '+ratio(model.accepted,model.reviewed)+' прийнято · '+
        ratio(model.failed,model.tasks)+' помилок · '+ratio(model.retried,model.tasks)+' повторів'),
      element('small',num(sum([model.input_tokens,model.output_tokens]))+' токенів · '+(model.duration==null?'—':num(Math.round(model.duration))+' с у середньому')));
    return row;
  }));
}
function costChart(data) {
  const groups = [['За сесіями',data.costs.map(row=>[row.run_id.slice(0,8),row.cost_usd])],
    ['За моделями',data.models.filter(row=>row.cost_usd!=null).map(row=>[modelName(row.model),row.cost_usd])]];
  if (groups.every(([,rows])=>!rows.length)) return fallback('cost-chart','Провайдер не повідомив вартість за цей період.');
  $('cost-chart').replaceChildren(...groups.map(([label,rows])=>{
    const section = element('div',null,'chart-row');
    section.append(element('strong',label));
    const max = Math.max(0,...rows.map(row=>row[1]));
    if (!rows.length) section.append(element('small','Немає даних.'));
    for (const [name,value] of rows) {
      const title = element('div',null,'heading');
      title.append(element('small',name),element('small',cost(value)));
      section.append(title,bar(value,max,'Вартість у доларах'));
    }
    return section;
  }));
}
export async function loadOverview() {
  const ticket = ++requestId;
  const data = await api('overview?period='+encodeURIComponent($('overview-period').value));
  if (ticket!==requestId) return;
  overview = data;
  metricValues();
  taskChart(data.totals);
  tokenChart();
  usageByModel(data.usage_series || []);
  workerChart();
  modelChart(data.models);
  costChart(data);
  renderHealth();
  const events = data.recent.map(event=>{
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
$('token-provider').onchange = tokenChart;
$('token-kind').onchange = tokenChart;
$('token-model').onchange = tokenChart;
$('token-agent').onchange = tokenChart;
