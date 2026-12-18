'use strict';
const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;')
  .replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;');
const paths = {
  folder:'M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z',
  down:'m6 9 6 6 6-6', arrow:'m9 6 6 6-6 6', close:'M6 6l12 12M6 18 18 6',
  refresh:'M20 5v6h-6M4 19v-6h6M5 8a8 8 0 0 1 15 3M4 13a8 8 0 0 0 15 3',
  pause:'M8 5v14m8-14v14', play:'M6 4v16l13-8z',
  search:'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0zm-2 5.5 5 5',
  lock:'M5 10h14v11H5zM8 10V7a4 4 0 1 1 8 0v3',
  edit:'M4 16 16 4q2-2 4 0t0 4L8 20l-5 1zm10-10 4 4',
  clock:'M12 3a9 9 0 1 1-.01 0M12 7v5l3 2',
};
function icon(key) {
  return '<svg class="icon-svg" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="'+paths[key]+'"/></svg>';
}
document.querySelectorAll('[data-icon]').forEach(node => node.innerHTML = icon(node.dataset.icon));
$('core').innerHTML = reactor();
$('traces').innerHTML = traces();

const people = new Map([
  ['researcher', ['София','Исследователь','Источники и проверка фактов']],
  ['architect', ['Марк','Архитектор','Архитектура и интерфейсы']],
  ['engineer', ['Лев','Инженер','Реализация и тесты']],
  ['critic', ['Вера','Рецензент','Проверка кода и выводов']],
  ['experimenter', ['Макс','Экспериментатор','Эксперименты и метрики']],
  ['audio-evaluator', ['Ника','Аудиоэксперт','Прослушивание и оценка речи']],
  ['main', ['J.A.R.V.I.S.','Координатор','Распределение задач']],
]);
const states = {running:'В работе',starting:'Запуск',quiet:'Нет активности',unknown:'Нет данных',
  completed:'Завершено',failed:'Ошибка',interrupted:'Прервано',idle:'Ожидает'};
const active = run => run && ['running','starting'].includes(run.state);
const keyOf = run => run.role || 'thread-'+run.id;
const idOf = run => run.id+'-'+run.turn;
const infoOf = (key, run) => people.get(key) || [run?.nickname || key, run?.role || 'Сабагент',''];
const nameOf = (key, run) => localStorage.getItem('desk.name.'+key) || infoOf(key,run)[0];
const taskOf = run => run.task.replaceAll('_',' ') || people.get(run.role)?.[2] || run.role || 'Сабагент';
const time = (ms, full=false) => new Date(ms).toLocaleString('ru-RU', {
  timeZone:'Europe/Moscow',hour:'2-digit',minute:'2-digit',second:'2-digit',
  ...(full ? {day:'2-digit',month:'2-digit'} : {})});
