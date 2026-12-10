/* Vessel pages: the Vessel tab of a shipment, the fleet page, and the quota card. Data: Zylalabs Vessel Geo Tracker. */

const NAV_OK=c=>c===0||c===8;           // under way
function vesselOf(d){const b=d.booking;return (d.vessels||[]).find(v=>v.imo===b.vessel_imo)||(d.vessels||[]).find(v=>v.name===b.vessel)||null}
function dash(v,fmt){return v==null||v===''?'<span class="muted">n/a</span>':(fmt?fmt(v):esc(v))}
function driftTxt(shipEta,lineEta){
  if(!shipEta||!lineEta)return null;
  const d=(dt(shipEta)-dt(lineEta))/864e5;
  return {days:d,txt:Math.abs(d)<0.5?'Same day as the line':Math.abs(d).toFixed(1)+' days '+(d>0?'later':'earlier')+' than the line'};
}
function sameDest(b,v){
  const dest=((v.destination||'')+' '+(v.dest_locode||'')).toUpperCase().replace(/\s/g,'');
  return !!(b.pod_locode&&dest.includes(b.pod_locode.toUpperCase()));
}

function detVessel(d){
  const b=d.booking,v=vesselOf(d);
  if(!v)return '<div class="card"><div class="pad"><span class="muted">No vessel is known for this shipment yet.</span></div></div>';
  const hist=d.vessel_positions||[];
  const has=v.lat!=null&&v.position_ts;
  const eta=v.eta_predicted||v.eta_ais,dr=driftTxt(eta,b.eta_pod),toPod=sameDest(b,v);
  const tiles=`<div class="tiles">
    <div class="tile" style="--k:var(--${ageClass(v.age_h)==='crit'?'crit':ageClass(v.age_h)==='warn'?'warn':'ok'})"><div class="l">Last position</div><div class="v">${has?ageTxt(v.age_h)+' ago':'None'}</div><div class="s">${has?srcName(v.pos_src):'Not received yet'}</div></div>
    <div class="tile"><div class="l">Speed</div><div class="v">${v.speed_knots!=null?v.speed_knots+' kn':'n/a'}</div><div class="s">${esc(v.navstat_name||'')}</div></div>
    <div class="tile"><div class="l">Distance remaining</div><div class="v">${v.distance_remaining!=null?num(v.distance_remaining)+' nm':'n/a'}</div><div class="s">to ${esc(v.destination||'its destination')}</div></div>
    <div class="tile"><div class="l">Ship's own ETA</div><div class="v">${eta?fd(eta):'n/a'}</div><div class="s">${v.eta_predicted?'vendor prediction':'entered by the crew'}</div></div></div>`;
  const live=`<div class="card"><h3>Live status</h3><div class="pad"><div class="kv">
    <div><span>Position</span>${has?v.lat.toFixed(3)+', '+v.lon.toFixed(3):'n/a'}</div>
    <div><span>Source</span>${has?`<span class="tag ${v.pos_src==='SAT'?'warn':'ok'}">${esc(srcName(v.pos_src,v.pos_provider))}</span>`:'n/a'}</div>
    <div><span>Position time</span>${has?fdt(v.position_ts):'n/a'}</div>
    <div><span>Speed</span>${dash(v.speed_knots,x=>x+' knots')}</div>
    <div><span>Course over ground</span>${dash(v.course,x=>Math.round(x)+'&deg;')}</div>
    <div><span>Heading</span>${dash(v.heading,x=>Math.round(x)+'&deg;')}</div>
    <div><span>Navigation status</span>${dash(v.navstat_name)}</div>
    <div><span>Sea area</span>${dash(v.zone)}</div>
    <div><span>Emission control area</span>${v.eca==null?'<span class="muted">n/a</span>':v.eca?'<span class="tag warn">Inside an ECA</span>':'No'}</div>
    <div><span>Draught now</span>${dash(v.draught,x=>x+' m'+(v.max_draught?' of '+v.max_draught+' m max'+(v.load_pct?' (about '+Math.min(v.load_pct,100)+'% laden)':''):''))}</div></div>
    ${has&&v.age_h>=48?`<p class="err" style="margin:12px 0 0">This ship has not reported for ${ageTxt(v.age_h)}. Its AIS may be off or out of receiver range.</p>`:''}</div></div>`;
  const voy=`<div class="card"><h3>Voyage</h3><div class="pad"><div class="kv">
    <div><span>Heading for</span>${v.destination?destTxt(v):dash(v.destination)}${v.dest_name&&lettersOnly(v.dest_name)!==lettersOnly(v.destination)?' <span class="muted">(crew typed '+esc(v.destination)+')</span>':''}${v.dest_locode?' <span class="muted mono">'+esc(v.dest_locode)+'</span>':''}</div>
    <div><span>Is that your discharge port?</span>${v.destination?(toPod?'<span class="tag ok">Yes, '+esc(b.pod||'')+'</span>':'<span class="tag warn">No, a stop on the way</span>'):'<span class="muted">n/a</span>'}</div>
    <div><span>Ship's ETA (crew)</span>${dash(v.eta_ais,fdt)}</div>
    <div><span>Predicted ETA (vendor)</span>${dash(v.eta_predicted,fdt)}</div>
    <div><span>Line's ETA at ${esc(b.pod||'destination')}</span>${fdt(b.eta_pod)}</div>
    <div><span>Ship against the line</span>${toPod&&dr?`<span class="tag ${Math.abs(dr.days)>=3?'crit':Math.abs(dr.days)>=1?'warn':'ok'}">${dr.txt}</span>`:'<span class="muted">Compared only when the ship is bound for your discharge port</span>'}</div>
    <div><span>Distance remaining</span>${dash(v.distance_remaining,x=>num(x)+' nm')}</div>
    <div><span>Last port</span>${dash(v.last_port)}${v.last_port_locode?' <span class="muted mono">'+esc(v.last_port_locode)+'</span>':''}</div>
    <div><span>Left that port</span>${dash(v.last_departed,fdt)}</div>
    <div><span>Country</span>${dash(v.last_port_country)}</div></div></div></div>`;
  const ship=`<div class="card"><h3>The ship</h3><div class="pad"><div class="kv">
    <div><span>Name</span><b>${esc(v.name)}</b></div><div><span>IMO / MMSI</span><span class="mono">${esc(v.imo)} / ${esc(v.mmsi||'n/a')}</span></div>
    <div><span>Call sign</span>${dash(v.callsign)}</div><div><span>Flag</span>${dash(v.flag)}</div>
    <div><span>Type</span>${dash(v.vessel_type||v.type_name)}</div><div><span>Built</span>${dash(v.built,x=>x+(v.builder?' by '+esc(v.builder):''))}</div>
    <div><span>Owner</span>${dash(v.owner)}</div><div><span>Manager</span>${dash(v.manager)}</div>
    <div><span>Class society</span>${dash(v.class_society)}</div>
    <div><span>Size</span>${v.length_m?v.length_m+' m long, '+(v.beam_m||'?')+' m wide':'<span class="muted">n/a</span>'}</div>
    <div><span>Capacity</span>${v.teu?num(v.teu)+' TEU':'<span class="muted">n/a</span>'}${v.dwt?' &middot; '+num(v.dwt)+' DWT':''}</div>
    <div><span>Tonnage</span>${v.gt?num(v.gt)+' GT':'<span class="muted">n/a</span>'}${v.nt?' &middot; '+num(v.nt)+' NT':''}</div></div></div></div>`;
  const rows=hist.slice(0,40).map(p=>`<tr><td>${fdt(p.ts)}</td><td><span class="tag ${p.src==='SAT'?'warn':'ok'}">${p.src==='SAT'?'Satellite':'Terrestrial'}${p.provider==='datadocked'?' · Data Docked':''}</span></td><td class="mono">${p.lat.toFixed(3)}, ${p.lon.toFixed(3)}</td><td>${p.speed_knots!=null?p.speed_knots+' kn':''}</td><td>${p.heading!=null?Math.round(p.heading)+'&deg;':''}</td><td>${esc(NAVNAME[p.navstat]||'')}</td><td>${esc(p.zone||'')}</td><td>${esc(p.destination||'')}</td></tr>`).join('');
  const hst=`<div class="card"><h3>Position history<span class="r"><button class="btn sm" id="vPoll">Get a new position now (uses 1 call)</button> <a class="btn sm" href="/api/export/vessel_positions.csv">Export CSV</a></span></h3>
    <div class="wrap"><table><thead><tr><th>Time</th><th>Source</th><th>Position</th><th>Speed</th><th>Heading</th><th>Status</th><th>Sea area</th><th>Heading for</th></tr></thead><tbody>${rows||'<tr><td colspan="8" class="empty">No positions stored yet.</td></tr>'}</tbody></table></div>
    <p class="muted" style="font-size:12.5px;padding:0 16px 12px">Every position we receive is kept. They form the green track on the map.</p></div>`;
  return bestEtaBox(d.best_eta,b)+tiles+replayCard(hist)+legsCard(d)+portCallsCard(d)+`<div class="grid2">${live}${voy}</div><div class="grid2">${ship}<div></div></div>`+hst;
}
/* Track replay: plays back every stored position of the ship, oldest first. */
function replayCard(hist){
  if((hist||[]).length<2)return '<div class="card"><h3>Track replay</h3><div class="pad"><span class="muted">Needs at least two stored positions. One is added each time the ship is polled.</span></div></div>';
  return `<div class="card"><h3>Track replay<span class="r muted" style="font-size:12.5px" id="rpInfo"></span></h3><div class="pad">
    <div id="rpMap" style="height:340px;border-radius:10px;margin-bottom:10px"></div>
    <div class="bar" style="margin:0;align-items:center"><button class="btn pri" id="rpPlay">Play</button><input type="range" id="rpSlide" min="0" value="0" style="flex:1" aria-label="Position in the track">
    <select id="rpSpeed" aria-label="Speed"><option value="700">Slow</option><option value="350" selected>Normal</option><option value="120">Fast</option></select></div></div></div>`;
}
function bindReplay(d){
  const el=$('#rpMap');if(!el||typeof L==='undefined')return;
  const pts=[...(d.vessel_positions||[])].sort((a,b)=>a.ts<b.ts?-1:1);if(pts.length<2)return;
  const m=drawMap(el,[],{fit:false,key:'replay'});if(!m)return;
  const ll=pts.map(p=>[p.lat,p.lon]);
  L.polyline(ll,{color:'#9fb0c8',weight:3,dashArray:'4 6'}).addTo(m);m.fitBounds(ll,{padding:[30,30],maxZoom:7});
  const done=L.polyline([ll[0]],{color:'#0b6b5d',weight:4}).addTo(m);
  const mk=L.marker(ll[0],{icon:shipIcon(pts[0].heading||pts[0].course,'#0b6b5d')}).addTo(m);
  const sl=$('#rpSlide'),btn=$('#rpPlay');sl.max=pts.length-1;
  const show=i=>{const p=pts[i];done.setLatLngs(ll.slice(0,i+1));mk.setLatLng(ll[i]);mk.setIcon(shipIcon(p.heading||p.course,'#0b6b5d'));sl.value=i;
    $('#rpInfo').textContent=fdt(p.ts)+(p.speed_knots!=null?' \u00b7 '+p.speed_knots+' kn':'')+' \u00b7 '+(p.src==='SAT'?'satellite':'terrestrial')+' ('+(i+1)+' of '+pts.length+')'};
  let timer=null;const stop=()=>{clearInterval(timer);timer=null;btn.textContent='Play'};
  btn.onclick=()=>{if(timer){stop();return}
    if(+sl.value>=pts.length-1)show(0);btn.textContent='Pause';
    timer=setInterval(()=>{const n=+sl.value+1;if(n>=pts.length){stop();return}show(n)},+$('#rpSpeed').value)};
  $('#rpSpeed').onchange=()=>{if(timer){stop();btn.click()}};
  sl.oninput=()=>{stop();show(+sl.value)};
  show(0);
}
const NAVNAME={0:'Under way (engine)',1:'At anchor',2:'Not under command',3:'Restricted manoeuvrability',4:'Constrained by draught',5:'Moored',6:'Aground',7:'Fishing',8:'Under way (sailing)',15:'Not defined'};

