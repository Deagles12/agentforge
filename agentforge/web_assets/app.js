'use strict';

const $ = id => document.getElementById(id);
let setup = null, state = null, busy = false, connected = false, refreshing = false;
let selected = null, taskFingerprint = '', logTicket = 0;
const active = () => ['starting','running','stopping'].includes(state?.run?.state);
const num = value => value == null ? '—' : Number(value).toLocaleString('uk-UA');
const money = value => value == null ? '—' : '$' + Number(value).toFixed(4);
const runLabels = {idle:['Очікування','wait'],starting:['Запуск Codex','warn'],running:['Codex працює','live'],stopping:['Зупинка','warn'],completed:['Сесія завершена','good'],failed:['Помилка','bad'],cancelled:['Зупинено','wait']};
const taskLabels = {queued:['У черзі','wait'],starting:['Запуск','warn'],running:['Працює','live'],completed:['Виконано','good'],failed:['Помилка','bad'],validation_failed:['Тести не пройшли','bad'],cancelled:['Скасовано','wait'],blocked:['Заблоковано','warn']};
function signal(node, text, tone) {node.textContent=text;node.dataset.tone=tone;}
function setText(node, value) {if(node.textContent!==value) node.textContent=value;}
function logText(node, value) {
  const follow = node.scrollHeight-node.scrollTop-node.clientHeight<30;
  if(node.textContent!==value){node.textContent=value;if(follow)node.scrollTop=node.scrollHeight;}
}
function notice(id,value='') {$(id).textContent=value;$(id).hidden=!value;}
async function request(path, options) {
  const response=await fetch(path, options);
  const data=await response.json();
  if(!response.ok) throw new Error(data.error || 'Запит не виконано.');
  return data;
}
const post=(path,data)=>request(path,{method:'POST',headers:{'X-AgentForge':'dashboard','Content-Type':'application/json'},body:JSON.stringify(data)});
function controls() {
  const ready = setup?.key_saved && setup.codex_installed && setup.opencode_installed && setup.workspace_ready;
  $('run-start').disabled=busy||!connected||active()||!ready||!$('run-task').value.trim()||!$('approve-provider').checked;
  $('run-stop').disabled=busy||!connected||!active()||state?.run?.state==='stopping';
  $('open-workspace').disabled=busy||!connected||!setup?.workspace_ready;
  for(const id of ['api-key','save-key','run-task','approve-provider']) $(id).disabled=busy||active();
}
async function loadSetup() {
  try {
    setup=await request('/api/setup');
    const checks=[['codex-check',setup.codex_installed,'Codex'],['opencode-check',setup.opencode_installed,'OpenCode'],['key-state',setup.key_saved,'OpenRouter'],['git-check',setup.workspace_ready,'Git']];
    for(const [id,ok,label] of checks) { signal($(id),label,ok?'good':'warn'); $(id).title=label+(ok?' · готово':' · не готово'); $(id).setAttribute('aria-label',$(id).title); }
    const ready=checks.every(x=>x[1]);
    signal($('setup-state'),ready?'Готово':'Потрібне налаштування',ready?'good':'warn');
    if(!ready) $('settings').open=true;
    setText($('project'),setup.project||'workspace');
    $('setup-notice').textContent=[setup.workspace_error,setup.key_error].filter(Boolean).join(' · ');
  } catch(error) {
    setup=null; signal($('setup-state'),'Помилка перевірки','bad');
    $('settings').open=true;$('setup-notice').textContent=error.message;
  }
  controls();
}
function updateElapsed() {
  const run=state?.run;
  if(!run?.started_at){$('elapsed').textContent='';return;}
  const seconds=Math.max(0,Math.floor((run.ended_at??Date.now()/1000)-run.started_at));
  $('elapsed').textContent=[Math.floor(seconds/3600),Math.floor(seconds/60)%60,seconds%60].map(n=>String(n).padStart(2,'0')).join(':');
}
function renderTasks(rows) {
  const fingerprint=JSON.stringify(rows);
  if(fingerprint===taskFingerprint)return;
  taskFingerprint=fingerprint;
  if(selected&&!rows.some(x=>x.id===selected)) selected=null;
  const list=$('tasks'),focus=list.contains(document.activeElement)?document.activeElement.dataset.task:null;
  list.replaceChildren();
  if(!rows.length){const li=document.createElement('li');li.className='empty';li.textContent='Ще немає задач. Введи завдання вище.';list.append(li);}
  for(const row of rows){
    const li=document.createElement('li'),button=document.createElement('button');button.className='task';button.type='button';button.dataset.task=row.id;
    button.setAttribute('aria-controls','journal');button.setAttribute('aria-expanded',String(selected===row.id&&$('journal').open));
    const title=document.createElement('strong');title.textContent=row.title;
    const status=document.createElement('span');status.className='signal';signal(status,...(taskLabels[row.status]||[row.status,'wait']));
    const model=document.createElement('span');model.className='hint';model.textContent=row.model||'Модель ще не обрана';
    const check=document.createElement('span');check.className='hint review';check.textContent=row.reviewed?(row.accepted?'Рев’ю: прийнято':'Рев’ю: відхилено'):({passed:'Тести: пройшли',failed:'Тести: помилка'})[row.validation_status]||'Рев’ю: не проведено';
    const details=document.createElement('span');details.className='detail hint';details.textContent='Токени '+num(row.input_tokens)+' / '+num(row.output_tokens)+' · '+money(row.cost_usd)+' · Спроб: '+num(row.attempts);
    if(row.error){details.textContent+=' · '+row.error;}
    button.append(title,status,model,check,details);button.addEventListener('click',()=>chooseTask(row.id));li.append(button);list.append(li);
    if(row.id===focus)button.focus({preventScroll:true});
  }
  syncJournal();
}
function syncJournal(){
  const row=state?.tasks.find(x=>x.id===selected);
  $('log-title').textContent=row?'Журнал: '+row.title:'Журнал воркерів';
  for(const b of $('tasks').querySelectorAll('button'))b.setAttribute('aria-expanded',String($('journal').open&&b.dataset.task===selected));
}
function chooseTask(id){
  if(selected===id&&$('journal').open){$('journal').open=false;return;}
  selected=id;$('journal').open=true;syncJournal();refreshLogs();$('journal').scrollIntoView({block:'nearest'});
}
async function refreshLogs(){
  const ticket=++logTicket;
  if(!$('journal').open)return;
  try{const rows=await request('/api/logs'+(selected?'?task='+encodeURIComponent(selected):''));if(ticket===logTicket&&$('journal').open)logText($('logs'),rows.length?rows.map(r=>new Date(r.at*1000).toLocaleTimeString('uk-UA')+' '+r.level+' '+r.message).join('\n'):'Поки немає записів.');}
  catch{if(ticket===logTicket)logText($('logs'),'Не вдалося завантажити журнал.');}
}
function render(s){
  state=s;
  const run=s.run||{state:'idle',log:[]},rows=s.tasks||[],counts=s.counts||{};
  const finished=counts.completed??0,failed=(counts.failed??0)+(counts.validation_failed??0),queued=counts.queued??0;
  const total=Object.keys(counts).length?Object.values(counts).reduce((a,b)=>a+b,0):rows.length;
  signal($('run-state'),...(runLabels[run.state]||[run.state,'wait']));
  signal($('lead-state'),run.state==='running'?'Codex працює':(runLabels[run.state]||['Codex','wait'])[0],(runLabels[run.state]||['','wait'])[1]);
  signal($('queue'),({running:'Черга активна',paused:'Черга на паузі',stopped:'Черга зупинена',unselected:'Черга недоступна'})[s.queue]||s.queue,s.queue==='running'?'live':s.queue==='paused'?'warn':'wait');
  signal($('worker-state'),s.active?s.active+' працюють':queued?queued+' у черзі':'Немає активних',s.active?'live':queued?'warn':'wait');
  const current=run.started_at?rows.filter(r=>r.created>=run.started_at):[];
  const accepted=current.filter(r=>r.reviewed&&r.accepted).length,reviewed=current.filter(r=>r.reviewed).length,done=current.filter(r=>r.status==='completed').length;
  signal($('review-state'),reviewed?accepted+' / '+reviewed+' прийнято':done?done+' очікують рев’ю':'Очікування',reviewed?'good':done?'warn':'wait');
  $('workers').textContent=s.max_workers==null?'—':s.active+' / '+s.max_workers;
  const slots=$('slots');slots.replaceChildren();for(let i=0;i<(s.max_workers||0);i++){const n=document.createElement('i');if(i<s.active)n.className='active';slots.append(n);}
  $('completed').textContent=s.project?finished+' / '+total:'—';
  $('task-count').textContent='Завершені / усі';
  $('task-summary').textContent=queued+' у черзі · '+(s.active||0)+' активних · '+failed+' помилок';
  const input=s.usage?.input_tokens,output=s.usage?.output_tokens;
  const short=value=>value==null?'—':Intl.NumberFormat('en',{notation:'compact',maximumFractionDigits:1}).format(value);
  $('tokens').textContent=input==null&&output==null?'—':short((input??0)+(output??0));
  $('tokens').title='Вхід із кешем: '+num(input)+' / вихід: '+num(output);
  $('cost').textContent=s.usage?.cost_usd==null?'—':'
  $('codex-usage').textContent=run.usage?'Токени Codex: '+num(run.usage.input_tokens)+' / '+num(run.usage.output_tokens):'Токени Codex: —';
  logText($('run-log'),run.log.length?run.log.join('\n'):'Тут з’являться повідомлення керівника.');
  updateElapsed();renderTasks(rows);controls();
}
async function refresh(){
  if(refreshing)return;refreshing=true;
  try{
    const data=await request('/api/status');connected=true;signal($('connection'),'Онлайн','good');notice('notice');render(data);
    if($('journal').open)refreshLogs();
  }catch{connected=false;signal($('connection'),'Немає з’єднання','bad');notice('notice','Не вдалося з’єднатися з AgentForge. Перевір, чи запущена програма.');controls();}
  finally{refreshing=false;}
}
async function perform(fn,id='run-notice'){
  if(busy)return;busy=true;controls();notice(id);
  try{await fn();}catch(error){notice(id,error.message);}
  finally{busy=false;controls();refresh();}
}
$('save-key').addEventListener('click',()=>perform(async()=>{
  const key=$('api-key').value.trim();if(!key)throw new Error('Введи ключ OpenRouter.');
  await post('/api/key',{key});$('api-key').value='';await loadSetup();$('setup-notice').textContent='Ключ перевірено та збережено.';
},'setup-notice'));
$('open-workspace').addEventListener('click',()=>perform(()=>post('/api/workspace/open',{})));
$('run-start').addEventListener('click',()=>perform(async()=>{
  if(!$('approve-provider').checked)return;
  await post('/api/run',{task:$('run-task').value,approved:true});
  await refresh();
}));
$('run-stop').addEventListener('click',()=>perform(async()=>{if(confirm('Зупинити поточну сесію?'))await post('/api/run/stop',{});}));
for(const id of ['run-task','approve-provider'])$(id).addEventListener('input',controls);
$('journal').addEventListener('toggle',()=>{if(!$('journal').open)selected=null;syncJournal();refreshLogs();});
loadSetup();refresh();setInterval(refresh,1500);setInterval(updateElapsed,1000);
+Number(s.usage.cost_usd).toFixed(s.usage.cost_usd>0&&s.usage.cost_usd<0.01?4:2);
  $('codex-usage').textContent=run.usage?'Токени Codex: '+num(run.usage.input_tokens)+' / '+num(run.usage.output_tokens):'Токени Codex: —';
  logText($('run-log'),run.log.length?run.log.join('\n'):'Тут з’являться повідомлення керівника.');
  updateElapsed();renderTasks(rows);controls();
}
async function refresh(){
  if(refreshing)return;refreshing=true;
  try{
    const data=await request('/api/status');connected=true;signal($('connection'),'Онлайн','good');notice('notice');render(data);
    if($('journal').open)refreshLogs();
  }catch{connected=false;signal($('connection'),'Немає з’єднання','bad');notice('notice','Не вдалося з’єднатися з AgentForge. Перевір, чи запущена програма.');controls();}
  finally{refreshing=false;}
}
async function perform(fn,id='run-notice'){
  if(busy)return;busy=true;controls();notice(id);
  try{await fn();}catch(error){notice(id,error.message);}
  finally{busy=false;controls();refresh();}
}
$('save-key').addEventListener('click',()=>perform(async()=>{
  const key=$('api-key').value.trim();if(!key)throw new Error('Введи ключ OpenRouter.');
  await post('/api/key',{key});$('api-key').value='';await loadSetup();$('setup-notice').textContent='Ключ перевірено та збережено.';
},'setup-notice'));
$('open-workspace').addEventListener('click',()=>perform(()=>post('/api/workspace/open',{})));
$('run-start').addEventListener('click',()=>perform(async()=>{
  if(!$('approve-provider').checked)return;
  await post('/api/run',{task:$('run-task').value,approved:true});
  await refresh();
}));
$('run-stop').addEventListener('click',()=>perform(async()=>{if(confirm('Зупинити поточну сесію?'))await post('/api/run/stop',{});}));
for(const id of ['run-task','approve-provider'])$(id).addEventListener('input',controls);
$('journal').addEventListener('toggle',()=>{if(!$('journal').open)selected=null;syncJournal();refreshLogs();});
loadSetup();refresh();setInterval(refresh,1500);setInterval(updateElapsed,1000);