let data, filter='all', paused=false, request, project=localStorage.getItem('desk.project') || '';
let selected, maxRows=10, syncedAt=0, online=false;
function duration(run) {
  let ms = run.duration ?? (run.end ? run.end-run.start : null);
  if (active(run) && data.stale) ms=run.last-run.start;
  else if (active(run)) ms = data.now - run.start + (online && !paused ? Date.now()-syncedAt : 0);
  if (ms === null) return '—';
  const sec = Math.max(0,Math.floor(ms/1000));
  const pad = n => String(n).padStart(2,'0');
  return (sec>=3600 ? pad(Math.floor(sec/3600))+':' : '')+pad(Math.floor(sec/60)%60)+':'+pad(sec%60);
}
function timer(run) {
  return '<span class="time" data-timer="'+esc(idOf(run))+'">'+duration(run)+'</span>';
}
function pill(state) {
  return '<span class="pill '+state+'">'+states[state]+'</span>';
}
function setHTML(node, html) {
  // Avoid losing focus or interaction on updates with identical content.
  if (node.rendered === html) return;
  const target = node.contains(document.activeElement) ? document.activeElement.dataset.focus : null;
  node.innerHTML = html;
  node.rendered = html;
  if (target) Array.from(node.querySelectorAll('[data-focus]')).find(el=>el.dataset.focus===target)?.focus({preventScroll:true});
}
function team() {
  const keys = new Set([...people.keys()].filter(k => data.roles.includes(k)).concat(data.roles));
  data.runs.filter(active).forEach(r=>keys.add(keyOf(r)));
  return [...keys].map(key => {
    const runs = data.runs.filter(r => keyOf(r) === key);
    return {key, run:runs[0], busy:runs.filter(active).length};
  });
}
function renderLead() {
  const main=data.main[0];
  const count=main ? data.runs.filter(r=>active(r) && r.parent===main.id).length : 0;
  $('lead').disabled=!main;
  setHTML($('lead-data'),'<span class="lead-name">'+esc(nameOf('main'))+'</span>'+
    '<span class="lead-state">'+pill(main?.state || 'idle')+
    (main?.model?'<span>'+esc(main.model)+'</span>':'')+'</span>'+
    (main?'<span class="stats"><span>Агенты <b>'+count+(data.limit?' / '+Number(data.limit):'')+
      '</b></span><span>Время <b>'+timer(main)+'</b></span></span>':''));
}
function renderGrid() {
  const members=team();
  $('total').textContent=members.length;
  const cards=members.filter(({busy,run}) => filter==='all' ||
    (filter==='busy' ? busy : !busy && !['quiet','unknown'].includes(run?.state)))
    .map(({key,run,busy})=>{
      const [,role,summary]=infoOf(key,run);
      const status=run?.state || 'idle';
      const stage = busy && data.events.find(e=>e.source==='agent' && e.thread===run.id && e.at>=run.start);
      const footer = stage ? eventText(stage) : run ? taskOf(run) : summary;
      return '<button class="card'+(busy?' working':'')+'" data-key="'+esc(key)+'" data-focus="'+esc(key)+'">'+
        '<span class="cardtop">'+portrait(key)+'<span class="who"><span class="name">'+esc(nameOf(key,run))+
        '</span><span class="sub">'+esc(role)+'</span></span>'+pill(status)+'</span>'+
        '<span class="cardfoot"><span class="summary">'+esc(footer)+'</span>'+
        (busy>1?'<b>×'+busy+'</b>':run?timer(run):'')+icon('arrow')+'</span></button>';
    });
  setHTML($('grid'),cards.join('') || '<div class="empty">'+
    (filter==='busy'?'Сейчас нет активных сабагентов.':filter==='idle'?'Нет свободных сабагентов.':'В проекте нет настроенных ролей.')+'</div>');
}
const eventLabels = new Map(Object.entries({
  started:'Начало работы', completed:'Задача выполнена', failed:'Ошибка выполнения', interrupted:'Задача прервана',
  SessionStart:'Начало сессии',SessionEnd:'Сессия закрыта',UserPromptSubmit:'Запрос получен',
  SubagentStart:'Сабагент запущен',SubagentStop:'Ответ сабагента',Stop:'Ответ готов',Interrupt:'Остановка',
  inspect:'Изучение задачи',design:'Проектирование',implement:'Реализация',verify:'Проверка',review:'Ревью',
  evaluate:'Оценка результата',done:'Работа завершена',blocked:'Нужна помощь'
}));
const voiceLabels = new Map(Object.entries({
  inspect:'Подготовка ответа',done:'Ответ готов',blocked:'Ошибка ответа',interrupted:'Ответ прерван',
  tool_started:'Вызов инструмента',tool_completed:'Вызов инструмента завершён',
  subagent_started:'Сабагент запущен',approval_required:'Требуется подтверждение'
}));
const sources = new Map([['history','История Codex'],['hook','Хук Codex'],['agent','Агент'],['voice','HoloStark']]);
const eventText = e=>(e.source==='voice'?voiceLabels:eventLabels).get(e.event)||e.event;
const eventName = e=>nameOf(e.role||'thread-'+e.thread,e);
function renderEvents(query) {
  const events=data.events.filter(e=>[eventName(e),eventText(e),e.event,e.role,e.source,sources.get(e.source),
    data.projects[e.project]].join(' ').toLowerCase().includes(query));
  $('event-count').textContent=events.length;
  const last=data.events[0];
  $('latest').textContent=last ? eventName(last)+'  /  '+eventText(last)+'  ·  '+time(last.at) : 'Ожидание событий';
  setHTML($('events'),events.map(e=>
    '<div class="row signal"><span class="stamp">'+time(e.at,true)+'</span><span class="person">'+
    portrait(e.role)+'<b>'+esc(eventName(e))+'</b></span><span>'+esc(eventText(e))+
    (project==='all'?'<small> · '+esc(data.projects[e.project])+'</small>':'')+'</span>'+
    '<span class="source" title="'+esc(e.event)+'">'+esc(sources.get(e.source))+'</span></div>').join('')||
    '<div class="empty">'+(project==='windows' && !query
      ? 'Событий пока нет. Проверь доверие к HoloStar в настройках Hooks приложения Codex и открой новую сессию.'
      : 'Событий нет.')+'</div>');
}
for(const type of ['runs','events']){
  $('tab-'+type).onclick=()=>{
    $('tab-runs').setAttribute('aria-pressed',String(type==='runs'));
    $('tab-events').setAttribute('aria-pressed',String(type==='events'));
    $('run-table').hidden=type!=='runs';
    $('event-table').hidden=type!=='events';
    $('search').value=''; if(data)renderRows();
  };
}
function renderRows() {
  const query=$('search').value.toLowerCase().trim();
  renderEvents(query);
  const matches=data.runs.filter(r => [nameOf(keyOf(r),r),r.role,r.nickname,r.task,taskOf(r),states[r.state],
    data.projects[r.project],r.model,r.id].join(' ').toLowerCase().includes(query));
  $('run-count').textContent=matches.length;
  $('more').hidden=matches.length<=maxRows;
  setHTML($('runs'),matches.slice(0,maxRows).map(r=>{
    const key=keyOf(r);
    return '<button class="row run" data-run="'+esc(idOf(r))+'" data-focus="'+esc(idOf(r))+'">'+
      '<span class="person">'+portrait(key)+'<b>'+esc(nameOf(key,r))+'</b></span>'+
      '<span class="task">'+esc(taskOf(r))+(project==='all'?'<small>'+esc(data.projects[r.project])+'</small>':'')+'</span>'+
      '<span>'+pill(r.state)+'</span><span class="stamp">'+time(r.start,true)+'</span>'+
      '<span class="elapsed">'+icon('clock')+timer(r)+icon('arrow')+'</span></button>';
  }).join('') || '<div class="empty">'+(query?'Ничего не найдено.':'Запусков пока нет.')+'</div>');
}
function render() {
  if (!data) return;
  setHTML($('project'),Object.entries(data.projects).map(([id,name])=>
    '<option value="'+esc(id)+'">'+esc(name)+'</option>').join('')+'<option value="all">Все проекты</option>');
  $('project').value=data.selected;
  const windows=project==='windows';
  $('windows-feed').hidden=!windows;
  $('team-view').hidden=windows;
  if (windows && !$('tab-runs').hidden) $('tab-events').click();
  if (!windows && $('tab-runs').hidden) $('tab-runs').click();
  $('tab-runs').hidden=windows;
  $('sync').textContent='Обновлено в '+time(data.now)+' МСК';
  renderLead(); renderGrid(); renderRows();
  if ($('details').open) renderDetails();
}
function renderDetails() {
  const {key,runId}=selected;
  const rows=(key==='main'?data.main:data.runs).filter(r=>keyOf(r)===key && (!runId || idOf(r)===runId));
  const run=rows[0], [,role,summary]=infoOf(key,run);
  $('caption').textContent=runId?'Детали запуска':'Карточка агента';
  setHTML($('identity'),portrait(key)+'<div class="who"><h3 id="name">'+esc(nameOf(key,run))+
    '</h3><span class="sub">'+esc(role)+'</span></div><button class="icon" data-focus="edit" id="edit" title="Переименовать" aria-label="Переименовать">'+icon('edit')+'</button>');
  const blocks = rows.map(r => {
    const lines=[
      ['Проект',data.projects[r.project]],['Имя в Codex',r.nickname],['Модель',[r.model,r.effort].filter(Boolean).join(' · ')],
      ['Последнее событие',r.action ? r.action+' · '+time(r.last,true):null],
      ['Старт',time(r.start,true)],['Финиш',r.end?time(r.end,true):null],
      ['Сессия',r.id],['Координатор',r.parent],
    ].filter(([,v])=>v);
    return '<article><div class="line">'+pill(r.state)+timer(r)+'</div><h4>'+esc(taskOf(r))+'</h4>'+
      (r.state==='quiet'?'<small>Более 5 минут без событий. Завершение не подтверждено.</small>':'')+
      '<dl>'+lines.map(([k,v])=>'<dt>'+k+'</dt><dd>'+esc(v)+'</dd>').join('')+'</dl></article>';
  });
  setHTML($('info'),'<p>'+(rows.length?'':esc(summary)+' ')+(people.has(key)?'<code>'+esc(key)+'</code>':'')+'</p>'+
    (blocks.join('') || '<div class="empty">В выбранном проекте запусков пока нет.</div>'));
}
function details(key,runId) {
  selected={key,runId};
  $('rename').hidden=true;
  renderDetails();
  $('details').showModal();
  $('details').scrollTop=0;
}
$('grid').onclick=e=>{const el=e.target.closest('[data-key]'); if(el)details(el.dataset.key);};
$('lead').onclick=()=>details('main');
$('runs').onclick=e=>{
  const id=e.target.closest('[data-run]')?.dataset.run;
  const r=data.runs.find(r=>idOf(r)===id);
  if(r)details(keyOf(r),id);
};
$('close').onclick=()=>$('details').close();
$('details').onclick=e=>{if(e.target===$('details'))$('details').close();};
$('identity').onclick=e=>{
  if(!e.target.closest('#edit'))return;
  $('rename').hidden=!$('rename').hidden;
  $('alias').value=$('name').textContent;
  $('alias').select();
};
$('rename').onsubmit=e=>{
  e.preventDefault();
  const name=$('alias').value.trim();
  if(!name)return;
  localStorage.setItem('desk.name.'+selected.key,name);
  $('rename').hidden=true;
  render();
};
$('reset').onclick=()=>{
  localStorage.removeItem('desk.name.'+selected.key);
  $('rename').hidden=true;
  render();
};
$('filters').onclick=e=>{
  if(!e.target.dataset.filter || !data)return;
  filter=e.target.dataset.filter;
  for (const b of $('filters').children) b.setAttribute('aria-pressed',String(b===e.target));
  renderGrid();
};
$('search').oninput=()=>{maxRows=10;if(data)renderRows();};
$('more').onclick=()=>{maxRows+=20;renderRows();};
$('project').onchange=()=>{
  project=$('project').value;
  localStorage.setItem('desk.project', project);
  $('search').value=''; maxRows=10;
  $('filters').firstElementChild.click();
  refresh();
};
function connection() {
  const state=!online?'offline':paused?'paused':data?.stale?'stale':'online';
  $('connection').className=state;
  $('connection').textContent=({online:'На связи',paused:'Пауза',stale:'Снимок',offline:'Нет связи'})[state];
  $('pause').innerHTML=icon(paused?'play':'pause');
  $('pause').title=paused?'Продолжить обновление':'Приостановить обновление';
  $('pause').setAttribute('aria-label',$('pause').title);
}
async function refresh() {
  request?.abort();
  const controller=request=new AbortController();
  const timeout=setTimeout(()=>controller.abort(),5000);
  try {
    const res=await fetch('./api/board?project='+encodeURIComponent(project),{signal:controller.signal});
    if(!res.ok)throw Error('HTTP '+res.status);
    const next=await res.json();
    if(controller!==request)return;
    data=next; project=data.selected;
    syncedAt=Date.now(); online=true; $('warning').hidden=!data.stale;
    if(data.stale)$('warning').textContent='Сбор данных приостановлен. Показан последний снимок RethinkDB.';
    render();
  } catch(e) {
    if(controller!==request)return;
    online=false;
    $('warning').textContent='Нет связи с HoloStar или RethinkDB. '+(data?'Показан последний снимок. ':'')+'Проверь локальный сервер и доступ к базам.';
    $('warning').hidden=false;
    if(data)$('project').value=data.selected;
  } finally {
    clearTimeout(timeout);
    if(request===controller){request=null;connection();}
  }
}
$('refresh').onclick=refresh;
$('pause').onclick=()=>{paused=!paused;connection();if(!paused)refresh();};
document.addEventListener('visibilitychange',()=>{if(!document.hidden && !paused)refresh();});
setInterval(()=>{if(!paused && !request && !document.hidden)refresh();},2000);
setInterval(()=>{
  if(!data || paused || !online || document.hidden)return;
  const live=new Map([...data.main,...data.runs].filter(active).map(r=>[idOf(r),r]));
  document.querySelectorAll('[data-timer]').forEach(el=>{
    const r=live.get(el.dataset.timer); if(r)el.textContent=duration(r);
  });
},1000);
refresh();
