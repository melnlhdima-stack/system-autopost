'use strict';
const $=id=>document.getElementById(id), labels={prom:'Prom.ua',olx:'OLX',rozetka:'ROZETKA',epicentr:'Епіцентр',kasta:'Kasta'};
const state={orderTab:'all',visible:{orders:40,chats:40},seen:{orders:{},chats:{}},extraOrders:{},snapshotController:null,poll:null,view:'orders',accounts:[],rows:{orders:[],chats:[]},reports:{orders:{},chats:{}},next:{},csrf:'',selected:null,request:0,chatRequest:0,loaded:{},loading:false,sending:false,checks:{},checking:false};
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const key=a=>a.channel+':'+a.id;
const endpoint=(a,part)=>'/crm/api/'+a.channel+'/'+a.id+'/'+part;
const dateFormatter=new Intl.DateTimeFormat('uk-UA',{dateStyle:'short',timeStyle:'short',timeZone:'Europe/Kyiv'});const moneyFormatter=new Intl.NumberFormat('uk-UA',{style:'currency',currency:'UAH'});const numberFormatter=new Intl.NumberFormat('uk-UA');
const date=v=>{if(!v)return '—';const d=new Date(v);return isNaN(d)?String(v).slice(0,22):dateFormatter.format(d)};
const money=v=>v==null?'—':moneyFormatter.format(Number(v));
const initials=name=>String(name||'').trim().split(/\s+/).slice(0,2).map(p=>p[0]||'').join('').toUpperCase();
const badge=a=>'<span class="tag '+esc(a.channel)+'">'+esc(labels[a.channel])+'</span>';
async function api(url,opts={}){const r=await fetch(url,{...opts,credentials:'same-origin',cache:'no-store'});let d;try{d=await r.json()}catch{throw Error('Сервер не повернув дані CRM')};if(!r.ok)throw Error(d.error||'Помилка API');return d}
function note(v){$('notice').hidden=!v;$('notice').textContent=v||''}
function selectedAccounts(){const k=$('storeFilter').value;return state.accounts.filter(a=>a.active&&(!k||key(a)===k))}
function renderStores(){
 $('storeCount').textContent=state.accounts.filter(a=>a.active).length;
 $('checkAll').disabled=state.checking;
 $('checkAll').textContent=state.checking?'Перевіряю…':'Перевірити всі';
 const checkRow=(title,r)=>'<div class="check-row"><strong>'+esc(title)+'</strong><span class="tag '+(r?.ok===true?'status-green':r?.ok===false?'status-red':'status-yellow')+'">'+esc(r?.ok===true?'Підключено':r?.ok===false?'Помилка':'Не перевірено / недоступно')+'</span><small>'+esc(r?.message||'Натисніть «Перевірити»')+'</small></div>';
 $('storeList').innerHTML=state.accounts.map(a=>{const k=key(a),c=state.checks[k]||{};const link=a.channel==='prom'?'<a class="store-link" href="/prom/stores">Налаштування токена Prom</a>':a.channel==='olx'?'<a class="store-link" href="/operations/accounts">Повторна авторизація OLX</a>':a.channel==='kasta'?'<a class="store-link" href="/kasta">Налаштування API Kasta</a>':a.channel==='epicentr'||a.channel==='rozetka'?'<a class="store-link" target="_blank" rel="noopener" href="https://dashboard.render.com/web/srv-dc5lpksipgvc73crmi20/env">Налаштування API в Render</a>':'';
 return '<article class="store-row"><div>'+badge(a)+'<b>'+esc(a.name)+'</b></div><span class="tag '+(a.active?'status-blue':'status-yellow')+'">'+esc(a.state||'Не налаштовано')+'</span>'+ (c.busy?'<p class="muted">Перевірка API…</p>':checkRow('Замовлення',c.orders)+checkRow('Чати',c.chats))+ (c.checked_at?'<small class="muted">Перевірено '+esc(date(c.checked_at))+'</small>':'')+'<div class="store-controls">'+ (a.active?'<button type="button" data-check="'+esc(k)+'" '+(state.checking||c.busy?'disabled':'')+'>Перевірити</button>':'')+link+'</div></article>'}).join('')||'<div class="empty">Немає підключень</div>'
}
async function checkStore(a){const k=key(a);state.checks[k]={busy:true};renderStores();try{state.checks[k]=await api(endpoint(a,'check'),{method:'POST',body:new URLSearchParams({csrf:state.csrf})})}catch(e){state.checks[k]={orders:{ok:false,message:e.message},chats:{ok:false,message:e.message},checked_at:new Date().toISOString()}}renderStores()}
async function checkAll(){if(state.checking)return;state.checking=true;renderStores();try{const d=await api('/crm/api/accounts');state.accounts=d.accounts;state.csrf=d.csrf;const selected=$('storeFilter').value;$('storeFilter').innerHTML='<option value="">Усі магазини</option>'+state.accounts.map(a=>'<option value="'+esc(key(a))+'" '+(!a.active?'disabled':'')+'>'+esc(labels[a.channel]+' · '+a.name)+'</option>').join('');if(state.accounts.some(a=>key(a)===selected&&a.active))$('storeFilter').value=selected;let i=0;const accounts=state.accounts.filter(a=>a.active);const worker=async()=>{while(i<accounts.length)await checkStore(accounts[i++])};await Promise.all([worker(),worker()]);}catch(e){note(e.message)}finally{state.checking=false;renderStores()}}
$('checkAll').onclick=checkAll;
$('storeList').onclick=e=>{const b=e.target.closest('[data-check]');if(!b)return;const a=state.accounts.find(a=>key(a)===b.dataset.check);if(a&&!state.checking)checkStore(a)};
const searchable=new WeakMap();function searchText(x){let v=searchable.get(x);if(v===undefined){v=JSON.stringify(x).toLowerCase();searchable.set(x,v)}return v}
const dataView=()=>state.view==='overview'?'orders':state.view;
const orderGroups={all:'Усі',new:'Нові',active:'В роботі',shipped:'Відправлено',done:'Виконано',canceled:'Скасовано / повернення'};
function orderGroup(x){const v=String((x.status_code||'')+' '+(x.status||'')).toLowerCase();if(/cancel|reject|return|declin|скас|відмов|повер|отмен|отказ|возврат/.test(v))return 'canceled';if(/complet|done|deliver|викон|заверш|отрим|выполн|доставлен|получен/.test(v))return 'done';if(/ship|sent|відправ|отправ|транзит/.test(v))return 'shipped';if(/new|нов|pending|очіку|ожида|wait/.test(v))return 'new';if(/accept|process|work|прийн|принят|оброб|обработ|комплект/.test(v))return 'active';return 'other'}
function filter(rows){let q=$('search').value.toLowerCase().trim(),s=$('storeFilter').value,st=$('status').value;return rows.filter(x=>(!s||key(x.account)===s)&&(!st||dataView()!=='orders'||x.status===st)&&(!q||searchText(x).includes(q)))}
function refreshStatus(){const prev=$('status').value;const vals=[...new Set(state.rows.orders.map(x=>x.status).filter(Boolean))].sort();$('status').innerHTML='<option value="">Усі статуси</option>'+vals.map(s=>'<option>'+esc(s)+'</option>').join('');if(vals.includes(prev))$('status').value=prev}
const channelColors={prom:'#7565e8',olx:'#24ad9b',rozetka:'#74bd70',epicentr:'#e99c33',kasta:'#d55c9b'};
const statusColor=(v)=>{v=String(v||'').toLowerCase();if(/скас|відмов|повер|cancel|reject|return|declin/.test(v))return ['status-red','#e17a83'];if(/викон|заверш|отрим|достав|complete|deliver|done/.test(v))return ['status-green','#29b78d'];if(/нов|очіку|pending|new|wait/.test(v))return ['status-yellow','#e3ad4e'];if(/прийн|відправ|оброб|work|process|ship|accept/.test(v))return ['status-blue','#7067e6'];return ['','#9ba6bb']};
const dayFormatter=new Intl.DateTimeFormat('sv-SE',{timeZone:'Europe/Kyiv',year:'numeric',month:'2-digit',day:'2-digit'});const dayKey=d=>dayFormatter.format(d);
const number=v=>numberFormatter.format(v);
function renderAnalytics(rows){
 const known=rows.filter(r=>r.amount!==null&&r.amount!==undefined&&r.amount!==''&&Number.isFinite(Number(r.amount)));
 const loaded=state.loaded.orders||state.rows.orders.length>0;
 $('orderCount').textContent=loaded?number(rows.length):'—';
 $('orderTotal').textContent=known.length?money(known.reduce((a,r)=>a+Number(r.amount),0)):'—';
 $('amountHint').textContent=known.length<rows.length?known.length+' із '+rows.length+' сум доступно':'Не є чистим прибутком';
 if(matchMedia('(max-width:560px)').matches&&!$('analytics').classList.contains('mobile-expanded'))return;
 const counts={prom:0,olx:0,rozetka:0,epicentr:0,kasta:0}; rows.forEach(r=>{if(Object.hasOwn(counts,r.account.channel))counts[r.account.channel]++});
 const total=Object.values(counts).reduce((a,b)=>a+b,0);
 let stop=0;const colors=Object.keys(counts).map(k=>{let start=stop;stop+=total?counts[k]/total*100:0;return channelColors[k]+' '+start+'% '+stop+'%'});
 $('channelDonut').style.background=total?'conic-gradient('+colors.join(',')+')':'#e9edf4';
 $('donutCount').textContent=loaded?number(total):'—';
 $('channelLegend').innerHTML=Object.keys(counts).map(k=>'<div class="legend-row"><i class="legend-dot" style="background:'+channelColors[k]+'"></i><span>'+labels[k]+'</span><b>'+(loaded?number(counts[k]):'—')+'</b></div>').join('');
 const now=new Date(),days=Array.from({length:7},(_,i)=>{const d=new Date(now.getTime()-(6-i)*86400000);return {key:dayKey(d),label:d.toLocaleDateString('uk-UA',{timeZone:'Europe/Kyiv',day:'2-digit',month:'2-digit'}),count:0}});
 const byDay=new Map(days.map(d=>[d.key,d]));rows.forEach(r=>{if(!r.date)return;const d=new Date(r.date);if(!isNaN(d)){const day=byDay.get(dayKey(d));if(day)day.count++}});
 const max=Math.max(1,...days.map(d=>d.count));
 $('trend').innerHTML=loaded?days.map(d=>'<div class="trend-day" title="'+esc(d.label)+': '+d.count+'"><div class="bar-space"><div class="bar" style="height:'+((d.count/max)*88)+'%"><span class="bar-label">'+d.count+'</span></div></div><small>'+esc(d.label)+'</small></div>').join(''):'<div class="chart-empty">Дані ще завантажуються</div>';
 const statuses=new Map();rows.forEach(r=>{const k=r.status||'Невідомий';statuses.set(k,(statuses.get(k)||0)+1)});let top=[...statuses].sort((a,b)=>b[1]-a[1]);if(top.length>5){top=[...top.slice(0,4),['Інші',top.slice(4).reduce((a,r)=>a+r[1],0)]]}
 $('statusChart').innerHTML=top.map(([name,n])=>'<div class="status-line"><span title="'+esc(name)+'">'+esc(name)+'</span><b>'+number(n)+'</b><div class="status-track"><i style="width:'+(100*n/rows.length)+'%;background:'+statusColor(name)[1]+'"></i></div></div>').join('')||'<div class="chart-empty">'+(loaded?'Немає замовлень за фільтрами':'Дані ще завантажуються')+'</div>';
}
function registryRows(rows){const from=$('dateFrom').value,to=$('dateTo').value;return rows.filter(x=>{if(!from&&!to)return true;const dt=new Date(x.date);if(isNaN(dt))return false;const d=dayKey(dt);return (!from||d>=from)&&(!to||d<=to)})}
function render(){const orders=state.rows.orders,chats=state.rows.chats,v=state.view;
const chatLoaded=state.loaded.chats||chats.length>0,unread=chats.reduce((n,x)=>n+(Number.isFinite(x.unread)?x.unread:0),0);
$('chatCount').textContent=chatLoaded?number(chats.length):'—';$('chatHint').textContent=chatLoaded?(unread?number(unread)+' непрочитаних (з доступних даних)':'Завантажені переписки'):'Відкрийте повідомлення';$('navUnread').hidden=!unread;$('navUnread').textContent=number(unread);$('inboxCount').textContent=chatLoaded?number(filter(chats).length):'—';
$('stats').hidden=v!=='overview';$('analytics').hidden=v!=='overview';$('analyticsToggle').hidden=v!=='overview';$('statusLabel').hidden=dataView()!=='orders';$('orders').hidden=v!=='orders';$('chats').hidden=v!=='chats';$('stores').hidden=v!=='stores';$('toolbar').hidden=v==='stores';$('storeFilter').disabled=v==='stores';$('search').disabled=v==='stores';$('title').textContent={overview:'Огляд продажів',orders:'Замовлення',chats:'Повідомлення',stores:'Магазини'}[v];$('crumb').textContent={overview:'Аналітика',orders:'Реєстр',chats:'Вхідні',stores:'Підключення'}[v];$('subtitle').textContent={overview:'Показники та динаміка продажів.',orders:'Обробка замовлень усіх каналів продажів.',chats:'Переписки з клієнтами різних маркетплейсів.',stores:'Підключені акаунти та стан інтеграцій.'}[v];$('syncLabel').textContent=state.loading?'Синхронізація…':state.loaded[dataView()]?'Оновлено '+(state.lastSync?date(state.lastSync):''):v==='stores'?'Дані AutoPost':'Очікування даних';
const newCount=orders.filter(x=>orderGroup(x)==='new').length;$('navNew').textContent=number(newCount);$('navNew').hidden=!newCount;
if(v==='overview')renderAnalytics(filter(orders));
if(v==='orders'){const base=registryRows(filter(orders));$('orderTabs').innerHTML=Object.entries(orderGroups).map(([k,label])=>'<button type="button" data-group="'+k+'" class="'+(state.orderTab===k?'selected':'')+'">'+esc(label)+' <b>'+number(k==='all'?base.length:base.filter(x=>orderGroup(x)===k).length)+'</b></button>').join('');const rows=base.filter(x=>state.orderTab==='all'||orderGroup(x)===state.orderTab).sort((a,b)=>String(b.date).localeCompare(String(a.date)));$('visibleOrders').textContent=number(rows.length)+' записів';$('showMoreOrders').hidden=rows.length<=state.visible.orders;$('orderRows').innerHTML=rows.slice(0,state.visible.orders).map(x=>'<tr tabindex="0" data-key="'+esc(x.uid)+'"><td>№ '+esc(x.number||x.id)+'</td><td>'+badge(x.account)+'<div>'+esc(x.account.name)+'</div></td><td>'+esc(x.client||'—')+'<div class="muted">'+esc(x.phone)+'</div><div class="muted">'+esc([x.carrier,x.city,x.branch].filter(Boolean).join(' · ')||x.delivery||'')+'</div><div class="muted">'+esc(x.ttn?'ТТН '+x.ttn:'')+'</div></td><td>'+productSummary(x)+'</td><td>'+esc(money(x.amount))+'</td><td><span class="tag '+statusColor(x.status)[0]+'">'+esc(x.status||'—')+'</span></td><td>'+esc(date(x.date))+'</td></tr>').join('');$('orderEmpty').hidden=!!rows.length;$('orderEmpty').textContent=state.loading?'Завантажуємо замовлення…':'У завантажених даних немає замовлень за цими фільтрами.';$('pagination').innerHTML=selectedAccounts().filter(a=>state.next[key(a)]).map(a=>'<button data-more="'+esc(key(a))+'">Ще: '+esc(a.name)+'</button>').join('')}
if(v==='chats'){const active=chats.find(x=>x.uid===state.selected?.uid);if(active&&active.name_known){state.selected.label=active.label;state.selected.name_known=true;$('conversationTitle').textContent=active.label;$('conversationAvatar').textContent=initials(active.label)}const shown=filter(chats).sort((a,b)=>String(b.date).localeCompare(String(a.date)));$('showMoreChats').hidden=shown.length<=state.visible.chats;$('chatList').innerHTML=shown.slice(0,state.visible.chats).map(x=>'<button data-chat="'+esc(x.uid)+'" class="chat-item '+(state.selected?.uid===x.uid?'selected':'')+'">'+ '<span class="thread-avatar">'+esc(x.name_known?initials(x.label):'•')+'</span><span class="thread-content"><strong>'+esc(x.label)+'</strong>'+badge(x.account)+' <span class="muted">'+esc(x.account.name)+'</span><p>'+esc(x.preview||date(x.date))+'</p></span>'+(x.unread>0?'<span class="tag">Нових: '+esc(x.unread)+'</span>':'')+'</button>').join('')||'<div class="empty">'+(state.loading?'Завантажуємо діалоги…':'Діалогів не знайдено')+'</div>'}
const reports=state.reports[dataView()]||{};$('connectionReports').innerHTML=Object.entries(reports).filter(([k])=>!$('storeFilter').value||$('storeFilter').value===k).map(([k,r])=>'<span class="report '+(r.error||r.limitation||r.stale&&!r.pending?'warn':'')+'" title="'+esc(r.error||r.limitation||(r.updated_at?'Оновлено '+date(r.updated_at):''))+'">'+esc(r.name)+': '+esc(r.error?r.error:r.limitation?'Обмежений доступ':r.pending?'Оновлюється…':r.stale?'Збережені дані ('+r.count+')':r.count+' отримано')+'</span>').join('');$('progress').hidden=!state.loading}
async function loadStore(a,v,run,cursor){const k=key(a);try{const d=await api(endpoint(a,v==='chats'?'threads':'orders')+(cursor?'?cursor='+encodeURIComponent(cursor):''));if(run!==state.request)return;const oldNames=new Map(state.rows.chats.filter(x=>x.name_known).map(x=>[x.uid,x.label]));const rows=(d[v==='chats'?'threads':'orders']||[]).map(x=>{const uid=k+':'+x.id;return {...x,...(v==='chats'&&!x.name_known&&oldNames.has(uid)?{label:oldNames.get(uid),name_known:true}:{}),account:a,uid}});if(cursor){state.extraOrders[k]=[...new Map([...(state.extraOrders[k]||[]),...rows].map(x=>[x.uid,x])).values()];state.rows[v]=[...new Map([...state.rows[v],...rows].map(x=>[x.uid,x])).values()]}else{state.rows[v]=[...state.rows[v].filter(x=>key(x.account)!==k),...rows]};state.reports[v][k]={name:a.name,count:rows.length,limitation:d.limitation};if(v==='orders')state.next[k]=d.next;if(d.limitation)note(d.limitation);refreshStatus();render()}catch(e){if(run!==state.request)return;state.reports[v][k]={name:a.name,error:e.message};render()}}
function setAccounts(accounts,csrf){
 const changed=JSON.stringify(state.accounts)!==JSON.stringify(accounts);
 state.accounts=accounts;state.csrf=csrf;
 if(changed){
   const selected=$('storeFilter').value;
   $('storeFilter').innerHTML='<option value="">Усі магазини</option>'+accounts.map(a=>'<option value="'+esc(key(a))+'" '+(!a.active?'disabled':'')+'>'+esc(labels[a.channel]+' · '+a.name)+'</option>').join('');
   if(accounts.some(a=>key(a)===selected&&a.active))$('storeFilter').value=selected;
   const allowed=new Set(accounts.filter(a=>a.active).map(key));
   for(const v of ['orders','chats'])state.rows[v]=state.rows[v].filter(x=>allowed.has(key(x.account)));
   renderStores();
 }
 return changed;
}
function applySnapshot(d,v){
 let changed=setAccounts(d.accounts,d.csrf);
 const oldNames=new Map(state.rows.chats.filter(x=>x.name_known).map(x=>[x.uid,x.label]));
 for(const r of d.stores){
   const a=state.accounts.find(a=>a.id===r.id&&a.channel===r.channel);if(!a)continue;
   const k=key(a),previous=state.reports[v][k];
   const report={name:a.name,count:r.data?.[v==='chats'?'threads':'orders']?.length??previous?.count??0,
     error:r.error,limitation:r.data?.limitation,pending:r.pending,stale:r.stale,updated_at:r.updated_at};
   if(JSON.stringify(previous)!==JSON.stringify(report)){state.reports[v][k]=report;changed=true}
   if(r.data&&state.seen[v][k]!==r.updated_at){
     state.seen[v][k]=r.updated_at;
     let rows=(r.data[v==='chats'?'threads':'orders']||[]).map(x=>{
       const uid=k+':'+x.id;return {...x,...(v==='chats'&&!x.name_known&&oldNames.has(uid)?{label:oldNames.get(uid),name_known:true}:{}),account:a,uid}
     });
     if(v==='orders'){
       const older=state.extraOrders[k]||[];
       rows=[...new Map([...older,...rows].map(x=>[x.uid,x])).values()];
       if(!older.length)state.next[k]=r.data.next;
     }
     state.rows[v]=[...state.rows[v].filter(x=>key(x.account)!==k),...rows];
     changed=true;
   }
 }
 const before=state.loading;state.loading=!!d.pending;state.loaded[v]=!d.pending||state.rows[v].length>0;
 state.lastSync=Object.values(state.reports[v]).map(r=>r.updated_at).filter(Boolean).sort().at(-1)||null;
 if(changed||before!==state.loading){refreshStatus();render()}
 if(Object.values(state.reports[v]).some(r=>r.error))note('Деякі магазини не відповіли. Показуємо попередні дані, якщо вони доступні.');else note('');
}
async function load(force=false,continuation=false){
 if(state.view==='stores'){if(force)await checkAll();return}
 if(document.visibilityState!=='visible'&&!force)return;
 clearTimeout(state.poll);
 const v=dataView(),run=continuation?state.request:++state.request;
 state.snapshotController?.abort();const controller=new AbortController();state.snapshotController=controller;
 if(!continuation&&!state.rows[v].length){state.loading=true;render()}
 const filter=$('storeFilter').value;
 try{
   const q=new URLSearchParams({view:v,store:filter,refresh:force?'1':'0',poll:continuation?'1':'0'});
   const d=await api('/crm/api/snapshot?'+q,{signal:controller.signal});
   if(run!==state.request||dataView()!==v)return;
   applySnapshot(d,v);
   if((d.pending||d.enriching)&&document.visibilityState==='visible')state.poll=setTimeout(()=>load(false,true),d.pending?900:2200);
 }catch(e){
   if(e.name==='AbortError'||run!==state.request)return;
   state.loading=false;render();note('Не вдалося оновити дані. Попередні записи залишено.');
 }
}
const histories=new Map();
let historyController=null;
function paintHistory(row,messages,quiet=false){
 const buyer=[...messages].reverse().find(m=>!m.outgoing&&m.sender_name);
 if(!row.name_known&&buyer){row.label=buyer.sender_name;row.name_known=true;state.rows.chats=state.rows.chats.map(t=>t.uid===row.uid?{...t,label:row.label,name_known:true}:t);$('conversationTitle').textContent=row.label;$('conversationAvatar').textContent=initials(row.label);render()}
 const el=$('messages'),nearBottom=el.scrollHeight-el.clientHeight-el.scrollTop<80,oldTop=el.scrollTop;
 el.innerHTML=messages.map(m=>'<div class="bubble '+(m.outgoing?'out':'')+'">'+esc(m.text)+'<small>'+esc((m.outgoing?'Ви · ':(m.sender_name|| (row.name_known?row.label:'Клієнт'))+' · ')+date(m.date))+'</small></div>').join('')||'<div class="empty">Історія порожня</div>';
 if(!quiet||nearBottom)el.scrollTop=el.scrollHeight;else el.scrollTop=oldTop;
 $('reply').hidden=false;
}
async function readChat(row,quiet=false,force=false){
 if(quiet&&state.chatLoading)return;
 const cached=histories.get(row.uid);
 if(!force&&cached&&Date.now()-cached.at<15000)return;
 historyController?.abort();const controller=new AbortController();historyController=controller;
 const seq=++state.chatRequest;state.chatLoading=true;
 try{
   const d=await api(endpoint(row.account,'messages/'+encodeURIComponent(row.id)),{signal:controller.signal});
   if(seq!==state.chatRequest||state.selected?.uid!==row.uid)return;
   const signature=JSON.stringify(d.messages),previous=histories.get(row.uid);
   histories.delete(row.uid);histories.set(row.uid,{messages:d.messages,signature,at:Date.now()});
   while(histories.size>40)histories.delete(histories.keys().next().value);
   if(!quiet||previous?.signature!==signature)paintHistory(row,d.messages,quiet);
 }catch(e){if(e.name==='AbortError')return;if(seq===state.chatRequest&&!histories.has(row.uid))$('messages').innerHTML='<div class="empty">'+esc(e.message)+'</div>'}
 finally{if(seq===state.chatRequest)state.chatLoading=false}
}
async function openChat(row,force=false){
 historyController?.abort();state.chatRequest++;state.chatLoading=false;
 state.selected=row;$('chats').classList.add('chat-open');$('conversationAvatar').textContent=row.name_known?initials(row.label):'↔';
 $('conversationTitle').textContent=row.label;$('conversationStore').textContent=labels[row.account.channel]+' · '+row.account.name;
 const old=histories.get(row.uid);
 if(old&&Date.now()-old.at>300000)histories.delete(row.uid);
 if(old&&histories.has(row.uid))paintHistory(row,old.messages);else {$('reply').hidden=true;$('messages').innerHTML=(row.preview?'<div class="bubble">'+esc(row.preview)+'<small>Останнє повідомлення зі списку · '+esc(date(row.date))+'</small></div>':'')+'<div class="empty">Завантажуємо історію…</div>'}
 render();await readChat(row,false,force);
}
const photoHTML=(p,cls='')=>p?.image&&/^https:\/\//i.test(p.image)?'<img class="product-photo '+cls+'" src="'+esc(p.image)+'" alt="'+esc(p.name||'Фото товару')+'" loading="lazy" decoding="async" referrerpolicy="no-referrer">':'<span class="product-photo photo-empty '+cls+'">Фото<br>немає</span>';
function productSummary(x){const p=x.items?.[0];return '<div class="product-cell">'+photoHTML(p)+'<div><b>'+esc(p?.name||p?.sku||'—')+'</b><small>'+esc(p?.sku||'')+(x.items?.length>1?' · +'+(x.items.length-1)+' поз.':'')+'</small></div></div>'}
let detailSeq=0,detailBusy=false;
const reasonOptions=[['not_available','Немає в наявності'],['buyers_request','Покупець попросив скасувати'],['duplicate','Дублікат'],['invalid_phone_number','Некоректний телефон'],['payment_not_received','Оплату не отримано'],['no_product_variants','Немає потрібного варіанта'],['another','Інша причина']];
function detailMarkup(x,options=[],statusMessage=''){
 $('detailId').textContent='№ '+(x.number||x.id);
 const rows=[['Магазин',x.account.name],['Статус',x.status],['Дата',date(x.date)],['Покупець',x.client],['Телефон',x.phone],['Отримувач',x.recipient||x.client],['Телефон отримувача',x.recipient_phone||x.phone],['Перевізник',x.carrier],['Місто',x.city],['Відділення',x.branch],['Адреса доставки',x.delivery],['ТТН',x.ttn],['Спосіб оплати',x.payment],['Статус оплати',x.payment_status],['Накладений платіж',money(x.cod)],['Сума замовлення',money(x.amount)],['Коментар',x.comment]];
 const products='<div class="detail-products"><h2>Товари</h2>'+((x.items||[]).map(p=>'<div class="detail-product">'+photoHTML(p,'large')+'<div><b>'+esc(p.name||'Товар')+'</b><p>'+esc(p.sku||'')+' · '+esc(p.quantity||'—')+' шт. · '+esc(money(p.price))+'</p><p>'+esc(p.variant||'')+'</p></div></div>').join('')||'<p class="muted">Дані про товари не повернуто API.</p>')+'</div>';
 const fields='<div class="shipping-grid">'+rows.map(([label,value])=>'<div class="detail-row"><span>'+esc(label)+'</span><b>'+esc(value||'—')+'</b></div>').join('')+'</div>';
 const action=options.length?'<section class="status-action"><h2>Статус на маркетплейсі</h2><p class="muted">Зміна передається безпосередньо в '+esc(labels[x.account.channel])+' після підтвердження.</p><form id="statusForm"><label>Новий статус<select id="targetStatus" required><option value="">Оберіть статус</option>'+options.filter(o=>o.value!==x.status_code).map(o=>'<option value="'+esc(o.value)+'">'+esc(o.label)+'</option>').join('')+'</select></label><label id="reasonField" hidden>Причина скасування<select id="cancelReason"><option value="">Оберіть причину</option>'+reasonOptions.map(([v,l])=>'<option value="'+v+'">'+l+'</option>').join('')+'</select></label><label>Коментар до зміни<input id="statusComment" maxlength="500" placeholder="За потреби"></label><label id="ttnField" hidden>ТТН<input id="statusTTN" maxlength="40" value="'+esc(x.ttn||'')+'"></label><label id="duplicateField" hidden>Номер дубліката<input id="duplicateId" inputmode="numeric"></label><button class="primary" type="submit">Передати статус</button><p class="muted" id="statusFeedback" role="status">'+esc(statusMessage)+'</p></form></section>':'<p class="muted">'+esc(statusMessage||'Зміна статусу для цього майданчика наразі недоступна.')+'</p>';
 $('detailBody').innerHTML=products+fields+action;
 if(!options.length)return;
 const form=$('statusForm'),select=$('targetStatus');
 select.onchange=()=>{const chosen=options.find(o=>o.value===select.value);$('reasonField').hidden=!(x.account.channel==='prom'&&select.value==='canceled');$('cancelReason').required=!$('reasonField').hidden;$('ttnField').hidden=!chosen?.requires_ttn;$('statusTTN').required=!!chosen?.requires_ttn;$('duplicateField').hidden=!chosen?.requires_duplicate;$('duplicateId').required=!!chosen?.requires_duplicate};
 form.onsubmit=async e=>{e.preventDefault();if(detailBusy)return;const opt=options.find(o=>o.value===select.value);if(!opt)return;if(!confirm('Передати статус «'+opt.label+'» для замовлення № '+(x.number||x.id)+' у '+labels[x.account.channel]+'?'))return;
 detailBusy=true;const b=form.querySelector('button');b.disabled=true;$('statusFeedback').textContent='Передаємо статус…';
 const seq=detailSeq;try{const d=await api(endpoint(x.account,'order/'+encodeURIComponent(x.id)+'/status'),{method:'POST',body:new URLSearchParams({csrf:state.csrf,status:opt.value,expected:x.status_code||'',reason:$('cancelReason').value,comment:$('statusComment').value,ttn:$('statusTTN').value,duplicate:$('duplicateId').value})});if(d.confirmed!==true)throw Error('Не підтверджено');state.seen.orders[key(x.account)]=null;const updated={...x,...d.order};state.rows.orders=state.rows.orders.map(r=>r.uid===x.uid?updated:r);refreshStatus();render();if(seq===detailSeq&&$('details').open)detailMarkup(updated,d.options||[],'Статус підтверджено маркетплейсом.');}catch(e){if(seq===detailSeq&&$('statusFeedback'))$('statusFeedback').textContent='Не підтверджено. Оновіть замовлення перед повтором. '+e.message}finally{detailBusy=false;b.disabled=false}};
}
async function orderDetail(x){const seq=++detailSeq;detailMarkup(x,[],['prom','rozetka','epicentr'].includes(x.account.channel)?'Завантаження повних деталей…':'Дані зі списку замовлень');$('details').showModal();if(!['prom','rozetka','epicentr'].includes(x.account.channel))return;try{const d=await api(endpoint(x.account,'order/'+encodeURIComponent(x.id)));if(seq!==detailSeq||!$('details').open)return;const updated={...x,...d.order};state.rows.orders=state.rows.orders.map(r=>r.uid===x.uid?updated:r);render();detailMarkup(updated,d.options||[])}catch(e){if(seq===detailSeq&&$('details').open)detailMarkup(x,[],'Не вдалося отримати повні деталі: '+e.message)}}
document.querySelectorAll('.nav').forEach(b=>b.onclick=()=>{state.request++;clearTimeout(state.poll);state.snapshotController?.abort();state.loading=false;state.view=b.dataset.view;if(state.view!=='chats'){historyController?.abort();state.chatRequest++;state.chatLoading=false}document.querySelectorAll('.nav').forEach(n=>n.classList.toggle('active',n===b));$('search').value='';note('');render();if(state.view==='stores'){renderStores()}else load(false)});
let searchTimer;
$('storeFilter').onchange=()=>{state.visible[dataView()]=40;render();if(state.view!=='stores')load(false)};
$('search').oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>{state.visible[dataView()]=40;render()},120)};
$('status').onchange=()=>{state.visible.orders=40;render()};$('refresh').onclick=()=>load(true);
$('orderTabs').onclick=e=>{const b=e.target.closest('[data-group]');if(b){state.orderTab=b.dataset.group;state.visible.orders=40;render()}};
$('dateFrom').onchange=$('dateTo').onchange=()=>{state.visible.orders=40;render()};$('clearDates').onclick=()=>{$('dateFrom').value=$('dateTo').value='';render()};
$('showMoreOrders').onclick=()=>{state.visible.orders+=40;render()};
$('showMoreChats').onclick=()=>{state.visible.chats+=40;render()};
$('analyticsToggle').onclick=()=>{const open=$('analytics').classList.toggle('mobile-expanded');$('analyticsToggle').setAttribute('aria-expanded',String(open));render()};$('close').onclick=()=>$('details').close();
$('orderRows').onclick=e=>{const t=e.target.closest('[data-key]');if(t){const x=state.rows.orders.find(x=>x.uid===t.dataset.key);if(x)orderDetail(x)}};$('orderRows').onkeydown=e=>{if(e.key==='Enter')e.target.click()};
$('pagination').onclick=async e=>{const b=e.target.closest('[data-more]');if(!b)return;const a=state.accounts.find(a=>key(a)===b.dataset.more);if(!a)return;b.disabled=true;await loadStore(a,'orders',state.request,state.next[key(a)]);b.disabled=false};
$('chatList').onclick=e=>{const b=e.target.closest('[data-chat]');const x=b&&state.rows.chats.find(x=>x.uid===b.dataset.chat);if(x&&!state.sending){$('messageText').value='';openChat(x)}};
$('reply').onsubmit=async e=>{e.preventDefault();const row=state.selected,body=$('messageText').value.trim();if(!row||!body||state.sending)return;if(!confirm('Надіслати це повідомлення в чат '+row.account.name+'?'))return;state.sending=true;const button=$('reply').querySelector('button');button.disabled=true;try{const d=await api(endpoint(row.account,'messages/'+encodeURIComponent(row.id)),{method:'POST',body:new URLSearchParams({csrf:state.csrf,message:body})});if(d.sent!==true)throw Error('Надсилання не підтверджено');$('messageText').value='';await openChat(row,true);note('Повідомлення надіслано.')}catch(e){note('Надсилання не підтверджено. Перевірте чат перед повтором. '+e.message)}finally{state.sending=false;button.disabled=false}};
$('chatBack').onclick=()=>{historyController?.abort();state.chatRequest++;state.chatLoading=false;$('chats').classList.remove('chat-open')};
let deferred;const appleMobile=/iPhone|iPad|iPod/.test(navigator.userAgent)||(navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1);if(appleMobile&&!navigator.standalone&&!matchMedia('(display-mode: standalone)').matches)$('install').hidden=false;
window.addEventListener('beforeinstallprompt',e=>{e.preventDefault();deferred=e;$('install').hidden=false});$('install').onclick=async()=>{if(deferred){await deferred.prompt();deferred=null;$('install').hidden=true}else if(appleMobile){alert('У Safari натисніть «Поділитися» → «На початковий екран» → «Додати».')}};
if('serviceWorker' in navigator)navigator.serviceWorker.register('/crm/sw.js',{scope:'/crm/'}).catch(()=>{});
const canPush=()=>('serviceWorker' in navigator&&'PushManager' in window&&'Notification' in window);
const pushStatus=t=>$('pushStatus').textContent=t;
let pushSub=null;
async function pushState(){try{if(!canPush()){pushStatus('На iPhone відкрийте CRM з початкового екрана після встановлення.');$('pushEnable').disabled=true;return}const reg=await navigator.serviceWorker.ready;pushSub=await reg.pushManager.getSubscription();$('pushEnable').disabled=false;$('pushTest').disabled=!pushSub;$('pushDisable').disabled=!pushSub;pushStatus(pushSub?'Підписка пристрою створена. Перевірте тестовим сповіщенням.':Notification.permission==='denied'?'Дозвольте сповіщення в налаштуваннях пристрою.':'Сповіщення не увімкнено.')}catch{pushStatus('Не вдалося перевірити підтримку сповіщень.')}}
function pushBody(sub){return new URLSearchParams({csrf:state.csrf,subscription:JSON.stringify(sub.toJSON())})}
$('pushOpen').onclick=()=>{$('pushSettings').showModal();pushState()};
$('pushClose').onclick=()=>$('pushSettings').close();
$('pushEnable').onclick=async()=>{if(!canPush())return;try{
 const permission=await Notification.requestPermission();if(permission!=='granted'){pushStatus('Дозвіл не надано.');return}
 if(!state.csrf){pushStatus('Дочекайтеся завантаження CRM та повторіть.');return}
 $('pushEnable').disabled=true;pushStatus('Підключення…');const reg=await navigator.serviceWorker.ready;
 const d=await api('/crm/api/push/key');const raw=d.public_key.replace(/-/g,'+').replace(/_/g,'/');const key=Uint8Array.from(atob(raw+'='.repeat((4-raw.length%4)%4)),c=>c.charCodeAt(0));
 pushSub=await reg.pushManager.getSubscription()||await reg.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:key});
 await api('/crm/api/push/subscribe',{method:'POST',body:pushBody(pushSub)});await pushState();pushStatus('Сповіщення підключено. Надішліть тест.');
 }catch(e){pushStatus(e.message||'Не вдалося підключити сповіщення.')}finally{$('pushEnable').disabled=false}};