function bindVessel(d,reload){
  bindReplay(d);
  const v=vesselOf(d),btn=$('#vPoll');if(!btn||!v)return;
  btn.onclick=()=>confirmBox('Get a new position?','This asks the vessel data vendor about <b>'+esc(v.name)+'</b> and uses one paid call from your plan, unless nothing is newer.',async()=>{
    btn.disabled=true;try{const r=await post('/api/vessels/poll',{imo:v.imo});toast(r.new_position?'New position stored':'Nothing newer yet',r.new_position?'good':'');reload()}catch(e){toast(e.message,'bad');btn.disabled=false}},'Get position');
}

/* ---------- fleet page ---------- */
function ddCard(a){
  const d=a&&a.datadocked;if(!d||!d.configured)return '';
  const k=d.credits!=null&&d.credits<=d.reserve_credits?1:Math.min(d.stretch||1,20),h=x=>Math.round(x*k*10)/10+' h';
  return `<div class="card"><h3>Ship positions: Data Docked (main source)</h3><div class="pad"><div class="kv">
    <div><span>Credits left</span><b>${d.credits==null?'n/a':num(d.credits)}</b> <span class="muted">(1 credit per ship per check; automatic checks stop at ${num(d.reserve_credits)})</span></div>
    <div><span>Ships near a port are checked every</span>${h(d.near_port_hours)}</div>
    <div><span>Other ships every</span>${h(d.normal_hours)}</div>
    <div><span>Ships far out at sea every</span>${h(d.far_hours)} <span class="muted">(coastal receivers cannot see them; the map estimates their position)</span></div>
    <div><span>Period ends</span>${d.period_end?fd(d.period_end):'n/a'}</div></div>
    ${d.blocked?`<p class="err" style="margin:12px 0 0">Data Docked is stopped: ${esc(d.blocked)}</p>`:''}
    ${d.credits!=null&&d.credits<=d.reserve_credits?`<p class="err" style="margin:12px 0 0">Too few credits for automatic checks (${d.credits}). Zylalabs stays the main source until the Data Docked plan is active.</p>`:''}
    ${d.stretch>1.05&&k>1?`<p class="muted" style="margin:12px 0 0">Gaps are stretched x${d.stretch} so the credits last to the end of the period.</p>`:''}</div></div>`;
}
function quotaCard(a){
  if(!a)return '';
  if(!a.configured)return '<div class="card"><div class="pad"><span class="tag warn">Vessel data off</span> Add ZYLALABS_API_KEY to the .env file to get live ship positions.</div></div>';
  if(!a.zylalabs_configured)return '';
  const pct=a.limit?Math.round(100*(a.limit-(a.remaining==null?a.limit:a.remaining))/a.limit):0;
  return `<div class="card"><h3>Zylalabs${a.datadocked&&a.datadocked.configured&&a.datadocked.credits>a.datadocked.reserve_credits?' (satellite backup: only ships no coastal receiver has seen for 3 days)':''}</h3><div class="pad"><div class="kv">
    <div><span>Calls left this period</span><b>${a.remaining==null?'n/a':num(a.remaining)}</b> of ${a.limit||'n/a'} <span class="muted">(${pct}% used)</span></div>
    <div><span>Each ship is checked at most every</span>${a.gap_minutes>=120?Math.round(a.gap_minutes/60)+' hours':a.gap_minutes+' minutes'}</div>
    <div><span>Ships being followed</span>${a.active_vessels}</div><div><span>Period ends</span>${a.period_end?fd(a.period_end):'n/a'}</div></div>
    ${a.blocked?`<p class="err" style="margin:12px 0 0">Polling is stopped: ${esc(a.blocked)}</p>`:''}
    <p class="muted" style="font-size:12.5px;margin:12px 0 0">The gap stretches by itself so the calls last until the period ends. Asking for something not newer than an hour is free.</p></div></div>`;
}
page(/^#\/vessels$/,'vessels',async quiet=>{
  const [r,cmp,ms]=await Promise.all([api('/api/vessels'),api('/api/eta-compare'),api('/api/vessels/missing')]);const vs=r.vessels;
  const act=vs.filter(v=>v.active),oth=vs.filter(v=>!v.active&&v.lat!=null);
  const vesLast=Object.values((r.api||{}).last_poll||{}).sort().pop()||null;   // newest Zylalabs poll of any ship
  const row=v=>`<tr><td><b>${esc(v.name)}</b><span class="sub mono">IMO ${esc(v.imo)}</span></td><td>${v.bookings.map(x=>`<span class="mono">${esc(x)}</span>`).join('<br>')||'<span class="muted">none open</span>'}</td>
    <td>${v.lat!=null?`<span class="tag ${ageClass(v.age_h)}">${ageTxt(v.age_h)} ago</span><span class="sub">${esc(srcName(v.pos_src,v.pos_provider))}</span>`:'<span class="muted">No position</span>'}</td>
    <td>${v.lat!=null?v.lat.toFixed(2)+', '+v.lon.toFixed(2)+'<span class="sub">'+esc(v.zone||'')+'</span>':''}</td>
    <td>${v.speed_knots!=null?v.speed_knots+' kn':''}<span class="sub">${esc(v.navstat_name||'')}</span></td>
    <td>${destTxt(v)}<span class="sub">${(()=>{const e=v.eta_predicted||v.eta_ais;if(!e)return'';const old=dt(e)<Date.now()-864e5;return (v.eta_predicted?'predicted ':'ship ETA ')+fdt(e)+(old?' <span class="tag warn">out of date</span>':'')})()}</span></td>
    <td>${v.distance_remaining!=null?num(v.distance_remaining)+' nm':''}</td><td>${esc(v.last_port||'')}<span class="sub">${v.last_departed?'left '+fdt(v.last_departed):''}</span></td>
    <td>${esc(v.flag||'')}<span class="sub">${v.teu?num(v.teu)+' TEU':''}</span></td></tr>`;
  const head='<thead><tr><th>Ship</th><th>Shipments</th><th>Last position</th><th>Where</th><th>Speed, status</th><th>Heading for</th><th>To go</th><th>Last port</th><th>Flag, size</th></tr></thead>';
  setView(`<div class="bar" style="justify-content:space-between"><h2 class="pg" style="margin:0">Vessels</h2><div style="display:flex;align-items:center;gap:12px"><span class="muted" id="vesUpd" title="${vesLast?esc(fdt(vesLast)):''}">${vesLast?'Last updated '+ago(vesLast)+' &middot; '+fdt(vesLast):'Not refreshed yet'}</span><button class="btn pri" id="vesRefresh" title="Fetch the latest position of every ship now. Uses one Zylalabs credit per ship.">Refresh vessels</button></div></div><p class="pgsub">Every ship carrying one of your shipments, from its own AIS signal. Click a shipment to see the full ship page.</p>
    ${missingCard(ms.ships,ms.auto)}${unreadCard(r.unread_destinations||[])}${ddCard(r.api)}${quotaCard(r.api)}
    <div class="card"><h3>Track a vessel without a booking</h3><div class="pad"><p class="muted" style="margin:0 0 10px">For bulk or break-bulk cargo with no container booking. Only the ship's position is tracked; nothing is asked from the container vendor.</p>
      <div class="bar" style="margin:0"><input id="voName" placeholder="Ship name, e.g. COSMIC OAK" style="min-width:200px"><input id="voImo" placeholder="IMO (7 digits)" style="width:140px"><input id="voMmsi" placeholder="MMSI (9 digits)" style="width:150px"><input id="voPol" placeholder="Loading port (optional)" style="width:170px"><input id="voPod" placeholder="Destination (optional)" style="width:170px"><button class="btn pri" id="voAdd">Add vessel</button></div></div></div>${etaCompareCard(cmp)}
    <div class="card"><h3>Ships carrying ongoing shipments (${act.length})</h3><div class="wrap"><table>${head}<tbody>${act.map(row).join('')||'<tr><td colspan="9" class="empty">No ships yet. Add a shipment and sync.</td></tr>'}</tbody></table></div></div>
    ${oth.length?`<div class="card"><h3>Other ships seen before (${oth.length})</h3><div class="wrap"><table>${head}<tbody>${oth.map(row).join('')}</tbody></table></div></div>`:''}
    <div class="bar"><a class="btn" href="/api/export/vessel_positions.csv">Export all stored positions CSV</a></div>`);
  bindUnread(r.unread_destinations||[]);
  $('#voAdd').onclick=async()=>{const bt=$('#voAdd');bt.disabled=true;
    try{const x=await post('/api/vessels/track',{name:$('#voName').value,imo:$('#voImo').value,mmsi:$('#voMmsi').value,pol:$('#voPol').value,pod:$('#voPod').value});
      toast(x.name+' added. Its position comes with the next vessel refresh.','good');route(true)}catch(e){toast(e.message,'bad');bt.disabled=false}};
  $('#vesRefresh').onclick=async()=>{const b=$('#vesRefresh');b.disabled=true;b.innerHTML='<span class="sp"></span> Refreshing vessels';
    try{const x=await post('/api/vessels/refresh',{});const er=(x.errors||[]).length;
      toast('Vessels: '+(x.polled||0)+' of '+(x.vessels||0)+' polled, '+(x.new_positions||0)+' new positions'+(er?', '+er+' failed':'')+(x.remaining!=null?'. '+x.remaining+' credits left':''),er&&!x.polled?'bad':'good')}
    catch(e){toast(e.message,'bad')}
    b.disabled=false;b.textContent='Refresh vessels';route(true)};
  const al=$('#autoLookup');if(al)al.onclick=async()=>{al.disabled=true;al.textContent='Looking up...';
    try{const x=await post('/api/vessels/auto',{});toast(x.saved.length?x.saved.length+' ship(s) found and saved':'No ship could be resolved automatically',x.saved.length?'good':'bad');route(true)}
    catch(e){toast(e.message,'bad');al.disabled=false;al.textContent='Try automatic lookup'}};
  $$('[data-ship-save]').forEach(b=>b.onclick=async()=>{const row=b.closest('tr'),n=b.dataset.shipSave;
    const imo=$('.sh-imo',row).value.trim(),mmsi=$('.sh-mmsi',row).value.trim();
    b.disabled=true;b.textContent='Checking...';
    try{const x=await post('/api/vessels/ids',{name:n,imo,mmsi});toast(n+' saved'+(x.confirmed_as?' (confirmed as '+x.confirmed_as+')':'')+'. It is tracked from the next refresh.','good');route(true)}
    catch(e){toast(e.message,'bad');b.disabled=false;b.textContent='Check and save'}});
});

