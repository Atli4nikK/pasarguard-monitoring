/* Мониторинг: безопасные поля пользователей, без ключей, HWID и клиентских IP. */
'use strict';
const $ = id => document.getElementById(id);
const fmt = value => value == null ? '—' : new Intl.NumberFormat('ru-RU').format(value);
const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const base = new URL('.', location.href);
const endpoint = new URL('../api/v1/admin/monitoring', base);
const embedded = new URLSearchParams(location.search).get('embedded') === '1' && window.parent !== window;
if(embedded) {
  document.documentElement.classList.add('monitor-embedded');
  // Навигация становится вкладками над содержимым; боковое меню оставляет хозяин страницы.
  document.querySelector('.topbar').prepend(document.querySelector('.monitor-tabs'));
  document.querySelector('.monitor-tabs').setAttribute('aria-orientation','horizontal');
  const reportSize = () => window.parent.postMessage({type:'pasarguard-monitoring-size',height:document.querySelector('.monitor-shell').getBoundingClientRect().height},location.origin);
  new ResizeObserver(reportSize).observe(document.querySelector('.monitor-shell'));
}
let snapshot = null, features = [], busy = false, demo = false;
const statuses = {connected:['Подключена',''],connecting:['Подключение','warn'],disconnected:['Отключена','bad'],error:['Ошибка','bad'],disabled:['Выключена','neutral']};

function renderNodes() {
  const query = $('search').value.trim().toLocaleLowerCase('ru');
  const nodes = (snapshot?.nodes || []).filter(node => String(node.name).toLocaleLowerCase('ru').includes(query));
  $('node-list').innerHTML = nodes.map(node => {
    const [label, tone] = statuses[node.status] || ['Статус неизвестен','warn'];
    return `<article class="node-card"><h3>${esc(node.name)}</h3><div class="node-badges"><span class="badge ${tone}">${label}</span><span class="badge neutral version">XRAY ${esc(node.core_version || '—')}</span><span class="badge version">${node.partial ? '≥ ' : ''}${fmt(node.observed_users)} пользователей</span></div><div class="node-meta"><span>PasarGuard Node ${esc(node.node_version || '—')}</span><span>#${esc(node.id)}</span></div></article>`;
  }).join('') || '<p class="muted empty">Ноды не найдены.</p>';
}

function project(point) {
  // Долготы Чукотки за линией перемены дат продолжаем восточнее 180°.
  let [lon,lat] = point;
  if(lon < 0) lon += 360;
  const phi = lat * Math.PI / 180, lambda = (lon - 100) * Math.PI / 180;
  const phi1 = 50 * Math.PI / 180, phi2 = 70 * Math.PI / 180;
  const n = Math.log(Math.cos(phi1)/Math.cos(phi2)) / Math.log(Math.tan(Math.PI/4+phi2/2)/Math.tan(Math.PI/4+phi1/2));
  const f = Math.cos(phi1)*Math.pow(Math.tan(Math.PI/4+phi1/2),n)/n;
  const rho = f / Math.pow(Math.tan(Math.PI/4+phi/2),n);
  // В SVG ось Y направлена вниз: север должен иметь меньшую координату Y.
  return [rho*Math.sin(n*lambda),rho*Math.cos(n*lambda)];
}

function mapColor(weight, enabled) {
  const theme = getComputedStyle(document.documentElement);
  if(!enabled) return theme.getPropertyValue('--map-empty').trim();
  const rgb = name => theme.getPropertyValue(name).trim().slice(1).match(/../g).map(value=>parseInt(value,16));
  const low = rgb('--map-low'), high = rgb('--map-high');
  return `rgb(${low.map((value,index)=>Math.round(value+(high[index]-value)*weight)).join(',')})`;
}

