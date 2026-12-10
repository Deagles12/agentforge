import {$,action,api,date,details,element,num,cost} from './api.js';
import {eventIcon, setIconText, statusIcon} from './icons.js';
import {stateLabel,taskLabel} from './tasks.js';

const labels = ['Огляд','Промпт','Результат','Агенти','Журнал','Токени й витрати','Помилки'];
const pageSize = 25;
let offset=0, listTicket=0, detailTicket=0, selected, activeTab=0, timer;
let repeat;
const coordinator = run => ({claude:'Claude Code',openrouter:'OpenRouter'})[run.coordinator] || 'Codex';
const model = run => run.model || run.requested_model || '—';
const tone = run => ({completed:'good',failed:'bad',cancelled:'warn',interrupted:'warn'})[run.state] || 'unknown';
const elapsed = run => run.ended_at && run.started_at ? Math.max(0,Math.round(run.ended_at-run.started_at))+' с' : '—';
const title = text => (text || '').trim().replace(/\s+/g,' ').slice(0,240) || 'Сесія без назви';
const tabs = labels.map((label,index) => {
  const button = element('button',label);
  button.id='history-tab-'+index;
  button.setAttribute('role','tab');
  button.setAttribute('aria-controls','history-content');
  button.onclick=action(()=>showTab(index));
  return button;
});
$('history-tabs').append(...tabs);
$('history-tabs').onkeydown = event => {
  const index = {Home:0,End:tabs.length-1,ArrowLeft:(activeTab+tabs.length-1)%tabs.length,ArrowRight:(activeTab+1)%tabs.length}[event.key];
  if (index == null) return;
  event.preventDefault();
  tabs[index].focus();
  tabs[index].click();
};
export function historyRepeat(handler) { repeat=handler; }

export async function loadHistory(reset=true) {
  if (reset) offset=0;
  const ticket=++listTicket;
  const params=new URLSearchParams({limit:pageSize+1,offset,q:$('history-query').value.trim(),
    coordinator:$('history-coordinator').value,state:$('history-state').value});
  const day=$('history-date').value;
  if (day) {
    const from=new Date(day+'T00:00:00');
    const until=new Date(from);
    until.setDate(from.getDate()+1);
    params.set('since',from.getTime()/1000);
    params.set('until',until.getTime()/1000);
  }
  const runs=await api('history?'+params);
  if (ticket!==listTicket) return;
  const list=$('run-list');
  if (!offset) list.replaceChildren();
  if (!runs.length && !offset) list.append(element('p','Сесій за цими умовами немає.'));
  for (const run of runs.slice(0,pageSize)) {
    const button=element('button',null,'record history-record');
    button.type='button';
    button.dataset.run=run.id;
    button.setAttribute('aria-pressed',String(run.id===selected?.id));
    const heading=element('strong',title(run.preview));
    const state=setIconText(element('span',null,'history-state'),statusIcon(run.state),stateLabel(run.state));
    state.dataset.tone=tone(run);
    button.append(heading,state,element('small',[date(run.started_at),coordinator(run),model(run),elapsed(run)].join(' · ')));
    button.onclick=action(async()=>{
      const ticket=++detailTicket;
      const item=await api('run?run='+encodeURIComponent(run.id));
      if (ticket!==detailTicket) return;
      selected=item;
      for (const row of list.querySelectorAll('button')) row.setAttribute('aria-pressed',String(row.dataset.run===run.id));
      $('history-title').textContent=title(item.prompt);
      $('run-detail').hidden=false;
      await showTab(0);
    });
    list.append(button);
  }
  $('more-runs').hidden=runs.length<=pageSize;
  offset+=Math.min(pageSize,runs.length);
}
function pre(value,empty) { return element('pre',value || empty); }
function more(label, next) {
  const button=element('button',label);
  button.onclick=action(async()=>{button.disabled=true;try {await next();button.remove();} finally {button.disabled=false;}});
  return button;
}
async function showTab(index) {
  if (!selected) return;
  activeTab=index;
  const ticket=++detailTicket;
  const run=selected;
  const id=encodeURIComponent(run.id);
  const pane=$('history-content');
  tabs.forEach((button,i)=>{
    button.setAttribute('aria-selected',String(i===index));
    button.tabIndex=i===index?0:-1;
  });
  pane.setAttribute('aria-labelledby',tabs[index].id);
  pane.replaceChildren();
  if (index===0) {
    pane.append(details([['Статус',stateLabel(run.state)],['Координатор',coordinator(run)],['Модель',model(run)],
      ['Запитана модель',run.requested_model],['Effort',run.effort],['Авторизація',run.auth_method],
      ['Початок',date(run.started_at)],['Завершення',date(run.ended_at)],['Тривалість',elapsed(run)],['ID',run.id]]));
  } else if (index===1) pane.append(pre(run.prompt,'Промпт недоступний.'));
  else if (index===2) pane.append(pre(run.result,'Результат не записано.'));
  else if (index===3) {
    const list=element('ul',null,'history-tasks');
    pane.append(list);
    const tasks=async(start)=>{
      const rows=await api('tasks?limit=31&run='+id+'&offset='+start);
      if (ticket!==detailTicket) return;
      if (!rows.length && !start) list.append(element('li','Підзадач немає.'));
      for (const task of rows.slice(0,30)) list.append(element('li',[task.title,task.model,taskLabel(task),task.validation_status].filter(Boolean).join(' · ')));
      if (rows.length>30) pane.append(more('Більше підзадач',()=>tasks(start+30)));
    };
    await tasks(0);
  } else if (index===5) {
    const models=await api('usage?run='+id);
    if (ticket!==detailTicket) return;
    const usage=(label,data)=>details([['Джерело',label],['Вхід',num(data.input_tokens)],['Вихід',num(data.output_tokens)],
      ['Читання кешу',num(data.cached_input_tokens)],['Запис у кеш',num(data.cache_creation_input_tokens)],['Вартість',cost(data.cost_usd)]]);
    pane.append(usage(coordinator(run)+(run.coordinator==='claude'?' · оцінка CLI':''),run.usage || {}));
    for (const row of models) pane.append(usage(row.model || 'Воркери',row));
  } else {
    const list=element('ol',null,'history-log');
    pane.append(list);
    const log=async(before)=>{
      const rows=await api('events?limit=61&run='+id+(index===6?'&errors=1':'')+(before?'&before='+before:''));
      if (ticket!==detailTicket) return;
      if (!rows.length && !before) list.append(element('li',index===6?'Помилки не записано.':'Подій немає.'));
      const batch=rows.slice(-60);
      list.prepend(...batch.map(event=>{
        const item=setIconText(element('li'),eventIcon(event),date(event.at)+' · '+event.source+' · '+event.message);
        if (event.level==='error') item.dataset.tone='bad';
        return item;
      }));
      if (rows.length>60) pane.prepend(more('Старіші події',()=>log(batch[0].id)));
    };
    await log();
  }
}
$('history-copy').onclick=action(async()=>{if(selected)await navigator.clipboard.writeText(selected.prompt);});
$('history-repeat').onclick=()=>{if(selected)repeat?.(selected);};
$('more-runs').onclick=action(()=>loadHistory(false));
$('history-reload').onclick=action(()=>loadHistory());
for(const id of ['history-coordinator','history-state','history-date']) $(id).onchange=action(()=>loadHistory());
$('history-query').oninput=()=>{
  clearTimeout(timer);
  listTicket++;
  timer=setTimeout(action(()=>loadHistory()),220);
};