/* ships on open shipments that have no IMO/MMSI yet: they cannot be tracked until someone adds the numbers */
const lettersOnly=s=>String(s||'').toUpperCase().split('').filter(ch=>ch>='A'&&ch<='Z').join('');
/* destinations the reader could not turn into a port: teach it once, every ship that writes the same text is then read */
function unreadCard(list){
  if(!list.length)return '';
  return `<div class="card" style="border-color:var(--warn)"><h3>Destinations not recognised (${list.length})</h3>
    <p class="muted" style="margin:0 14px 8px;font-size:12.5px">The crew typed something the dashboard cannot read as a port. Type the 5-letter port code it means (for example GHTEM for Tema, INCCU for Kolkata) and press Save. From then on, every ship that types the same text is read correctly.</p>
    <div class="wrap"><table><thead><tr><th>Ship</th><th>Crew typed</th><th>Port code it means</th><th></th></tr></thead><tbody>${list.map((u,i)=>`<tr><td><b>${esc(u.name)}</b></td><td class="mono">${esc(u.destination)}</td>
      <td><input id="da${i}" maxlength="6" placeholder="e.g. GHTEM" style="width:110px;text-transform:uppercase" value="${esc(u.dest_locode||'')}"></td>
      <td><button class="btn sm" data-da="${i}">Save</button></td></tr>`).join('')}</tbody></table></div></div>`;
}
function bindUnread(list){
  $$('[data-da]').forEach(b=>b.onclick=async()=>{const u=list[+b.dataset.da];b.disabled=true;
    try{const r=await post('/api/destinations/alias',{raw:u.destination,code:$('#da'+b.dataset.da).value});toast('Saved: "'+u.destination+'" = '+(r.name||r.code));route(true)}
    catch(e){toast(e.message,'bad');b.disabled=false}});
}
function missingCard(ships,auto){
  if(!ships.length)return `<div class="card"><div class="pad" style="display:flex;gap:10px;align-items:center"><span class="tag ok">All set</span><span class="muted">Every ship on an ongoing shipment has its IMO and MMSI, so each can be tracked.</span></div></div>`;
  return `<div class="card" style="border-color:var(--warn)"><h3>Ships that cannot be tracked yet (${ships.length})<span class="r muted" style="font-size:12.5px">add their numbers once and they are tracked from then on${auto?` <button class="btn sm" id="autoLookup">Try automatic lookup</button>`:''}</span></h3>
    <p class="muted" style="margin:0 14px 8px;font-size:12.5px">The container vendor gives the ship's name only. Find the IMO (7 digits) and MMSI (9 digits) for this exact ship, for example on a ship-tracking website, and type them in. They are checked against the position service before they are saved, and nothing is saved if they belong to another ship.</p>
    <div class="wrap"><table><thead><tr><th>Ship</th><th>Shipments</th><th>IMO</th><th>MMSI</th><th></th></tr></thead><tbody>
    ${ships.map(s=>`<tr><td><b>${esc(s.name)}</b><span class="sub">${s.voyage?'voyage '+esc(s.voyage):''}</span>${s.lookup?`<span class="sub" style="max-width:260px;white-space:normal">Automatic lookup: ${esc(s.lookup.note)}</span>`:''}</td><td>${s.bookings.map(x=>`<span class="mono">${esc(x)}</span>`).join('<br>')}</td>
      <td><input class="sh-imo" inputmode="numeric" maxlength="7" placeholder="9245770" value="${esc(s.imo_hint||'')}" style="width:110px"></td>
      <td><input class="sh-mmsi" inputmode="numeric" maxlength="9" placeholder="220164000" style="width:130px"></td>
      <td><button class="btn sm pri" data-ship-save="${esc(s.name)}">Check and save</button></td></tr>`).join('')}</tbody></table></div></div>`;
}

