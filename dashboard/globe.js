/* 3D globe: every open shipment on a rotating Earth. Uses globe.gl (loaded on first visit). Same data as the flat map. */

let GLOBE_LIB=null;
function loadGlobeLib(){
  if(window.Globe)return Promise.resolve();
  if(GLOBE_LIB)return GLOBE_LIB;
  GLOBE_LIB=new Promise((ok,bad)=>{const s=document.createElement('script');s.src='https://unpkg.com/globe.gl@2.33.1/dist/globe.gl.min.js';s.onload=ok;s.onerror=()=>{GLOBE_LIB=null;bad(new Error('The 3D library could not load. This computer needs internet access.'))};document.head.appendChild(s)});
  return GLOBE_LIB;
}
const GLB={'At sea':'#38bdf8','Mid Sea':'#38bdf8','Transshipment':'#a78bfa','At POD':'#4ade80','Not started':'#94a3b8','Delivered':'#2dd4bf'};
const glbColor=b=>GLB[b.status]||'#38bdf8';
const GLB_TEX='https://unpkg.com/three-globe@2.31.0/example/img/';

page(/^#\/globe$/,'globe',async quiet=>{
  if(quiet&&$('#glbEl'))return;
  const mp=await api('/api/map');
  const all=mp.bookings;
  const statuses=[...new Set(all.map(b=>b.status||'Not started'))];
  let sel=null,filter='all',spin=true,jports=[];
  setView(`<h2 class="pg">3D Globe</h2><p class="pgsub">Drag to turn the Earth, scroll to zoom, click a ship or a card to see it. Each shipment's full route, port by port: solid = already sailed, dashed = still to sail. Point at a line to see the leg and its ship.</p>
    <div class="glbover" id="glbOver"></div><div class="glbwrap" id="glbWrap"><div class="glbside"><div class="glbchips" id="glbChips"></div><div id="glbList"></div></div>
      <div class="glbstage"><div id="glbEl"></div>
        <div class="glbtools"><button class="glbbtn" id="glbFull" title="Fill the whole screen (Esc to leave)">Full screen</button><button class="glbbtn" id="glbSpin" title="Turn automatic rotation on or off">Rotate: on</button><button class="glbbtn" id="glbReset">Reset view</button></div>
        <div class="glblegend">${[['#38bdf8','At sea'],['#a78bfa','At transshipment port'],['#4ade80','At destination'],['#94a3b8','Not started']].map(([c,l])=>`<span><i style="background:${c}"></i>${l}</span>`).join('')}<span><i class="ring"></i>Port</span></div>
        <div class="glbinfo" id="glbInfo" hidden></div><div class="glbmsg" id="glbMsg">Loading the globe...</div></div></div>`);
  try{await loadGlobeLib()}catch(e){$('#glbMsg').textContent=e.message;return}
  const el=$('#glbEl'),stage=el.parentElement;
  const dark=true;
  const g=Globe()(el).width(stage.clientWidth).height(Math.max(520,innerHeight-250))
    .globeImageUrl(GLB_TEX+'earth-blue-marble.jpg').bumpImageUrl(GLB_TEX+'earth-topology.png').backgroundImageUrl(GLB_TEX+'night-sky.png')
    .atmosphereColor('#5eead4').atmosphereAltitude(.22).showAtmosphere(true);
  g.controls().autoRotate=true;g.controls().autoRotateSpeed=.45;g.controls().enableDamping=true;
  g.pointOfView({lat:22,lng:70,altitude:2.4});
  $('#glbMsg').hidden=true;
  addEventListener('resize',()=>{if($('#glbEl')){g.width(stage.clientWidth);g.height(stage.clientHeight)}});

  const shown=()=>all.filter(b=>filter==='all'||(b.status||'Not started')===filter);
  const shipPos=b=>b.position?{lat:b.position.lat,lng:b.position.lon,real:b.position.source==='ais'}:b.vessel_live?{lat:b.vessel_live.lat,lng:b.vessel_live.lon,real:true,old:true}:null;

  function chips(){
    $('#glbChips').innerHTML=[['all','All ('+all.length+')'],...statuses.map(x=>[x,x+' ('+all.filter(b=>(b.status||'Not started')===x).length+')'])].map(([k,l])=>`<button class="chip ${filter===k?'on':''}" data-f="${esc(k)}">${esc(l)}</button>`).join('');
    $$('#glbChips [data-f]').forEach(c=>c.onclick=()=>{filter=c.dataset.f;if(sel&&!shown().includes(sel))pick(null);chips();paint()});
  }
  function paint(){
    const list=shown();
    // routes
    const paths=[];
    list.forEach(b=>{
      const c=glbColor(b),mine=sel&&sel.id===b.id,dim=sel&&!mine;
      legSegments(b).forEach(s=>paths.push({pts:s.pts,dash:!s.sailed,tip:s.tip,id:b.id,mine,
        color:s.sailed?(dim?c+'40':c):(dim?'rgba(255,255,255,.12)':mine?'rgba(255,255,255,.95)':'rgba(255,255,255,.6)')}));
    });
    g.pathsData(paths).pathPointLat(p=>p[0]).pathPointLng(p=>p[1]).pathPoints('pts').pathColor('color')
      .pathStroke(d=>(d.dash?.5:1.3)*(d.mine?1.8:1)).pathLabel(d=>d.tip?`<div class="glbtip">${d.tip}</div>`:'').pathDashLength(d=>d.dash?.012:1).pathDashGap(d=>d.dash?.012:0).pathDashAnimateTime(d=>d.dash?0:0)
      .pathResolution(2).pathPointAlt(.004).pathTransitionDuration(0);
    // ports
    const ports=new Map();
    list.forEach(b=>(b.stops||[]).forEach((s,i,a)=>{const k=s.name;const r=ports.get(k)||{name:s.name,lat:s.lat,lng:s.lon,dest:false};if(i===a.length-1)r.dest=true;ports.set(k,r)}));
    const pl=[...ports.values()];
    g.pointsData(pl).pointLat('lat').pointLng('lng').pointColor(d=>d.dest?'#ffffff':'#cbd5e1').pointAltitude(.012).pointRadius(d=>d.dest?.34:.22).pointLabel(d=>d.name);
    g.ringsData(pl.filter(p=>p.dest)).ringLat('lat').ringLng('lng').ringColor(()=>t=>`rgba(255,255,255,${1-t})`).ringMaxRadius(3).ringPropagationSpeed(1.6).ringRepeatPeriod(1800);
    g.labelsData(pl).labelLat('lat').labelLng('lng').labelText('name').labelSize(d=>d.dest?.62:.42).labelDotRadius(0).labelColor(()=>'rgba(255,255,255,.92)').labelAltitude(.014).labelResolution(2);
    // ships as markers with a name tag
    const ships=list.map(b=>({b,p:shipPos(b)})).filter(x=>x.p).map(x=>({...x,lat:x.p.lat,lng:x.p.lng,kind:'ship'}));
    const pm=jports.map(x=>({...x,kind:'port'}));
    g.htmlElementsData(ships.concat(pm)).htmlLat(d=>d.lat).htmlLng(d=>d.lng).htmlAltitude(.02).htmlElement(d=>{
      if(d.kind==='port'){const e=document.createElement('div');e.className='glbpn '+(d.state==='in_port'?'now':d.state==='expected'?'next':'done')+(d.role==='Transshipment port'?' ts':'');e.innerHTML='<span>'+d.n+'</span><em>'+esc(d.name)+'</em>';return e}
      const b=d.b,c=glbColor(b),on=sel&&sel.id===b.id,div=document.createElement('div');
      div.className='glbship'+(on?' on':'')+(d.p.old?' old':'');div.style.setProperty('--c',c);
      div.innerHTML=`<span class="dot"></span><span class="tag">${esc(b.vessel||b.booking_no)}${d.p.real?'':' <em>est.</em>'}</span>`;
      div.onclick=e=>{e.stopPropagation();pick(b)};
      return div;
    });
    $('#glbList').innerHTML=list.map(b=>{const p=b.position;return `<div class="glbcard ${sel&&sel.id===b.id?'on':''}" data-b="${b.id}" style="--c:${glbColor(b)}"><div class="r1"><b>${esc(b.vessel||'No vessel yet')}</b><span class="pill">${esc(b.status||'Not started')}</span></div>
      <div class="r2">${esc(b.pol||'?')} &rarr; ${esc(b.pod||'?')}</div><div class="r3"><span class="mono">${esc(b.booking_no)}</span><span>ETA ${fd(b.eta)}${p&&p.nm_left?' &middot; '+num(p.nm_left)+' nm left':''}</span></div></div>`}).join('')||'<div class="empty">Nothing in this view</div>';
    $$('#glbList [data-b]').forEach(r=>r.onclick=()=>pick(all.find(x=>x.id==r.dataset.b)));
  }
  const dlabel=d=>d==null?'n/a':d>0?'+'+d+' d late':d<0?Math.abs(d)+' d early':'on time';
  const dcls=d=>d==null?'':d>=3?'crit':d>0?'warn':'ok';
  const stayD=h=>h==null?null:Math.round(h/24*10)/10;
  function journey(d,b){
    const pcs=d.port_calls||[],legs=d.legs||[],bk=d.booking||{};
    const first=bk.eta_pod_original||((d.eta_history||[]).find(h=>h.eta_pod)||{}).eta_pod;   // same fallback as the Delays page
    const etaD=bk.eta_pod&&first?days(bk.eta_pod,first):null;
    let h=`<div class="jhead"><div class="jk"><span>ETA now</span><b>${fdy(bk.eta_pod)}</b></div><div class="jk"><span>Original ETA</span><b>${fdy(first)}</b></div><div class="jk"><span>Delay</span><b class="${dcls(etaD)}">${dlabel(etaD)}</b></div></div><div class="jsec">Route and transshipment</div><ol class="jr">`;
    pcs.forEach((pc,i)=>{
      const planned=pc.line_arrival_expected&&pc.line_departure_expected?Math.round((dt(pc.line_departure_expected)-dt(pc.line_arrival_expected))/864e5*10)/10:null;
      const actual=stayD(pc.hours_in_port),late=planned!=null&&actual!=null?Math.round((actual-planned)*10)/10:null;
      const st=pc.state==='in_port'?'now':pc.state==='expected'?'next':'done';
      const arr=pc.line_arrived||pc.ais_first_near,dep=pc.line_departed||pc.ais_departed;
      h+=`<li class="${st}"><span class="n">${i+1}</span><div class="jb"><b>${esc(pc.port)}</b> <em>${esc(pc.role)}</em>${pc.state==='in_port'?' <span class="tag now">in port now</span>':''}
        <div class="jl">${arr?'Arrived <b>'+fdt(arr)+'</b>':pc.line_arrival_expected?'Arrival expected <b>'+fdt(pc.line_arrival_expected)+'</b>':''}${dep?' &middot; Left <b>'+fdt(dep)+'</b>':pc.line_departure_expected?' &middot; Departure expected <b>'+fdt(pc.line_departure_expected)+'</b>':''}</div>
        ${pc.role==='Transshipment port'?`<div class="jstay"><span>Planned stay <b>${planned!=null?planned+' d':'not given by line'}</b></span><span>Actual stay <b>${actual!=null?actual+' d':'n/a'}</b></span><span class="${dcls(late)}">${late==null?'no delay data':late>0?'+'+late+' d delay':late<0?Math.abs(late)+' d under plan':'as planned'}</span></div>`:''}</div></li>`;
      const lg=legs[i];
      if(lg)h+=`<li class="leg"><span class="n"></span><div class="jb"><span class="lgv">${esc(lg.vessel||'Vessel to be named')}${lg.voyage?' &middot; '+esc(lg.voyage):''}</span> <span class="lgs">${lg.status==='done'?'completed':lg.status==='active'?'sailing':'planned'}${lg.arrived?' &middot; arrived '+fd(lg.arrived):lg.arrival_expected?' &middot; due '+fd(lg.arrival_expected):''}${lg.route_nm?' &middot; '+num(lg.route_nm)+' nm':''}</span></div></li>`;
    });
    return h+'</ol>';
  }
  async function info(b){
    const p=b.position||b.vessel_live,real=b.position?b.position.source==='ais':!!b.vessel_live;
    const box=$('#glbInfo');box.hidden=false;box.style.setProperty('--c',glbColor(b));
    box.innerHTML=`<button class="x" aria-label="Close">&times;</button><div class="st">${esc(b.status||'Not started')}</div><h4>${esc(b.vessel||'No vessel yet')} <small>${esc(b.voyage||'')}</small></h4>
      <div class="rt"><b>${esc(b.pol||'?')}</b><span>&rarr;</span><b>${esc(b.pod||'?')}</b></div>
      <div class="kv2"><span>Shipment</span><b class="mono">${esc(b.booking_no)}</b><span>Containers</span><b>${(b.containers||[]).length||'n/a'}</b>
      <span>Position</span><b>${p?(real?'Real AIS position':'Estimated from route'):'Not at sea'}</b>${b.position&&b.position.nm_left?`<span>To go</span><b>${num(b.position.nm_left)} nm</b>`:''}</div>
      <div id="glbJ" class="jload">Loading the journey...</div><a class="btn pri sm" href="#/shipments/${b.id}">Open shipment</a>`;
    $('.x',box).onclick=()=>pick(null);
    try{const d=await api('/api/bookings/'+b.id);if(sel&&sel.id===b.id&&$('#glbJ')){$('#glbJ').className='';$('#glbJ').innerHTML=journey(d,b);markPorts(d)}}
    catch(e){if($('#glbJ'))$('#glbJ').textContent='Journey details could not load.'}
  }
  function markPorts(d){
    const pcs=(d.port_calls||[]).map((pc,i)=>{const t=(d.map&&d.map.stops||[]).find(s=>s.name===pc.port||s.key===pc.locode)||{};return {n:i+1,name:pc.port,state:pc.state,role:pc.role,lat:t.lat,lng:t.lon}}).filter(x=>x.lat!=null);
    jports=pcs;paint();
  }
  function pick(b){
    sel=b;jports=[];paint();
    if(!b){$('#glbInfo').hidden=true;return}
    info(b);const p=shipPos(b);
    if(b.route&&b.route.length>1){const la=b.route.map(x=>x[0]),lo=b.route.map(x=>x[1]);const sp=Math.max(Math.max(...la)-Math.min(...la),Math.max(...lo)-Math.min(...lo));g.controls().autoRotate=false;g.pointOfView({lat:(Math.max(...la)+Math.min(...la))/2,lng:(Math.max(...lo)+Math.min(...lo))/2,altitude:Math.min(2.6,Math.max(1.1,sp/38))},1200)}
    else if(p){g.controls().autoRotate=false;g.pointOfView({lat:p.lat,lng:p.lng,altitude:1.5},1200)}
    else if(b.route&&b.route.length){const m=b.route[Math.floor(b.route.length/2)];g.pointOfView({lat:m[0],lng:m[1],altitude:2},1200)}
    spin=false;$('#glbSpin').textContent='Rotate: off';
  }
  $('#glbSpin').onclick=()=>{spin=!spin;g.controls().autoRotate=spin;$('#glbSpin').textContent='Rotate: '+(spin?'on':'off')};
  $('#glbReset').onclick=()=>{pick(null);g.pointOfView({lat:22,lng:70,altitude:2.4},1200)};
  $('#glbFull').onclick=()=>{const w=$('#glbWrap');if(document.fullscreenElement)document.exitFullscreen();else (w.requestFullscreen||w.webkitRequestFullscreen).call(w)};
  const fit=()=>setTimeout(()=>{if(!$('#glbEl'))return;const full=!!document.fullscreenElement;g.width(stage.clientWidth).height(full?stage.clientHeight:Math.max(520,innerHeight-250));$('#glbFull').textContent=full?'Exit full screen':'Full screen'},120);
  document.addEventListener('fullscreenchange',fit);
  const cnt=k=>all.filter(b=>(b.status||'Not started')===k).length;
  api('/api/bookings').then(bk=>{const late=bk.filter(b=>b.eta_pod&&b.eta_pod_original&&days(b.eta_pod,b.eta_pod_original)>0).length;
    $('#glbOver').innerHTML=[['Ongoing shipments',all.length],['At sea',cnt('Mid Sea')+cnt('At sea')],['In transshipment',cnt('Transshipment')],['At destination',cnt('At POD')],['ETA later than first promised',late]].map(([l,v])=>`<div><b>${v}</b><span>${l}</span></div>`).join('')}).catch(()=>{});
  g.onZoom(v=>stage.classList.toggle('zoomed',v.altitude<1.35));
  g.onGlobeClick(()=>{if(sel)pick(null)});
  chips();paint();
});
