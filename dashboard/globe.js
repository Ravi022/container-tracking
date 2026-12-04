/* 3D globe: every open shipment on a rotating Earth. Uses globe.gl (loaded on first visit). Same data as the flat map. */

let GLOBE_LIB=null;
function loadGlobeLib(){
  if(window.Globe)return Promise.resolve();
  if(GLOBE_LIB)return GLOBE_LIB;
  GLOBE_LIB=new Promise((ok,bad)=>{const s=document.createElement('script');s.src='https://unpkg.com/globe.gl@2.33.1/dist/globe.gl.min.js';s.onload=ok;s.onerror=()=>{GLOBE_LIB=null;bad(new Error('The 3D library could not load. This computer needs internet access.'))};document.head.appendChild(s)});
  return GLOBE_LIB;
}
const GLB={'At sea':'#38bdf8','Mid Sea':'#38bdf8','Transshipment':'#fbbf24','At POD':'#34d399','Not started':'#94a3b8','Delivered':'#a78bfa'};
const glbColor=b=>GLB[b.status]||'#38bdf8';
const GLB_TEX='https://unpkg.com/three-globe@2.31.0/example/img/';

page(/^#\/globe$/,'globe',async quiet=>{
  if(quiet&&$('#glbEl'))return;
  const mp=await api('/api/map');
  const all=mp.bookings;
  const statuses=[...new Set(all.map(b=>b.status||'Not started'))];
  let sel=null,filter='all',spin=true;
  setView(`<h2 class="pg">3D Globe</h2><p class="pgsub">Drag to turn the Earth, scroll to zoom, click a ship or a card to see it. Bright line = where the ship has been, dashed line = planned route.</p>
    <div class="glbwrap"><div class="glbside"><div class="glbchips" id="glbChips"></div><div id="glbList"></div></div>
      <div class="glbstage"><div id="glbEl"></div>
        <div class="glbtools"><button class="glbbtn" id="glbSpin" title="Turn automatic rotation on or off">Rotate: on</button><button class="glbbtn" id="glbReset">Reset view</button></div>
        <div class="glblegend">${[['#38bdf8','At sea'],['#fbbf24','At transshipment port'],['#34d399','At destination'],['#94a3b8','Not started']].map(([c,l])=>`<span><i style="background:${c}"></i>${l}</span>`).join('')}<span><i class="ring"></i>Port</span></div>
        <div class="glbinfo" id="glbInfo" hidden></div><div class="glbmsg" id="glbMsg">Loading the globe...</div></div></div>`);
  try{await loadGlobeLib()}catch(e){$('#glbMsg').textContent=e.message;return}
  const el=$('#glbEl'),stage=el.parentElement;
  const dark=true;
  const g=Globe()(el).width(stage.clientWidth).height(Math.max(520,innerHeight-210))
    .globeImageUrl(GLB_TEX+'earth-blue-marble.jpg').bumpImageUrl(GLB_TEX+'earth-topology.png').backgroundImageUrl(GLB_TEX+'night-sky.png')
    .atmosphereColor('#7aa7ff').atmosphereAltitude(.22).showAtmosphere(true);
  g.controls().autoRotate=true;g.controls().autoRotateSpeed=.45;g.controls().enableDamping=true;
  g.pointOfView({lat:22,lng:70,altitude:2.4});
  $('#glbMsg').hidden=true;
  addEventListener('resize',()=>{if($('#glbEl')){g.width(stage.clientWidth)}});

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
      const c=glbColor(b),dim=sel&&sel.id!==b.id;
      if(b.route&&b.route.length>1)paths.push({pts:b.route,color:dim?'rgba(255,255,255,.14)':'rgba(255,255,255,.85)',dash:true,id:b.id});
      const done=b.trail&&b.trail.length>1?b.trail.map(t=>[t[0],t[1]]):b.route_done;
      if(done&&done.length>1)paths.push({pts:done,color:dim?c+'55':c,dash:false,id:b.id});
    });
    g.pathsData(paths).pathPointLat(p=>p[0]).pathPointLng(p=>p[1]).pathPoints('pts').pathColor('color')
      .pathStroke(d=>d.dash?.5:1.3).pathDashLength(d=>d.dash?.012:1).pathDashGap(d=>d.dash?.012:0).pathDashAnimateTime(d=>d.dash?0:0)
      .pathResolution(2).pathPointAlt(.004).pathTransitionDuration(0);
    // ports
    const ports=new Map();
    list.forEach(b=>(b.stops||[]).forEach((s,i,a)=>{const k=s.name;const r=ports.get(k)||{name:s.name,lat:s.lat,lng:s.lon,dest:false};if(i===a.length-1)r.dest=true;ports.set(k,r)}));
    const pl=[...ports.values()];
    g.pointsData(pl).pointLat('lat').pointLng('lng').pointColor(d=>d.dest?'#ffffff':'#cbd5e1').pointAltitude(.012).pointRadius(d=>d.dest?.34:.22).pointLabel(d=>d.name);
    g.ringsData(pl.filter(p=>p.dest)).ringLat('lat').ringLng('lng').ringColor(()=>t=>`rgba(255,255,255,${1-t})`).ringMaxRadius(3).ringPropagationSpeed(1.6).ringRepeatPeriod(1800);
    g.labelsData(pl).labelLat('lat').labelLng('lng').labelText('name').labelSize(d=>d.dest?.62:.42).labelDotRadius(0).labelColor(()=>'rgba(255,255,255,.92)').labelAltitude(.014).labelResolution(2);
    // ships as markers with a name tag
    const ships=list.map(b=>({b,p:shipPos(b)})).filter(x=>x.p);
    g.htmlElementsData(ships).htmlLat(d=>d.p.lat).htmlLng(d=>d.p.lng).htmlAltitude(.02).htmlElement(d=>{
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
  function info(b){
    const p=b.position||b.vessel_live,real=b.position?b.position.source==='ais':!!b.vessel_live;
    const box=$('#glbInfo');box.hidden=false;box.style.setProperty('--c',glbColor(b));
    box.innerHTML=`<button class="x" aria-label="Close">&times;</button><div class="st">${esc(b.status||'Not started')}</div><h4>${esc(b.vessel||'No vessel yet')} <small>${esc(b.voyage||'')}</small></h4>
      <div class="rt"><b>${esc(b.pol||'?')}</b><span>&rarr;</span><b>${esc(b.pod||'?')}</b></div>
      <div class="kv2"><span>Shipment</span><b class="mono">${esc(b.booking_no)}</b><span>Containers</span><b>${(b.containers||[]).length||'n/a'}</b><span>ETA (line)</span><b>${fdy(b.eta)}</b>
      <span>Position</span><b>${p?(real?'Real AIS position':'Estimated from route and sailing time'):'Not at sea'}</b>${b.position&&b.position.nm_left?`<span>To go</span><b>${num(b.position.nm_left)} nm</b>`:''}</div>
      <a class="btn pri sm" href="#/shipments/${b.id}">Open shipment</a>`;
    $('.x',box).onclick=()=>pick(null);
  }
  function pick(b){
    sel=b;paint();
    if(!b){$('#glbInfo').hidden=true;return}
    info(b);const p=shipPos(b);
    if(p){g.controls().autoRotate=false;g.pointOfView({lat:p.lat,lng:p.lng,altitude:1.5},1200)}
    else if(b.route&&b.route.length){const m=b.route[Math.floor(b.route.length/2)];g.pointOfView({lat:m[0],lng:m[1],altitude:2},1200)}
    spin=false;$('#glbSpin').textContent='Rotate: off';
  }
  $('#glbSpin').onclick=()=>{spin=!spin;g.controls().autoRotate=spin;$('#glbSpin').textContent='Rotate: '+(spin?'on':'off')};
  $('#glbReset').onclick=()=>{pick(null);g.pointOfView({lat:22,lng:70,altitude:2.4},1200)};
  g.onZoom(v=>stage.classList.toggle('zoomed',v.altitude<1.35));
  g.onGlobeClick(()=>{if(sel)pick(null)});
  chips();paint();
});