function renderMap() {
  if(!features.length) return;
  const regions = new Map((snapshot?.regions || []).map(row => [row.code,row]));
  const max = Math.max(1,...[...regions.values()].map(row => row.users));
  const allPoints = [];
  features.forEach(feature => {
    const polys = feature.geometry.type === 'Polygon' ? [feature.geometry.coordinates] : feature.geometry.coordinates;
    polys.forEach(poly => poly.forEach(ring => ring.forEach(point => allPoints.push(project(point)))));
  });
  const xs = allPoints.map(p=>p[0]), ys = allPoints.map(p=>p[1]);
  const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys), maxY = Math.max(...ys);
  const scale = Math.min(880/(maxX-minX),430/(maxY-minY));
  const dx = (920-(maxX-minX)*scale)/2, dy = (470-(maxY-minY)*scale)/2;
  const path = ring => ring.map((point,index) => {
    const [x,y] = project(point);
    return `${index ? 'L' : 'M'}${((x-minX)*scale+dx).toFixed(1)},${((y-minY)*scale+dy).toFixed(1)}`;
  }).join('')+'Z';
  $('map').innerHTML = features.map(feature => {
    const row = regions.get(feature.properties.code);
    const weight = row ? Math.sqrt(row.users/max) : 0;
    const color = mapColor(weight, snapshot?.geo_enabled);
    const polys = feature.geometry.type === 'Polygon' ? [feature.geometry.coordinates] : feature.geometry.coordinates;
    const title = `${feature.properties.name}: ${row ? fmt(row.users)+' пользователей · '+fmt(row.ips)+' IP' : (snapshot?.geo_enabled ? 'нет наблюдений' : 'GeoIP не подключена')}`;
    return `<path d="${polys.map(poly=>poly.map(path).join('')).join('')}" fill="${color}" fill-rule="evenodd" tabindex="0"><title>${esc(title)}</title></path>`;
  }).join('');
  $('map-status').textContent = snapshot?.geo_enabled ? 'Наведите на регион, чтобы увидеть статистику' : 'Карта готова. Для окраски регионов подключите локальную базу GeoIP.';
}