function etaCompareCard(c){
  const s=c.summary,kindTag={agree:'ok',differ:'warn',arrived:'ok',elsewhere:'',stale:'warn',none:''};
  const score=s.winner?`<p style="margin:0 0 12px"><b>Measured against real arrivals:</b> the ship's ETA was off by ${s.ship_mean_abs_error_days} days on average, the line's by ${s.line_mean_abs_error_days} days. The <b>${s.winner}</b> was closer (${s.scored_points} estimates scored).</p>`
    :`<p class="muted" style="margin:0 0 12px">No ship has arrived since tracking began, so nobody is scored yet. Every position and ETA change is stored, and each estimate is scored automatically against the real arrival time.</p>`;
  return `<div class="card"><h3>Line ETA against the ship's own ETA<span class="r muted" style="font-size:12.5px">${s.comparable_now} of ${s.bookings} comparable now</span></h3><div class="pad">${score}</div>
    <div class="wrap"><table><thead><tr><th>Shipment</th><th>Route</th><th>Line's ETA</th><th>Ship heading for</th><th>Ship's ETA</th><th>Verdict</th></tr></thead><tbody>
    ${c.bookings.map(r=>`<tr><td><a href="#/shipments/${r.booking_id}/vessel" class="mono">${esc(r.booking_no)}</a><span class="sub">${esc(r.vessel)}</span></td>${routeCell(r.pol,r.pod)}
      <td>${r.line_eta?fdt(r.line_eta):'<span class="muted">n/a</span>'}<span class="sub">${r.line_changes?'changed '+r.line_changes+' times':'not changed yet'}</span></td>
      <td>${esc(r.ship_destination||'n/a')}</td><td>${r.ship_eta?fdt(r.ship_eta):'<span class="muted">n/a</span>'}<span class="sub">${r.ship_eta_kind==='predicted'?'vendor prediction':r.ship_eta_kind==='crew'?'entered by the crew':''}</span></td>
      <td><span class="tag ${kindTag[r.kind]||''}">${r.kind==='agree'?'Agree':r.kind==='differ'?'Differ':r.kind==='arrived'?'Arrived':r.kind==='stale'?'Stale destination':'Not comparable'}</span><span class="sub">${esc(r.verdict)}</span></td></tr>`).join('')||'<tr><td colspan="6" class="empty">No ships yet.</td></tr>'}</tbody></table></div></div>`;
}