$('pushTest').onclick=async()=>{try{if(!pushSub)return;$('pushTest').disabled=true;await api('/crm/api/push/test',{method:'POST',body:pushBody(pushSub)});pushStatus('Тест передано сервісу сповіщень. Перевірте телефон.')}catch(e){pushStatus(e.message)}finally{$('pushTest').disabled=!pushSub}};
$('pushDisable').onclick=async()=>{try{if(!pushSub)return;await api('/crm/api/push/unsubscribe',{method:'POST',body:pushBody(pushSub)});await pushSub.unsubscribe();pushSub=null;await pushState()}catch(e){pushStatus(e.message)}};

render();load(false);
// Poll only the visible workspace; no overlapping refreshes or hidden-tab traffic.
setInterval(()=>{if(document.visibilityState==='visible'&&!state.loading&&!state.sending&&!detailBusy&&state.view!=='stores')load(false)},45000);
document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible'&&!state.sending&&!detailBusy&&state.view!=='stores')load(false);else {clearTimeout(state.poll);state.snapshotController?.abort()}});
window.addEventListener('online',()=>{if(state.view!=='stores')load(false)});
setInterval(()=>{if(document.visibilityState==='visible'&&state.view==='chats'&&state.selected&&!state.sending&&!state.chatLoading&&(matchMedia('(min-width:561px)').matches||$('chats').classList.contains('chat-open')))readChat(state.selected,true)},20000);
if(window.visualViewport){const syncViewport=()=>{const h=window.visualViewport.height;document.documentElement.style.setProperty('--visible-height',h+'px');document.body.classList.toggle('keyboard-open',window.innerHeight-h>130)};window.visualViewport.addEventListener('resize',syncViewport);syncViewport()}

document.addEventListener('error',e=>{if(e.target.matches?.('img.product-photo')){const span=document.createElement('span');span.className=e.target.className+' photo-empty';span.textContent='Фото немає';e.target.replaceWith(span)}},true);