function renderWorkspace(data) {
  const s=data.snapshot, nodes=s?.nodes||[], issues=[];
  const age=s?Math.max(0,(Date.now()-Date.parse(s.updated_at))/1000):null;
  if(data.error) issues.push('Сборщик не смог обновить снимок. '+data.error);
  if(age>300) issues.push('Снимок старше пяти минут: текущая ситуация могла измениться.');
  if(s?.partial) issues.push(`Неполное покрытие: опрошено ${fmt(s.users_scanned)} из ${fmt(s.users_total)} пользователей, ошибок ${fmt(s.users_failed)}.`);
  nodes.filter(n=>n.status!=='connected'&&n.status!=='disabled').forEach(n=>issues.push(`${n.name}: ${(statuses[n.status]||['неизвестный статус'])[0]}.`));
  const state=!s?'Ожидаем первый снимок':data.error?'Ошибка сбора':issues.length?'Требует внимания':'Наблюдение работает';
  $('health-banner').className='health-banner'+(data.error?' bad':issues.length||!s?' warn':'');
  $('health-banner').innerHTML=`<div><small>PASARGUARD ${demo?'· ДЕМОНСТРАЦИЯ':''}</small><strong>${state}</strong></div><dl><div><dt>Покрытие сбора</dt><dd>${s?fmt(s.users_scanned)+' / '+fmt(s.users_total):'—'}</dd></div><div><dt>Длительность</dt><dd>${s?fmt(s.scan_seconds)+' с':'—'}</dd></div><div><dt>Проход</dt><dd>${data.collecting?'Выполняется':s?'Завершён':'Ожидание'}</dd></div></dl>`;
  $('problem-count').textContent=issues.length?String(issues.length):s?'В норме':'Нет данных';
  $('problem-count').className='badge'+(issues.length?' warn':' neutral');
  $('problems').innerHTML=issues.length?'<ul class="problem-list">'+issues.map(t=>`<li><span>△</span>${esc(t)}</li>`).join('')+'</ul>':'<p class="muted">'+(s?'По доступным источникам явных проблем не обнаружено.':'Первый проход сбора ещё не завершён.')+'</p>';
  $('overview-nodes').innerHTML=nodes.map(n=>{
    const [label,tone]=statuses[n.status]||['Неизвестно','warn'];
    return `<article class="network-tile ${tone}"><header><b>${esc(n.name)}</b><span class="badge ${tone}">${label}</span></header><strong>${n.partial?'≥ ':''}${fmt(n.observed_users)}<small> пользователей</small></strong><footer>Xray ${esc(n.core_version||'—')}<span>Node ${esc(n.node_version||'—')}</span></footer></article>`;
  }).join('')||'<p class="muted">Ноды появятся после ответа API.</p>';
  const events=data.events||[];
  const timeline=limit=>events.slice(-limit).reverse().map(e=>{
    const text=e.kind==='node'?`${e.name}: ${(statuses[e.before]||['Неизвестно'])[0]} → ${(statuses[e.after]||['Неизвестно'])[0]}`:e.kind==='failed'?'Ошибка сбора статистики':e.kind==='recovered'?'Сбор статистики восстановлен':'Первый снимок получен';
    return `<li><time>${esc(dateLabel(e.time))}</time><i></i><div><b>${esc(text)}</b><small>${e.kind==='node'?'Связь ноды с панелью':'Сборщик мониторинга'}</small></div></li>`;
  }).join('');
  $('overview-events').innerHTML=events.length?'<ol class="event-timeline">'+timeline(8)+'</ol>':'<p class="empty muted">Изменений состояния пока нет.</p>';
  $('journal-events').innerHTML=events.length?'<ol class="event-timeline">'+timeline(100)+'</ol>':'<p class="empty muted">Событий пока нет.</p>';
  const history=data.history||[], known=history.filter(p=>p.users!=null&&Number.isFinite(p.users));
  if(known.length){
    const max=Math.max(1,...known.map(p=>p.users)),start=Date.parse(history[0].time),end=Date.parse(history[history.length-1].time);
    const width=Math.max(1,Math.min(16,550/Math.max(1,history.length)));
    const bars=known.map(p=>`<rect x="${(20+560*(Date.parse(p.time)-start)/Math.max(1,end-start)).toFixed(1)}" y="${(110-90*p.users/max).toFixed(1)}" width="${width.toFixed(1)}" height="${Math.max(1,90*p.users/max).toFixed(1)}" rx="1" class="${p.partial?'partial':''}"><title>${esc(dateLabel(p.time))}: ${p.partial?'≥ ':''}${fmt(p.users)} пользователей</title></rect>`).join('');
    $('history-chart').innerHTML=`<p class="muted">Пользователи с подключениями · максимум ${fmt(max)}</p><svg class="history-bars" viewBox="0 0 600 125" role="img" aria-label="История наблюдавшихся пользователей">${bars}</svg><div class="chart-range"><span>${esc(dateLabel(history[0].time))}</span><span>${esc(dateLabel(history[history.length-1].time))}</span></div><p class="history-note">До 720 завершённых проходов в памяти. Жёлтые столбцы — неполное покрытие; пропуски не означают отсутствие подключений.</p>`;
  }else $('history-chart').innerHTML='<p class="empty muted">История появится после завершённого прохода сбора.</p>';
  const source=(title,value,caption,tone='')=>`<article class="source-card ${tone}"><span class="badge ${tone}">${title}</span><strong>${value}</strong><p>${caption}</p></article>`;
  $('pulse-sources').innerHTML=source('PasarGuard API',!s?'—':data.error?'Ошибка':age>300?'Устарело':'Снимок получен','Состояние последнего прохода',data.error?'bad':age>300?'warn':'')+
    source('Связь с нодами',fmt(nodes.filter(n=>n.status==='connected').length)+' / '+fmt(nodes.length),'Подключённых / всего',nodes.some(n=>!['connected','disabled'].includes(n.status))?'warn':'')+
    source('Наблюдения IP',s?fmt(s.users_scanned)+' / '+fmt(s.users_total):'—','Опрошенных пользователей / всего',s?.partial?'warn':'')+
    source('GeoIP',s?.geo_enabled?'Подключена':'Нет базы','Локальная география по IP',s?.geo_enabled?'':'neutral');
  $('pulse-details').innerHTML=`<dl class="diagnostic-facts"><div><dt>Ошибки опроса пользователей</dt><dd>${fmt(s?.users_failed)}</dd></div><div><dt>Недоступные ноды в ответах</dt><dd>${fmt(s?.nodes_unavailable)}</dd></div><div><dt>Лимит сбора достигнут</dt><dd>${s?s.truncated?'Да':'Нет':'—'}</dd></div><div><dt>Сведения об устройствах и клиентах</dt><dd>${fmt(s?.metadata_loaded)} / ${fmt(s?.users?.length)}</dd></div><div><dt>Ошибки метаданных</dt><dd>${fmt(s?.metadata_failed)}</dd></div></dl>`;
}