/* port calls: what the line reported next to what the ship's own AIS shows */
function portCallsCard(d){
  const pc=d.port_calls||[];
  if(!pc.length)return '';
  const gap=(a,b)=>a&&b?(dt(b)-dt(a))/36e5:null;
  const cell=(line,ais,exp)=>{
    let h=`${line?fdt(line):exp?'<span class="muted">expected '+fdt(exp)+'</span>':'<span class="muted">n/a</span>'}`;
    if(ais){const g=gap(line,ais);h+=`<span class="sub">ship's AIS: ${fdt(ais)}${g!=null&&Math.abs(g)>=6?` <span class="tag warn">${g>0?'+':''}${Math.round(g)} h from the line</span>`:''}</span>`}
    return h};
  return `<div class="card"><h3>Port calls<span class="r muted" style="font-size:12.5px">line's reports next to the ship's own AIS</span></h3><div class="wrap"><table><thead><tr><th>Port</th><th>Arrived</th><th>Boxes loaded or discharged</th><th>Left</th><th>Time in port</th></tr></thead><tbody>
    ${pc.map(p=>`<tr><td><b>${esc(p.port)}</b><span class="sub">${esc(p.role)} ${p.state==='in_port'?'<span class="tag acc">ship is here now</span>':p.state==='expected'?'<span class="tag">expected</span>':''}</span></td>
      <td>${p.role==='Port of loading'?'<span class="muted">n/a</span>':cell(p.line_arrived||p.line_discharged,p.ais_first_near,p.line_arrival_expected)}</td>
      <td>${p.line_loaded?'Loaded '+fdt(p.line_loaded):''}${p.line_discharged?'Discharged '+fdt(p.line_discharged):''}${!p.line_loaded&&!p.line_discharged?'<span class="muted">none yet</span>':''}<span class="sub">${p.boxes?p.boxes+' containers':''}</span></td>
      <td>${cell(p.line_departed,p.ais_departed,p.line_departure_expected)}</td>
      <td>${p.hours_in_port!=null?(p.hours_in_port>=48?(p.hours_in_port/24).toFixed(1)+' days':Math.round(p.hours_in_port)+' h'):'<span class="muted">n/a</span>'}</td></tr>`).join('')}</tbody></table></div></div>`;
}

