"use strict";
/* Shared pieces: helpers, API client, router, login, toasts, modals, the map. */
const $=(s,r=document)=>r.querySelector(s);
const $$=(s,r=document)=>[...r.querySelectorAll(s)];
const esc=v=>String(v==null?'':v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const dt=s=>s?new Date(s):null;
const fd=s=>s?dt(s).toLocaleDateString('en-GB',{day:'numeric',month:'short'}):'n/a';
const fdy=s=>s?dt(s).toLocaleDateString('en-GB',{day:'numeric',month:'short',year:'numeric'}):'n/a';
const fdt=s=>s?dt(s).toLocaleString('en-GB',{day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'}):'n/a';
const lt=(u,tz)=>{if(!u)return'n/a';try{return new Date(u).toLocaleString('en-GB',{timeZone:tz||undefined,day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'})}catch(e){return fdt(u)}};
const days=(a,b)=>a&&b?Math.round((dt(a)-dt(b))/864e5):null;
const num=n=>Math.round(n||0).toLocaleString('en-US');
const ago=s=>{if(!s)return'never';const m=Math.round((Date.now()-dt(s))/6e4);return m<1?'just now':m<60?m+' min ago':m<1440?Math.round(m/60)+' h ago':Math.round(m/1440)+' days ago'};
const human=k=>String(k||'').replace(/^container\.transport\./,'').replace(/[._]/g,' ').replace(/^./,c=>c.toUpperCase());
const LABEL={PLANT_GATE_IN:'Gate-in at plant',PLANT_DISPATCH:'Dispatched from plant',RAIL_DEPARTED:'Rail departed',EMPTY_OUT:'Empty container collected',GATE_IN_POL:'Gate-in at port of loading',
  LOADED_POL:'Loaded on vessel',DEPARTED_POL:'Vessel departed',ARRIVED_TS:'Arrived at transshipment port',DISCHARGED_TS:'Discharged at transshipment port',LOADED_TS:'Loaded on onward vessel',
  DEPARTED_TS:'Departed transshipment port',ARRIVED_POD:'Arrival at destination',DISCHARGED_POD:'Discharged at destination',GATE_OUT_POD:'Gate-out at destination',ROLLED:'Rolled to a later vessel',
  EMPTY_IN:'Empty container returned',VESSEL_BERTHED:'Vessel berthed',RAIL_LOADED:'Loaded on rail',RAIL_ARRIVED:'Rail arrived',RAIL_UNLOADED:'Unloaded from rail',ARRIVED_INLAND:'Arrived at inland destination',OTHER:'Other event'};
const evLabel=e=>e.type==='OTHER'&&e.detail?human(e.detail):(LABEL[e.type]||e.type);
const routeCell=(pol,pod)=>`<td class="route">${esc(pol||'?')}<em>&rarr;</em>${esc(pod||'?')}</td>`;
const CSTATUS={on_ship:'On vessel',new:'Booked',empty_out:'Empty collected',full_in:'Gate-in at port',discharged:'Discharged',available:'Available',picked_up:'Picked up',at_terminal:'At terminal',delivered:'Delivered',on_rail:'On rail',in_transit:'In transit',IN_TRANSIT:'In transit'};
const FIELD={equipment_height:'container height',equipment_length:'container length',equipment_type:'container type',final_destination_full_out_at:'final destination gate-out',pod_arrived_at:'arrival at port',pod_discharged_at:'discharge at port',pod_full_out_at:'gate-out at port',weight_in_lbs:'weight',seal_number:'seal number',ssl_lfd:'line last free day',empty_terminated_at:'empty return'};
const fname=k=>FIELD[k]||String(k).replace(/_/g,' ');
function statusClass(s){return s==='Delivered'||s==='At POD'?'ok':s==='Transshipment'?'hub':s==='Mid Sea'||s==='By Rail'?'sea':'idle'}
function health(b){return b.worst===2?'crit':b.worst===1?'warn':'ok'}
function slip(b){return days(b.eta_pod,b.eta_pod_original)}
function slipTag(b){const d=slip(b);if(d==null)return'';return d>=5?`<span class="tag crit">+${d}d vs first ETA</span>`:d>=2?`<span class="tag warn">+${d}d vs first ETA</span>`:d<=-1?`<span class="tag ok">${d}d early</span>`:'<span class="tag ok">On plan</span>'}
function daysTo(s){if(!s)return null;return Math.ceil((dt(s)-Date.now())/864e5)}

/* ---------- API ---------- */
async function api(path,opts){
  const o={cache:'no-store',headers:{}};
  if(opts){o.method='POST';o.headers['X-Requested-With']='tracker';o.headers['Content-Type']='application/json';o.body=JSON.stringify(opts.body||{})}
  const r=await fetch(path,o);
  if(r.status===401&&!path.includes('/login')){showLogin();throw new Error('Login required')}
  const j=await r.json().catch(()=>({}));
  if(!r.ok)throw new Error(j.error||('Request failed ('+r.status+')'));
  return j;
}
const post=(p,body)=>api(p,{body});

/* ---------- toasts and modals ---------- */
function toast(msg,kind){const t=document.createElement('div');t.className='toast '+(kind||'');t.textContent=msg;$('#toasts').appendChild(t);setTimeout(()=>t.remove(),kind==='bad'?7000:3500)}
function modal(title,body,{ok='Save',onOk,cancel='Cancel',danger=false}={}){
  const v=document.createElement('div');v.className='veil';
  v.innerHTML=`<div class="dlg" role="dialog" aria-modal="true" aria-label="${esc(title)}"><h3>${esc(title)}</h3><div class="bd">${body}</div><div class="ft"><button class="btn" data-x>${esc(cancel)}</button>${onOk?`<button class="btn ${danger?'bad':'pri'}" data-ok>${esc(ok)}</button>`:''}</div></div>`;
  document.body.appendChild(v);
  const close=()=>{v.remove();document.removeEventListener('keydown',esc_)};
  const esc_=e=>{if(e.key==='Escape')close()};document.addEventListener('keydown',esc_);
  v.addEventListener('click',e=>{if(e.target===v||e.target.hasAttribute('data-x'))close()});
  const first=$('input,select,textarea',v);if(first)first.focus();
  if(onOk)$('[data-ok]',v).onclick=async ev=>{const b=ev.target;b.disabled=true;try{const r=await onOk(v);if(r!==false)close()}catch(e){toast(e.message,'bad')}finally{b.disabled=false}};
  return {close,el:v};
}
const confirmBox=(title,msg,onOk,label='Confirm')=>modal(title,`<p style="margin:0">${msg}</p>`,{ok:label,onOk,danger:true});

/* ---------- login ---------- */
function showLogin(){
  if($('#loginv'))return;
  const v=document.createElement('div');v.id='loginv';v.className='loginpage';
  v.innerHTML=`<div class="lg-copy"><span class="lg-kicker">Rashmi Group</span><h1>Every container.<br>One clear view.</h1><p>Live position, ETA and alerts for every shipment, from the plant to the destination port.</p></div>
    <form class="lg-card"><img src="/logo.png" alt="Rashmi Group" class="lg-logo"><h2>Container Tracking</h2><p class="lg-sub">Sign in to continue</p>
      <label for="pw">Password</label><input id="pw" type="password" placeholder="Enter your password" autocomplete="current-password" autofocus>
      <p class="err" id="lerr" hidden></p><button class="btn pri lg-btn">Log in</button><p class="lg-foot">Authorised users only</p></form>`;
  document.body.appendChild(v);
  $('form',v).onsubmit=async e=>{e.preventDefault();try{await post('/api/login',{password:$('#pw').value});v.remove();route()}catch(x){$('#lerr').hidden=false;$('#lerr').textContent=x.message}};
}

/* ---------- ship facts shared by the map popups and the vessel pages ---------- */
const ageTxt=h=>h==null?'n/a':h<1?Math.max(1,Math.round(h*60))+' min':h<48?(Math.round(h*10)/10)+' h':Math.round(h/24)+' days';
/* who a piece of data came from, in words people use (the tracking service is never named on screen) */
const SRC_WORDS={timetocargo:'Shipping line',terminal49:'Shipping line',vendor:'Shipping line',ais:'Ship AIS',manual:'Entered by hand',mock:'Test data'};
const srcWord=x=>SRC_WORDS[String(x||'').toLowerCase()]||x||'';
/* the crew's AIS destination, read as a port ('LKCMBOD=>GHTMAMP2' -> Tema, Ghana); hover shows what they typed */
const destTxt=v=>!v||!v.destination?'':v.dest_name?`<span title="Crew typed: ${esc(v.destination)}">${esc(v.dest_name)}</span>`:esc(v.destination);
const srcName=(x,pv)=>(x==='SAT'?'Satellite AIS':x==='TER'?'Terrestrial AIS':x==='VAPI'?'AIS (VesselAPI)':'AIS')+(pv==='datadocked'?' · Data Docked':pv==='zylalabs'&&x!=='VAPI'?' · Zylalabs':'');
const ageClass=h=>h==null?'':h<12?'ok':h<48?'warn':'crit';
function shipFacts(p){
  const r=[];
  r.push(`<b style="color:#15803d">${srcName(p.src,p.provider)}</b> &middot; ${ageTxt(p.age_h)} old (${fdt(p.as_of)})`);
  const mv=[];if(p.speed!=null)mv.push(p.speed+' kn');if(p.heading!=null)mv.push('heading '+Math.round(p.heading)+'&deg;');else if(p.course!=null)mv.push('course '+Math.round(p.course)+'&deg;');
  if(mv.length)r.push(mv.join(' &middot; '));
  if(p.navstat_name)r.push(esc(p.navstat_name)+(p.zone?' &middot; '+esc(p.zone):'')+(p.eca?' &middot; emission control area':''));
  if(p.destination)r.push('Bound for <b>'+destTxt(p)+'</b>'+(p.eta_ais?', ship ETA '+fdt(p.eta_ais):''));
  if(p.eta_predicted)r.push('Predicted ETA '+fdt(p.eta_predicted));
  if(p.distance_remaining!=null)r.push(num(p.distance_remaining)+' nm remaining');
  if(p.draught)r.push('Draught '+p.draught+' m'+(p.max_draught?' of '+p.max_draught+' m':''));
  return r.join('<br>');
}

/* ---------- map (used by the overview, the map page and the shipment page) ---------- */
const MAPS={};
function shipIcon(h,fill,op){return L.divIcon({className:'',iconSize:[28,28],iconAnchor:[14,14],html:`<svg class="ship" viewBox="0 0 24 24" style="transform:rotate(${h||0}deg);opacity:${op||1}"><path d="M12 1 L19 21 L12 17 L5 21 Z" fill="${fill||'#d92d20'}" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/></svg>`})}
function drawMap(el,bookings,{fit=true,onOpen=true,key,keep,allRoutes=false}={}){
  if(typeof L==='undefined'){el.innerHTML='<div class="empty">The map library could not load. This computer needs internet access for the map.</div>';return null}
  key=key||el.id;let prev=null;
  if(MAPS[key]){if(keep)prev={c:MAPS[key].getCenter(),z:MAPS[key].getZoom()};MAPS[key].remove();delete MAPS[key]}
  const m=L.map(el,{worldCopyJump:true,minZoom:2}).setView([20,60],3);MAPS[key]=m;
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',{maxZoom:10,attribution:'&copy; OpenStreetMap contributors'}).addTo(m);
  if(bookings.length>1){const ships=drawFleet(m,bookings,{onOpen,fit,prev,allRoutes});setTimeout(()=>m.invalidateSize(),50);m.ships=ships;return m}
  const all=[],ships={};
  bookings.forEach(b=>{
    if(!b)return;
    if(b.route&&b.route.length){legLines(b,'#0284c7',{w:3,op:.9},m);b.route.forEach(p=>all.push(p))}
    const real=b.trail&&b.trail.length>1;
    if(!real&&b.route_done&&b.route_done.length>1)L.polyline(b.route_done,{color:'#0284c7',weight:4}).addTo(m);
    if(real){L.polyline(b.trail.map(t=>[t[0],t[1]]),{color:'#0b6b5d',weight:4,opacity:.9}).addTo(m);
      b.trail.forEach(t=>{all.push([t[0],t[1]]);L.circleMarker([t[0],t[1]],{radius:4,color:'#fff',weight:1.5,fillColor:t[3]==='SAT'?'#7c3aed':'#0b6b5d',fillOpacity:1}).addTo(m)
        .bindTooltip(srcName(t[3])+' &middot; '+fdt(t[2])+(t[4]!=null?' &middot; '+t[4]+' kn':''))})}
    (b.stops||[]).forEach((st,i)=>{
      const last=i===b.stops.length-1,role=i===0?'Port of loading':last?'Destination port':'Transshipment port';
      L.circleMarker([st.lat,st.lon],{radius:last?9:7,color:'#0b6b5d',weight:3,fillColor:st.planned?'#fff':'#0b6b5d',fillOpacity:1}).addTo(m)
        .bindTooltip(st.name,{permanent:bookings.length<4,direction:'top',offset:[0,-6]})
        .bindPopup(`<b>${esc(st.name)}</b><br>${role}<br>${st.planned?'Expected ':'Reached '}${fdt(st.first)}`);
    });
    const p=b.position,vl=b.vessel_live;
    const head=`<b>${esc(b.vessel||'Vessel')} ${esc(b.voyage||'')}</b><br>Shipment <span class="mono">${esc(b.booking_no)}</span> &middot; ${(b.containers||[]).length} containers<br>${esc(b.pol||'')} &rarr; ${esc(b.pod||'')}<br>${legList(b)}`;
    const tail=`<br>ETA at destination (line) ${fd(b.eta)}`+(onOpen?`<br><a href="#/shipments/${b.id}">Open shipment</a>`:'');
    if(p){
      all.push([p.lat,p.lon]);
      ships[b.id]=L.marker([p.lat,p.lon],{icon:shipIcon(p.heading!=null?p.heading:p.course,p.source==='ais'?'#0b6b5d':'#d92d20'),zIndexOffset:1000}).addTo(m).bindPopup(
        head+(p.source==='ais'?shipFacts(p):(p.leg?esc(p.leg)+'<br>':'')+'<b style="color:#bd7300">Estimated position</b> (from sailing time and route)'+
        (p.progress!=null?'<br>'+Math.round(p.progress*100)+'% of this leg &middot; about '+num(p.nm_left)+' nm to go':''))+tail);
    }else if(vl){
      all.push([vl.lat,vl.lon]);
      ships[b.id]=L.marker([vl.lat,vl.lon],{icon:shipIcon(vl.heading!=null?vl.heading:vl.course,'#8a94a6',.7),zIndexOffset:900}).addTo(m).bindPopup(
        head+'<b style="color:#bd7300">Last heard '+ageTxt(vl.age_h)+' ago</b><br>'+shipFacts(vl)+tail);
    }
  });
  if(prev)m.setView(prev.c,prev.z);else if(all.length&&fit)m.fitBounds(all,{padding:[40,40],maxZoom:6});
  setTimeout(()=>m.invalidateSize(),50);
  m.ships=ships;
  return m;
}
const mapLegend=(est)=>`<span><i style="background:#0284c7"></i>At sea</span><span><i style="background:#7c3aed"></i>At transshipment port</span><span><i style="background:#16a34a"></i>At destination</span><span><i style="background:#8a94a6"></i>Not started</span><span><i class="dash"></i>Planned route</span><span><i style="border-top:3px solid #0284c7;width:20px;height:0;border-radius:0"></i>Sailed so far</span><span><b class="dot" style="background:#fff"></b>Destination port</span>`+(est?'<span class="badge">A dashed ring around a ship means its position is estimated, not a real AIS fix.</span>':'<span class="badge ok">All positions are real AIS fixes</span>');

/* ---------- router ---------- */
const PAGES=[];           // [regex, handler, navKey]
let CURRENT=null,Q={};
function page(re,nav,fn){PAGES.push([re,nav,fn])}
async function route(quiet){
  const raw=(location.hash||'#/').split('?');const path=raw[0];Q=Object.fromEntries(new URLSearchParams(raw[1]||''));
  for(const [re,nav,fn] of PAGES){
    const m=path.match(re);if(!m)continue;
    $$('nav.side a').forEach(a=>a.classList.toggle('on',a.dataset.nav===nav));
    CURRENT={fn,nav,quiet};
    try{await fn(...m.slice(1),quiet);refreshChrome()}catch(e){if(e.message!=='Login required')$('#view').innerHTML=`<div class="err">${esc(e.message)}${/fetch|network/i.test(e.message)?'. Is the server still running? Start it with: python3 -m tracker serve':''}</div>`}
    return;
  }
  $('#view').innerHTML='<div class="empty">Page not found. <a href="#/">Go to Overview</a></div>';
}
function setView(html){$('#view').innerHTML=html}
const busy=()=>document.querySelector('.veil')||/INPUT|TEXTAREA|SELECT/.test((document.activeElement||{}).tagName||'');

/* ---------- shell: search, sync, theme, badges ---------- */
async function refreshChrome(){
  try{
    const [h,al]=await Promise.all([api('/api/health'),api('/api/alerts')]);
    const open=al.filter(a=>!a.ack_at).length;
    const n=$('#navAlerts');n.hidden=!open;n.textContent=open;
    $('#sync').textContent=h.last_sync?'Updated '+ago(h.last_sync):'No data yet';
    $('#badges').innerHTML=h.live_vessel_positions?'<span class="badge ok">Live AIS</span>':'<span class="badge" title="No recent AIS position for any ship">Ship position estimated</span>';
    const b=$('#syncBtn');b.disabled=!!(h.sync&&h.sync.running);b.innerHTML=h.sync&&h.sync.running?'<span class="sp"></span> Refreshing':'Refresh';
    return h;
  }catch(e){}
}
async function runSync(only){
  const b=$('#syncBtn');b.disabled=true;b.innerHTML='<span class="sp"></span> Refreshing';
  try{
    const r=await post('/api/sync',only?{booking_id:only}:{});
    if(!r.started)toast('A refresh is already running');
    for(let i=0;i<120;i++){await new Promise(x=>setTimeout(x,2500));const j=await api('/api/sync/status');
      if(!j.running){j.error?toast('Refresh failed: '+j.error,'bad'):toast('Refreshed: '+((j.stats||{}).synced||0)+' synced, '+((j.stats||{}).not_found||0)+' not found yet, '+((j.stats||{}).errors||0)+' errors','good');break}}
  }catch(e){toast(e.message,'bad')}
  await refreshChrome();route(true);
}
function applyTheme(t){if(t)document.documentElement.dataset.theme=t;else delete document.documentElement.dataset.theme}
async function start(){
  applyTheme(localStorage.getItem('theme'));
  $('#themeBtn').onclick=()=>{const dark=matchMedia('(prefers-color-scheme:dark)').matches;const cur=document.documentElement.dataset.theme||(dark?'dark':'light');const n=cur==='dark'?'light':'dark';localStorage.setItem('theme',n);applyTheme(n)};
  $('#syncBtn').onclick=()=>runSync();
  $('#gsearch').addEventListener('keydown',e=>{if(e.key==='Enter'){location.hash='#/shipments?q='+encodeURIComponent(e.target.value.trim())}});
  $('#logoutBtn').onclick=async()=>{await post('/api/logout');location.reload()};
  window.addEventListener('hashchange',()=>route());
  try{const me=await api('/api/me');$('#logoutBtn').hidden=!me.auth_required;if(me.auth_required&&!me.authenticated){showLogin();return}}catch(e){}
  await refreshChrome();route();
  setInterval(async()=>{if(document.hidden||busy())return;await refreshChrome();if(CURRENT&&CURRENT.nav!=='settings'&&CURRENT.nav!=='add')route(true)},60000);
}

function bestEtaBox(be,b){
  if(!be||!be.eta)return '';
  const ship=be.source==='ship',sh=be.shift_days;
  const diff=ship&&sh?` <span class="tag ${Math.abs(sh)>=3?'crit':Math.abs(sh)>=1?'warn':'ok'}">${sh>0?'+':''}${sh.toFixed(1)} days from the line</span>`:'';
  return `<div class="card"><div class="pad"><div class="muted" style="font-size:12px;text-transform:uppercase;letter-spacing:.04em">Best estimate of arrival</div>
    <div style="display:flex;align-items:baseline;gap:12px;flex-wrap:wrap;margin:4px 0"><span style="font-size:24px;font-weight:700">${fdt(be.eta)}</span>
    <span class="tag ${ship?'acc':''}">${esc(be.label)}</span>${diff}</div>
    <div class="muted" style="font-size:13px">${esc(be.reason)}</div>
    ${ship&&be.line_eta?`<div class="muted" style="font-size:13px;margin-top:2px">Shipping line says ${fdt(be.line_eta)}.</div>`:''}</div></div>`;
}

let ETA_OPEN=false;
document.addEventListener('toggle',e=>{if(e.target.classList&&e.target.classList.contains('etapanel'))ETA_OPEN=e.target.open},true);
function etaPanel(ep){
  if(!ep)return '';
  const diff=r=>{if(r.diff_days==null)return '';const a=Math.abs(r.diff_days),t=a<1?Math.round(a*24)+' h':a.toFixed(1)+' days';
    return `<span class="tag ${a>=3?'crit':a>=1?'warn':'ok'}">${r.diff_days>=0?'+':'-'}${t}</span>`};
  const bs=ep.best,star=ep.rows.find(r=>r.key===bs.source)||ep.rows[0];
  return `<details class="etapanel"${ETA_OPEN?' open':''}><summary><span class="muted">ETA</span> <b>${fdt(bs.eta)}</b> <span class="tag ${bs.source==='ship'?'acc':''}">&#9733; ${esc(bs.label)}</span></summary>
    <div class="etabody"><table>${ep.rows.map(r=>`<tr class="${r.applies?'':'off'}${r.key===bs.source?' best':''}"><td>${r.key===bs.source?'&#9733; ':''}${esc(r.label)}</td>
      <td>${r.applies?'<b>'+fdt(r.eta)+'</b>':r.eta?'<s>'+fdt(r.eta)+'</s>':'<span class="muted">n/a</span>'}</td><td>${r.applies?diff(r):''}</td>
      <td class="muted">${esc(r.applies?r.note:(r.reason||''))}</td></tr>`).join('')}</table>
      <div class="muted" style="font-size:12px;margin-top:6px">For viewing only. Planning uses the starred one. Differences are against the shipping line.</div></div></details>`;
}

/* wording shown to people; the stored status stays 'At POL' */
const ST_LABEL={'At POL':'At loading port','IN_TRANSIT':'In transit'};const stLabel=s=>ST_LABEL[s]||s;


/* ---------- a shipment's full route, leg by leg: sailed legs solid, legs still to sail dashed ---------- */
const ROUTE_PAL=['#0284c7','#e8590c','#7c3aed','#0b6b5d','#c2255c','#2f9e44'];
/* the route cut into pieces: {pts, sailed, tip}; the leg being sailed is split at the ship (used by the map and the 3D globe) */
function legSegments(b){
  const r=b.route||[],legs=(b.legs||[]).filter(l=>l.i1!=null),out=[];if(r.length<2)return out;
  if(!legs.length)return [{pts:r,sailed:false,tip:''}];
  const pos=b.position||b.vessel_live,cur=legs.findIndex(l=>!l.done);
  legs.forEach((l,i)=>{let pts=r.slice(l.i0,l.i1+1);if(pts.length<2)return;
    const tip=`<b class="mono">${esc(b.booking_no)}</b> &middot; leg ${i+1} of ${legs.length}<br>${esc(l.from)} &rarr; ${esc(l.to)}<br>${l.vessel?esc(l.vessel+' '+(l.voyage||'')):'Ship not named yet'} &middot; `;
    if(i===cur&&pos&&pos.lat!=null){
      let k=0,best=1e9;pts.forEach((p,j)=>{const d=(p[0]-pos.lat)**2+(p[1]-pos.lon)**2;if(d<best){best=d;k=j}});
      if(best<25){const here=[pos.lat,pos.lon];out.push({pts:[...pts.slice(0,k+1),here],sailed:true,tip:tip+'sailing now'});pts=[here,...pts.slice(k+1)]}}
    if(pts.length>1)out.push({pts,sailed:l.done,tip:tip+(l.done?'sailed':i===cur?'sailing now':'still to sail')});
  });
  return out;
}
function legLines(b,col,{w=3,op=.9}={},layer){
  legSegments(b).forEach(s=>{const pl=L.polyline(s.pts,{color:col,weight:s.sailed?w+1:w,dashArray:s.sailed?null:'6 8',opacity:op}).addTo(layer);if(s.tip)pl.bindTooltip(s.tip,{sticky:true})});
}
/* "1. Haldia → Colombo · ORCHARD STAR ✓" for every leg, the current one marked */
function legList(b,col){
  const legs=b.legs||[];if(!legs.length)return '';
  const cur=legs.findIndex(l=>!l.done);
  return `<div class="leglist">${col?`<i class="sw" style="background:${col}"></i>`:''}<b>Full route</b>${legs.map((l,i)=>`<div class="${l.done?'dn':i===cur?'cur':''}">${i+1}. ${esc(l.from)} &rarr; ${esc(l.to)} <span class="muted">&middot; ${esc(l.vessel||'ship not named yet')}</span>${l.done?' &#10003;':i===cur?' <em>now</em>':''}</div>`).join('')}</div>`;
}

/* ---------- fleet map: many shipments, one clear picture ---------- */
const STC={'Mid Sea':'#0284c7','Transshipment':'#7c3aed','At POD':'#16a34a','Not started':'#8a94a6','Delivered':'#0b6b5d','By Rail':'#0284c7'};
const stColor=b=>STC[b.status]||'#0ea5e9';
const isDone=b=>b.status==='At POD'||b.status==='Delivered';
function fleetIcon(h,col,label,est,n,sev){
  const nm=esc((label||'').length>20?label.slice(0,19)+'.':label||'');
  return L.divIcon({className:'shipmk',iconSize:[30,30],iconAnchor:[15,15],html:`<svg class="ship${est?' est':''}${sev?' sev-'+sev:''}" viewBox="0 0 24 24" style="transform:rotate(${h||0}deg)"><path d="M12 1 L19 21 L12 17 L5 21 Z" fill="${col}" stroke="#fff" stroke-width="1.8" stroke-linejoin="round"/></svg><span class="shiplbl" style="border-color:${col}">${nm}${n>1?' <em>x'+n+'</em>':''}</span>`});
}
function drawFleet(m,bookings,{onOpen,fit,prev,allRoutes}){
  const all=[],ships={};let sel=[];                                  // selected shipment ids, in popup order
  const lay={routes:L.layerGroup().addTo(m),ports:L.layerGroup().addTo(m),ships:L.layerGroup().addTo(m)};
  const items=bookings.filter(Boolean);
  const draw=()=>{
    lay.routes.clearLayers();
    items.forEach(b=>{
      const k=sel.indexOf(b.id),mine=k>=0,dim=sel.length&&!mine;
      if(!mine&&!allRoutes&&isDone(b))return;                        // arrived: no route line unless you pick it or ask for all routes
      const c=mine&&sel.length>1?ROUTE_PAL[k%ROUTE_PAL.length]:stColor(b);
      legLines(b,c,{w:mine?4:2,op:dim?.12:mine?.95:.55},lay.routes);
      const real=b.trail&&b.trail.length>1,done=real?b.trail.map(t=>[t[0],t[1]]):b.route_done;
      if(done&&done.length>1)L.polyline(done,{color:c,weight:mine?5:3,opacity:dim?.15:.9}).addTo(lay.routes);
    });
    $$('.shipmk',m.getContainer()).forEach(e=>e.classList.toggle('dim',!!sel.length&&!!e.dataset.ids&&!e.dataset.ids.split(',').some(i=>sel.includes(+i))));
  };
  // ports: one marker per place
  const ports=new Map();
  items.forEach(b=>(b.stops||[]).forEach((st,i,a)=>{
    const r=ports.get(st.name)||{name:st.name,lat:st.lat,lon:st.lon,dest:false,reached:false,n:0};
    if(i===a.length-1)r.dest=true;if(!st.planned)r.reached=true;r.n++;ports.set(st.name,r);all.push([st.lat,st.lon]);
  }));
  ports.forEach(r=>{
    L.circleMarker([r.lat,r.lon],{radius:r.dest?7:4,color:r.dest?'#15181c':'#6b7079',weight:r.dest?2.5:1.5,fillColor:r.dest?'#fff':'#cbd5e1',fillOpacity:1}).addTo(lay.ports)
      .bindTooltip(r.name,{permanent:true,direction:'top',offset:[0,-6],className:'portlbl'}).bindPopup(`<b>${esc(r.name)}</b><br>${r.dest?'Destination port':'Port on a route'}<br>${r.n} shipment${r.n===1?'':'s'} use it`);
  });
  // ships: shipments on the same vessel at the same place become one marker
  const groups=new Map();
  items.forEach(b=>{
    const p=b.position,vl=b.vessel_live,pos=p||vl;if(!pos)return;
    const k=(b.vessel||b.booking_no)+'|'+pos.lat.toFixed(1)+'|'+pos.lon.toFixed(1);
    const g=groups.get(k)||{pos,real:p?p.source==='ais':true,old:!p,list:[]};g.list.push(b);groups.set(k,g);
  });
  const tail=b=>`<br>ETA at destination (line) ${fd(b.eta)}`+(onOpen?`<br><a href="#/shipments/${b.id}">Open shipment</a>`:'');
  groups.forEach(g=>{
    const b=g.list[0],pos=g.pos,col=g.old?'#94a3b8':stColor(b);all.push([pos.lat,pos.lon]);
    const body=g.list.map((x,xi)=>`<b>${esc(x.vessel||'Vessel')} ${esc(x.voyage||'')}</b> <span class="pill ${statusClass(x.status)}">${esc(stLabel(x.status))}</span><br>${x.issues?`<span class="tag ${x.issues.crit?'crit':'warn'}">${x.issues.crit+x.issues.warn} problem${x.issues.crit+x.issues.warn===1?'':'s'}</span> ${esc(x.issues.top)}<br>`:''}Shipment <span class="mono">${esc(x.booking_no)}</span> &middot; ${(x.containers||[]).length} containers<br>${esc(x.pol||'')} &rarr; ${esc(x.pod||'')}<br>${legList(x,g.list.length>1?ROUTE_PAL[xi%ROUTE_PAL.length]:'')}`+
      (x.position?(g.real?shipFacts(x.position):(x.position.leg?esc(x.position.leg)+'<br>':'')+'<b style="color:#bd7300">Estimated position</b> (from sailing time and route)'+(x.position.progress!=null?'<br>'+Math.round(x.position.progress*100)+'% of this leg &middot; about '+num(x.position.nm_left)+' nm to go':''))
        :'<b style="color:#bd7300">Last heard '+ageTxt(x.vessel_live.age_h)+' ago</b><br>'+shipFacts(x.vessel_live))+tail(x)).join('<hr style="border:0;border-top:1px solid #e4e8f2;margin:8px 0">');
    const mk=L.marker([pos.lat,pos.lon],{icon:fleetIcon(pos.heading!=null?pos.heading:pos.course,col,b.vessel||b.booking_no,!g.real,g.list.length,g.list.some(x=>x.issues&&x.issues.crit)?'crit':g.list.some(x=>x.issues)?'warn':''),zIndexOffset:1000}).addTo(lay.ships).bindPopup(body,{maxWidth:300});
    mk.on('add',()=>{if(mk._icon)mk._icon.dataset.ids=g.list.map(x=>x.id).join(',')});
    mk.on('click',()=>{sel=g.list.map(x=>x.id);draw()});           // every shipment on this ship shows its full route
    g.list.forEach(x=>ships[x.id]=mk);
  });
  m.on('popupclose',()=>{sel=[];draw()});
  const zl=()=>m.getContainer().classList.toggle('z4',m.getZoom()>=4);m.on('zoomend',zl);zl();
  if(prev)m.setView(prev.c,prev.z);else if(all.length&&fit)m.fitBounds(all,{padding:[40,40],maxZoom:6});
  draw();
  m.select=id=>{sel=id==null?[]:[id];draw()};
  return ships;
}