function render(data) {
  snapshot = data.snapshot;
  renderWorkspace(data);
  const warnings = [];
  if(demo) warnings.push('Демонстрационные данные — это пример интерфейса.');
  if(data.error) warnings.push(data.error + '. Последний успешный снимок сохранён.');
  if(!snapshot) warnings.push(data.collecting ? 'Идёт первый сбор. Данные появятся после завершения прохода по пользователям.' : 'Снимок ещё не получен.');
  if(snapshot?.partial) warnings.push('Неполные данные: часть пользователей или нод не опрошена. Счётчики показывают только обнаруженные подключения.');
  const age = snapshot ? Math.max(0,(Date.now()-Date.parse(snapshot.updated_at))/1000) : 0;
  if(age>300) warnings.push('Последний снимок старше пяти минут.');
  $('notice').hidden = !warnings.length;
  $('notice').textContent = warnings.join(' ');
  const state = demo ? 'Демонстрация' : data.error ? 'Ошибка сбора' : data.collecting ? 'Сбор данных' : age>300 ? 'Данные устарели' : 'Данные обновлены';
  $('live').textContent = state;
  $('live').className = 'badge'+((data.error || snapshot?.partial || age>300 || demo) ? ' warn':'');
  if(!snapshot) return;
  $('geo-attribution').hidden = snapshot.geo_provider !== 'dbip';
  $('user-geo-attribution').hidden = snapshot.geo_provider !== 'dbip';
  $('updated').textContent = 'Снимок: '+new Date(snapshot.updated_at).toLocaleString('ru-RU')+' · сбор '+fmt(snapshot.scan_seconds)+' с';
  $('users').textContent = (snapshot.partial && snapshot.observed_users != null ? '≥ ':'')+fmt(snapshot.observed_users);
  $('ips').textContent = (snapshot.partial && snapshot.observed_ips != null ? '≥ ':'')+fmt(snapshot.observed_ips);
  $('nodes-count').textContent = fmt(snapshot.nodes.filter(node=>node.status==='connected').length)+' / '+fmt(snapshot.nodes.length);
  $('regions-count').textContent = fmt(snapshot.regions.filter(row=>row.code.startsWith('RU-')).length);
  const max = Math.max(1,...snapshot.regions.map(row=>row.users));
  $('regions').innerHTML = snapshot.regions.map(row=>`<div class="region-row"><div><b title="${esc(row.name)}">${esc(row.name)}</b><div class="bar${row.code.startsWith('RU-')?'':' unknown'}" data-width="${(row.users/max*100).toFixed(1)}"></div></div><span>${fmt(row.users)}</span><span>${fmt(row.ips)}</span></div>`).join('') || '<p class="muted empty">Подключения не обнаружены.</p>';
  // SVG-атрибуты не требуют inline CSS; ширину полос задаём через CSSOM.
  document.querySelectorAll('[data-width]').forEach(bar=>{bar.style.width=bar.dataset.width+'%';});
  $('coverage').textContent = `Опрошено пользователей: ${fmt(snapshot.users_scanned)} из ${fmt(snapshot.users_total)}. Ошибок: ${fmt(snapshot.users_failed)}. ${snapshot.truncated?'Достигнут лимит сбора. ':''}${snapshot.geo_enabled?'':'Локальная GeoIP-база не подключена. '}География приблизительная. Один аккаунт может учитываться в нескольких регионах; сумма регионов не равна общему числу пользователей.`;
  renderNodes();
  renderUsers();
  renderMap();
}