function legsCard(d){
  const L=d.legs||[];
  if(!L.length)return '';
  const eta=(o,label)=>{
    if(!o)return '';
    return `<span class="sub">${label}: <b>${fdt(o.eta)}</b> (${o.distance_nm.toLocaleString()} nm at ${o.speed_knots} kn, from a fix ${o.fix_age_h<1?'under an hour':Math.round(o.fix_age_h)+' h'} old)</span>`};
  return `<div class="card"><h3>Vessel on each leg<span class="r muted" style="font-size:12.5px">our own ETA is distance left by sea lane divided by the ship's recent speed</span></h3><div class="wrap"><table><thead><tr><th>Leg</th><th>Vessel and voyage</th><th>Status</th><th>Our ETA from distance and speed</th></tr></thead><tbody>
  ${L.map(l=>{
    const a=l.own_eta_ais_dest;
    return `<tr><td><b>${esc(l.from)}</b> to <b>${esc(l.to)}</b><span class="sub">${l.route_nm.toLocaleString()} nm by sea</span></td>
    <td>${l.vessel?`<b>${esc(l.vessel)}</b><span class="sub">voyage ${esc(l.voyage||'n/a')}</span>`:'<span class="muted">vessel not named yet</span>'}${l.note?`<span class="sub"><span class="tag warn">${esc(l.note)}</span></span>`:''}</td>
    <td>${l.status==='done'?'<span class="tag">done</span>'+(l.arrived?`<span class="sub">arrived ${fdt(l.arrived)}</span>`:''):l.status==='active'?'<span class="tag acc">at sea</span>'+(l.arrival_expected?`<span class="sub">line expects ${fdt(l.arrival_expected)}</span>`:''):'<span class="tag">planned</span>'+(l.arrival_expected?`<span class="sub">line expects ${fdt(l.arrival_expected)}</span>`:'')}</td>
    <td>${l.status!=='active'?'<span class="muted">n/a</span>':(l.own_eta?eta(l.own_eta,'to '+esc(l.to)):'<span class="muted">no recent ship position</span>')}
      ${a?eta(a,'to '+esc(a.port)+' (where the ship says it is heading)')+(a.vendor_eta?`<span class="sub">vendor says ${fdt(a.vendor_eta)}${a.vendor_nm?' / '+Math.round(a.vendor_nm).toLocaleString()+' nm':''}</span>`:''):''}</td></tr>`}).join('')}
  </tbody></table></div><p class="muted" style="margin:8px 4px 0;font-size:12.5px">An ETA by distance and speed assumes the ship sails straight to the port without slowing or stopping, and is to the port, not the berth. Treat it as the earliest realistic arrival.</p></div>`;
}