async function refresh() {
  if(busy) return;
  busy = true;
  $('refresh').disabled = true;
  try {
    const response = await fetch(endpoint,{credentials:'same-origin',cache:'no-store',signal:AbortSignal.timeout(15000)});
    const data = await response.json();
    if(!response.ok) throw new Error(data.error?.message || 'Нет доступа к мониторингу ('+response.status+')');
    demo = data.demo === true;
    render(data);
  } catch(error) {
    $('notice').hidden = false;
    $('notice').textContent = error.message || 'Не удалось загрузить мониторинг';
    $('live').textContent = 'Нет связи';
    $('live').className = 'badge bad';
  } finally {
    busy = false;
    $('refresh').disabled = false;
  }
}

async function loadMap() {
  try {
    const response = await fetch(new URL('assets/regions.geojson',base),{credentials:'same-origin'});
    if(!response.ok) throw new Error('map');
    features = (await response.json()).features;
    renderMap();
  } catch { $('map-status').textContent = 'Карта недоступна. Региональная таблица продолжает работать.'; }
}

let userPage = 0, selectedUser = null, detailController = null;
let userSortKey = 'online', userSortDirection = 'desc';
const userPageSize = 30;
const dateLabel = value => {
  if(!value) return 'Нет данных';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? 'Нет данных' : date.toLocaleString('ru-RU');
};
const cityLabel = city => [...new Set([city.city || 'Город не определён',city.region,city.country].filter(Boolean))].join(', ');
const appLabel = app => app.name+(app.version ? ' '+app.version:'');
function trafficLabel(value) {
  if(value == null || !Number.isFinite(Number(value))) return '—';
  return new Intl.NumberFormat('ru-RU',{maximumFractionDigits:1}).format(Number(value)/1024**3)+' ГБ';
}
function fillFilter(id, values, placeholder, pending=false) {
  const select = $(id), previous = select.value;
  const options = [...new Set(values)].sort((a,b)=>a.localeCompare(b,'ru'));
  select.innerHTML = `<option value="">${placeholder}</option>`+options.map(value=>`<option value="${esc(value)}">${esc(value)}</option>`).join('')+(pending?'<option value="__pending">Не загружены</option>':'');
  if([...select.options].some(option=>option.value===previous)) select.value = previous;
}
const userCollator = new Intl.Collator('ru',{numeric:true,sensitivity:'base'});
const userSortLabels = {username:'Пользователь',online:'Подключения',ips:'Число IP',cities:'Город',devices:'Число устройств',os:'ОС',apps:'VPN-клиент',activity:'Последняя активность',traffic:'Трафик'};
function userSortValue(row, key) {
  switch(key) {
    case 'username': return row.username || null;
    case 'online': return row.online == null ? null : Number(row.online);
    case 'ips': return row.ips_count;
    case 'devices': return row.devices_count;
    case 'activity': return row.online_at ? Date.parse(row.online_at) : null;
    case 'traffic': return row.used_traffic;
    case 'cities': return row.cities.map(city=>city.city ? cityLabel(city) : '').filter(Boolean).sort(userCollator.compare)[0] || null;
    case 'os': return (row.oses || []).filter(os=>os!=='Не определена').slice().sort(userCollator.compare).join(', ') || null;
    case 'apps': return (row.apps || []).filter(app=>app!=='Неизвестный клиент').slice().sort(userCollator.compare).join(', ') || null;
    default: return null;
  }
}
function compareUserValues(a,b) {
  const missing = value => value == null || value === '' || typeof value === 'number' && !Number.isFinite(value);
  // Отсутствующие сведения всегда внизу, независимо от направления.
  if(missing(a) || missing(b)) return Number(missing(a))-Number(missing(b));
  const result = typeof a==='number' && typeof b==='number' ? a-b : userCollator.compare(String(a),String(b));
  return result*(userSortDirection==='desc'?-1:1);
}
function compareUsers(a,b) {
  return compareUserValues(userSortValue(a,userSortKey),userSortValue(b,userSortKey)) ||
    (userSortKey==='online' ? compareUserValues(a.ips_count,b.ips_count):0) ||
    userCollator.compare(String(a.username || ''),String(b.username || '')) || a.id-b.id;
}
function setUserSort(key,direction) {
  if(!Object.hasOwn(userSortLabels,key) || !['asc','desc'].includes(direction)) return;
  userSortKey = key;
  userSortDirection = direction;
  userPage = 0;
  renderUsers();
}
function renderUsers() {
  const users = snapshot?.users || [];
  fillFilter('user-city',users.flatMap(row=>row.cities.map(cityLabel)),'Все города');
  fillFilter('user-os',users.flatMap(row=>row.oses || []),'Все ОС',true);
  fillFilter('user-app',users.flatMap(row=>row.apps || []),'Все клиенты',true);
  const search = $('user-search').value.trim().toLocaleLowerCase('ru');
  const state = $('user-state').value, city = $('user-city').value, os = $('user-os').value, app = $('user-app').value;
  const filtered = users.filter(row=>{
    if(search && !`${row.username} ${row.id}`.toLocaleLowerCase('ru').includes(search)) return false;
    if(state==='online' && row.online!==true || state==='offline' && row.online!==false || state==='unknown' && row.online!==null) return false;
    if(city && !row.cities.some(value=>cityLabel(value)===city)) return false;
    if(os && (os==='__pending' ? !!row.metadata_updated_at : !(row.oses || []).includes(os))) return false;
    if(app && (app==='__pending' ? !!row.metadata_updated_at : !(row.apps || []).includes(app))) return false;
    return true;
  });
  filtered.sort(compareUsers);
  $('user-sort').value = `${userSortKey}:${userSortDirection}`;
  document.querySelectorAll('[data-sort]').forEach(button=>{
    const active = button.dataset.sort===userSortKey;
    button.closest('th').setAttribute('aria-sort',active?(userSortDirection==='asc'?'ascending':'descending'):'none');
    button.querySelector('span').textContent = active?(userSortDirection==='asc'?'↑':'↓'):'↕';
  });
  userPage = Math.max(0,Math.min(userPage,Math.ceil(filtered.length/userPageSize)-1));
  const page = filtered.slice(userPage*userPageSize,(userPage+1)*userPageSize);
  $('user-rows').innerHTML = page.map(row=>{
    const status = row.online===true ? 'Есть подключения' : row.online===false ? 'Не обнаружены' : 'Нет данных';
    const cities = row.cities.map(cityLabel).join('; ') || 'Нет данных';
    const oses = row.metadata_updated_at ? (row.oses || []).join(', ') || 'Нет записей' : 'Не загружены';
    const apps = row.metadata_updated_at ? (row.apps || []).join(', ') || 'Нет записей' : 'Не загружены';
    return `<tr><td data-label="Пользователь"><button class="user-link" type="button" data-user-id="${row.id}" aria-expanded="${selectedUser===row.id}" aria-controls="user-detail">${esc(row.username || '#'+row.id)}</button><small>#${row.id} · ${esc({active:'Активен',expired:'Истёк',limited:'Лимит',disabled:'Отключён',on_hold:'Ожидание'}[row.status] || row.status)}</small></td><td data-label="Подключения"><span class="${row.online===true?'user-online':''}">${status}${row.connections_partial?' ≈':''}</span><small>${fmt(row.ips_count)} IP</small></td><td data-label="Города ≈">${esc(cities)}</td><td data-label="Устройства / ОС">${esc(oses)}<small>Устройств: ${fmt(row.devices_count)}${row.metadata_errors?.length?' · есть ошибки':''}</small></td><td data-label="VPN-клиенты">${esc(apps)}</td><td data-label="Активность">${esc(dateLabel(row.online_at))}</td><td data-label="Трафик">${trafficLabel(row.used_traffic)}<small>${row.data_limit ? 'из '+trafficLabel(row.data_limit) : 'без лимита'}</small></td></tr>`;
  }).join('') || '<tr><td colspan="7" class="empty">Пользователи не найдены.</td></tr>';
  $('user-result-count').textContent = filtered.length ? `${userPage*userPageSize+1}–${Math.min((userPage+1)*userPageSize,filtered.length)} из ${fmt(filtered.length)}` : 'Нет результатов';
  $('users-prev').disabled = userPage===0;
  $('users-next').disabled = (userPage+1)*userPageSize>=filtered.length;
  $('user-coverage').textContent = users.length ? `В снимке: ${fmt(users.length)} пользователей. Сведения об устройствах и клиентах: ${fmt(snapshot.metadata_loaded || 0)} / ${fmt(users.length)}. Они загружаются постепенно и при открытии карточки. Фильтры ОС/клиента учитывают только уже загруженные сведения.` : 'Список появится после завершения сбора.';
}
function closeUser() {
  selectedUser = null;
  detailController?.abort();
  $('user-detail').hidden = true;
  renderUsers();
}
async function openUser(userId) {
  detailController?.abort();
  const controller = new AbortController();
  detailController = controller;
  selectedUser = userId;
  const card = $('user-detail');
  card.hidden = false;
  card.innerHTML = '<div class="user-detail-head"><h2>Карточка пользователя</h2><button type="button" data-user-close>Закрыть ×</button></div><p class="muted">Загружаем устройства и VPN-клиенты…</p>';
  card.focus();
  const timeout = setTimeout(()=>controller.abort(),45000);
  try {
    const response = await fetch(new URL(`../api/v1/admin/monitoring/users/${userId}`,base),{credentials:'same-origin',cache:'no-store',signal:controller.signal});
    const data = await response.json();
    if(!response.ok) throw new Error(data.error?.message || 'Карточка недоступна');
    if(selectedUser!==userId) return;
    const user = data.user;
    const devices = data.devices.map(device=>`<article class="user-device"><b>${esc(device.model || device.type)}</b><p>${esc([device.type,device.os,device.os_version].filter(Boolean).join(' · '))}</p><small>Последнее использование: ${esc(dateLabel(device.last_seen))}</small><p>Клиенты по совпадению HWID: ${esc(device.apps.map(appLabel).join(', ') || 'Нет данных')}</p></article>`).join('') || '<p class="muted">Записей об устройствах нет. Клиент мог не передать HWID или метаданные.</p>';
    const apps = data.apps.map(app=>`<li><b>${esc(appLabel(app))}</b><span>${esc(dateLabel(app.last_seen))}</span></li>`).join('') || '<li>Записей о клиентах нет.</li>';
    const nodes = user.nodes.map(id=>(snapshot.nodes || []).find(node=>String(node.id)===id)?.name || '#'+id).join(', ');
    card.innerHTML = `<div class="user-detail-head"><div><h2>${esc(user.username || '#'+user.id)}</h2><small>Сведения обновлены: ${esc(dateLabel(data.updated_at))}</small></div><button type="button" data-user-close>Закрыть ×</button></div>${data.errors.length?`<p class="notice">${esc(data.errors.join('. '))}</p>`:''}<div class="user-detail-summary"><div><b>Города VPN-подключений ≈</b><p>${esc(user.cities.map(cityLabel).join('; ') || 'Нет данных в этом проходе')}</p></div><div><b>Ноды в этом проходе</b><p>${esc(nodes || 'Нет подключений')}</p></div><div><b>Последняя активность</b><p>${esc(dateLabel(user.online_at))}</p></div><div><b>Срок подписки</b><p>${user.expire ? esc(dateLabel(typeof user.expire==='number'?user.expire*1000:user.expire)) : 'Без ограничения'}</p></div></div><h3>Устройства</h3><div class="user-devices">${devices}</div>${data.devices_truncated?'<p class="user-note">Показаны первые 100 устройств.</p>':''}<h3>Наблюдавшиеся VPN-клиенты</h3><ul class="user-apps">${apps}</ul><p class="user-note">Источник клиентов: последние ${fmt(data.updates_loaded)} обновлений подписки из ${fmt(data.updates_total)}. Это наблюдения клиента при получении подписки, а не список установленных программ. Город VPN-подключения не привязан к устройству. Сведения устройства переданы самим клиентом.</p>`;
    await refresh();
  } catch(error) {
    if(selectedUser!==userId) return;
    card.innerHTML = `<div class="user-detail-head"><h2>Карточка пользователя</h2><button type="button" data-user-close>Закрыть ×</button></div><p class="muted">${esc(error.name==='AbortError'?'Запрос занял слишком много времени. Откройте карточку повторно.':error.message)}</p>`;
  } finally { clearTimeout(timeout); }
}
for(const id of ['user-search','user-state','user-city','user-os','user-app']) {
  $(id).addEventListener(id==='user-search'?'input':'change',()=>{userPage=0;renderUsers();});
}
$('users-prev').addEventListener('click',()=>{userPage--;renderUsers();});
$('users-next').addEventListener('click',()=>{userPage++;renderUsers();});
$('user-sort').innerHTML = Object.entries(userSortLabels).flatMap(([key,label])=>['asc','desc'].map(direction=>`<option value="${key}:${direction}">${label} ${direction==='asc'?'↑':'↓'}</option>`)).join('');
$('user-sort').value = `${userSortKey}:${userSortDirection}`;
$('user-sort').addEventListener('change',()=>setUserSort(...$('user-sort').value.split(':')));
$('panel-users').addEventListener('click',event=>{
  const sort = event.target.closest('[data-sort]');
  if(sort) {
    const key = sort.dataset.sort;
    const direction = key===userSortKey ? (userSortDirection==='asc'?'desc':'asc') : (['online','devices','activity','traffic'].includes(key)?'desc':'asc');
    setUserSort(key,direction);
    return;
  }
  const button = event.target.closest('[data-user-id]');
  if(button) openUser(Number(button.dataset.userId));
  if(event.target.closest('[data-user-close]')) closeUser();
});
$('user-detail').addEventListener('keydown',event=>{if(event.key==='Escape') closeUser();});

const tabs = [...document.querySelectorAll('[data-tab]')];
function activateTab(name) {
  const selected = tabs.some(tab=>tab.dataset.tab===name) ? name : 'overview';
  $('page-title').textContent = {overview:'Сводка',nodes:'Ноды',geography:'География',users:'Люди',pulse:'Пульс',journal:'Журнал'}[selected];
  tabs.forEach(tab=>{
    const active = tab.dataset.tab===selected;
    tab.setAttribute('aria-selected',String(active));
    tab.tabIndex = active ? 0 : -1;
    $(tab.getAttribute('aria-controls')).hidden = !active;
  });
}
function chooseTab(tab) {
  if(location.hash !== '#'+tab.dataset.tab) history.pushState(null,'','#'+tab.dataset.tab);
  activateTab(tab.dataset.tab);
}
tabs.forEach((tab,index)=>{
  tab.addEventListener('click',()=>chooseTab(tab));
  tab.addEventListener('keydown',event=>{
    const offset = {ArrowDown:1,ArrowUp:-1,ArrowRight:1,ArrowLeft:-1,Home:-index,End:tabs.length-1-index}[event.key];
    if(offset===undefined) return;
    event.preventDefault();
    const next = tabs[(index+offset+tabs.length)%tabs.length];
    next.focus();
    chooseTab(next);
  });
});
window.addEventListener('hashchange',()=>activateTab(location.hash.slice(1)));
window.addEventListener('popstate',()=>activateTab(location.hash.slice(1)));
activateTab(location.hash.slice(1));
$('search').addEventListener('input',renderNodes);
$('refresh').addEventListener('click',refresh);
refresh();
loadMap();
setInterval(()=>{if(!document.hidden) refresh();},15000);
