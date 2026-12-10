"use strict";
/* Pages: Containers, Map, Alerts, Add / Import, Analytics, Settings. */

/* ---------------- Containers ---------------- */
const CT={q:'',status:'all',line:'all',issues:false,closed:false};
page(/^#\/containers$/,'containers',async quiet=>{
  const cn=await api('/api/containers');
  if(Q.q!==undefined&&!quiet)CT.q=Q.q;
  const cst=c=>(!c.status||/^in_transit$/i.test(c.status))?stLabel(c.booking_status||'Not started'):(CSTATUS[c.status]||c.status);   // vendor sends a bare IN_TRANSIT for every box
  const statuses=[...new Set(cn.map(cst))],lines=[...new Set(cn.map(c=>c.liner).filter(Boolean))];
  const draw=()=>{
    const q=CT.q.toLowerCase();
    const rows=cn.filter(c=>(CT.closed||!c.closed)&&(CT.status==='all'||cst(c)===CT.status)&&(CT.line==='all'||c.liner===CT.line)&&(!CT.issues||c.holds.length||c.fees.length)&&
      (!q||[c.container_no,c.booking_no,c.liner,c.pod,c.pol,c.vessel,c.seal].join(' ').toLowerCase().includes(q)));
    $('#cbody').innerHTML=rows.map(c=>`<tr class="click ${c.closed?'closed':''}" data-go="${c.booking_id}"><td><span class="mono">${esc(c.container_no)}</span><span class="sub">${esc((c.size||'')+' '+(c.ctype||''))}</span></td>
      <td>${esc(c.booking_no)}</td>${routeCell(c.pol,c.pod)}<td>${esc(c.liner||'')}</td>
      <td><span class="pill ${statusClass(c.booking_status)}">${esc(cst(c))}</span></td>
      <td>${esc(c.vessel||'')}<span class="sub">${esc(c.voyage||'')}</span></td><td>${fd(c.eta_pod)}</td>
      <td>${c.holds.length?'<span class="tag crit">Hold: '+esc(c.holds.join(', '))+'</span> ':''}${c.fees.length?'<span class="tag warn">Fees due</span> ':''}${c.pickup_lfd?'Last free day '+fd(c.pickup_lfd):c.available?'<span class="tag ok">Ready</span>':'<span class="muted">Not yet</span>'}</td></tr>`).join('')||'<tr><td colspan="8" class="empty">No containers match.</td></tr>';
    $('#ccount').textContent=rows.length+' of '+cn.length+' containers';
    $$('#cbody [data-go]').forEach(r=>r.onclick=()=>location.hash='#/shipments/'+r.dataset.go+'/containers');
  };
  setView(`<h2 class="pg">Containers</h2><p class="pgsub" id="ccount"></p>
    <div class="bar"><input type="search" id="cq" placeholder="Filter by container, shipment, line, port, vessel" value="${esc(CT.q)}" style="flex:1;min-width:220px;max-width:420px">
      <select id="cs" aria-label="Status"><option value="all">All statuses</option>${statuses.map(s=>`<option value="${esc(s)}" ${CT.status===s?'selected':''}>${esc(CSTATUS[s]||s)}</option>`).join('')}</select>
      <select id="cl" aria-label="Line"><option value="all">All lines</option>${lines.map(l=>`<option ${CT.line===l?'selected':''}>${esc(l)}</option>`).join('')}</select>
      <label style="display:flex;gap:6px;align-items:center;margin:0;font-weight:500"><input type="checkbox" id="ci" ${CT.issues?'checked':''}> Only holds or fees</label>
      <label style="display:flex;gap:6px;align-items:center;margin:0;font-weight:500"><input type="checkbox" id="cc" ${CT.closed?'checked':''}> Show stopped</label>
      <span class="grow"></span><a class="btn" href="/api/export/containers.csv">Export CSV</a></div>
    <div class="card"><div class="wrap"><table><thead><tr><th>Container</th><th>Shipment</th><th>Route</th><th>Line</th><th>Status</th><th>Vessel</th><th>ETA</th><th>Holds, fees, pickup</th></tr></thead><tbody id="cbody"></tbody></table></div></div>`);
  $('#cq').oninput=e=>{CT.q=e.target.value;draw()};$('#cs').onchange=e=>{CT.status=e.target.value;draw()};$('#cl').onchange=e=>{CT.line=e.target.value;draw()};
  $('#ci').onchange=e=>{CT.issues=e.target.checked;draw()};$('#cc').onchange=e=>{CT.closed=e.target.checked;draw()};
  draw();
});

/* ---------------- Map ---------------- */
page(/^#\/map$/,'map',async quiet=>{
  const mp=await api('/api/map');
  const est=mp.bookings.some(b=>b.position&&b.position.source==='estimated');
  setView(`<div class="bar" style="justify-content:space-between"><h2 class="pg" style="margin:0">Map</h2><a class="btn pri" href="#/globe">View in 3D globe</a></div><p class="pgsub">${mp.bookings.length} ongoing shipments. ${mp.live_vessel_positions?'Real AIS positions where available; the rest are estimated.':'Ship positions are estimated from sailing times and the sea route.'}</p>
    <div class="mapchips" id="mchips"></div>
    <div class="grid2" style="grid-template-columns:300px 1fr;align-items:start"><div class="card maplist" id="mlist">${mp.bookings.map(b=>`<div data-b="${b.id}"><span class="mono">${esc(b.booking_no)}</span> <span class="pill ${statusClass(b.status)}">${esc(b.status||'')}</span><span class="sub">${esc(b.pol||'')} &rarr; ${esc(b.pod||'')}</span><span class="sub">${esc(b.vessel||'')} ${esc(b.voyage||'')} &middot; ETA ${fd(b.eta)}</span>
      <span class="sub">${b.position?(b.position.source==='ais'?srcName(b.position.src,b.position.provider)+', '+ageTxt(b.position.age_h)+' old':'Estimated position')+(b.position.nm_left?', '+num(b.position.nm_left)+' nm to go':''):b.vessel_live?'Last heard '+ageTxt(b.vessel_live.age_h)+' ago':'Not at sea'}</span></div>`).join('')||'<div class="empty">No shipments yet</div>'}</div>
      <div class="card" style="margin:0"><div class="mapbox tall" id="bigmap"></div><div class="mapnote">${mapLegend(est)}</div></div></div>`);
  let m=null,flt='all',full=localStorage.getItem('mapFullRoutes')==='1';
  const stOf=b=>b.status||'Not started',kinds=[...new Set(mp.bookings.map(stOf))];
  const paint=keep=>{
    const list=mp.bookings.filter(b=>flt==='all'||(flt==='crit'?!!(b.issues&&b.issues.crit):flt==='warn'?!!(b.issues&&!b.issues.crit):stOf(b)===flt));
    $('#mchips').innerHTML=[['all','All ('+mp.bookings.length+')',null],['crit','Critical ('+mp.bookings.filter(b=>b.issues&&b.issues.crit).length+')','#d92d20'],['warn','Warnings only ('+mp.bookings.filter(b=>b.issues&&!b.issues.crit).length+')','#b85f06'],...kinds.map(k=>[k,stLabel(k)+' ('+mp.bookings.filter(b=>stOf(b)===k).length+')',STC[k]||'#0284c7'])].map(([k,l,c])=>`<button class="chip ${flt===k?'on':''}" data-f="${esc(k)}">${c?`<i style="background:${c}"></i>`:''}${esc(l)}</button>`).join('')+
      `<span class="grow"></span><button class="chip ${full?'on':''}" id="mfull" title="Draw every shipment's whole route, port by port, including shipments that have arrived">Show all full routes</button>`;
    $$('#mchips [data-f]').forEach(c=>c.onclick=()=>{flt=c.dataset.f;paint(false)});
    $('#mfull').onclick=()=>{full=!full;localStorage.setItem('mapFullRoutes',full?'1':'0');paint(true)};
    $$('#mlist [data-b]').forEach(r=>r.style.display=list.some(b=>b.id==r.dataset.b)?'':'none');
    m=drawMap($('#bigmap'),list,{keep,key:'big',allRoutes:full});
  };
  paint(true);
  $$('#mlist [data-b]').forEach(r=>r.onclick=()=>{const b=mp.bookings.find(x=>x.id==r.dataset.b);if(!m||!b)return;
    if(m.select)m.select(b.id);
    if(b.route&&b.route.length>1)m.fitBounds(b.route,{padding:[40,40]});else if(b.position)m.flyTo([b.position.lat,b.position.lon],5)});
});

/* ---------------- Alerts ---------------- */
let ALERT_TAB='open';
page(/^#\/alerts$/,'alerts',async quiet=>{
  const al=await api('/api/alerts?status='+ALERT_TAB);
  const draw=()=>route(true);
  const crit=al.filter(a=>a.severity==='crit').length;
  setView(`<h2 class="pg">Alerts</h2><p class="pgsub">Problems the rules found. Each one is emailed once and cleared automatically when the problem goes away.</p>
    <div class="bar">${[['open','Open'],['resolved','Resolved'],['all','All']].map(([k,l])=>`<button class="chip ${ALERT_TAB===k?'on':''}" data-t="${k}">${l}</button>`).join('')}<span class="grow"></span>
      <button class="btn" id="aCheck">Check now</button><button class="btn" id="aMail">Check and email new alerts</button><a class="btn" href="/api/export/alerts.csv">Export CSV</a></div>
    <div class="card"><div class="pad">${al.length?al.map(a=>alertCard(a,null,true)).join(''):'<div class="empty">No alerts here.</div>'}</div></div>
    <p class="muted" style="font-size:12.5px">Rules and thresholds are on the <a href="#/settings">Settings</a> page. ${ALERT_TAB==='open'?crit+' critical.':''}</p>`);
  $$('[data-t]').forEach(c=>c.onclick=()=>{ALERT_TAB=c.dataset.t;draw()});
  bindAlerts(al,draw);
  $('#aCheck').onclick=async()=>{const r=await post('/api/alerts/run',{});toast(r.new+' new, '+r.resolved+' resolved','good');draw()};
  $('#aMail').onclick=async()=>{const s=await api('/api/settings');const to=(s.email.to||[]).join(', ')||'nobody (no recipients set)';
    confirmBox('Email new alerts?','This runs the checks and then sends any alerts that have not been emailed yet to <b>'+esc(to)+'</b> ('+esc(s.email.mode)+' mode).',async()=>{const r=await post('/api/alerts/run',{send:true});toast(r.email,'good');draw()},'Send');};
});

/* ---------------- Add / Import ---------------- */
page(/^#\/add$/,'add',async quiet=>{
  if(quiet)return;
  const [st,tr]=await Promise.all([api('/api/settings'),api('/api/tracking')]);
  const lines=Object.keys(st.scac_map||{});
  const f=(id,label,type='text',extra='',full)=>`<div class="${full?'full':''}"><label for="${id}">${label}</label><input id="${id}" type="${type}" ${extra}></div>`;
  setView(`<h2 class="pg">Add / Import</h2><p class="pgsub">Type a booking number, or load your report. The shipping line, ports, ships, dates and containers are all fetched automatically.</p>
    <div class="grid2"><div class="card"><h3>Add one shipment</h3><div class="pad"><form id="addForm" class="form">
      ${f('a_booking_no','Booking number *','text','required',1)}
      <details class="full"><summary class="muted" style="cursor:pointer">More (optional): shipping line, B/L, containers</summary><div class="form" style="margin-top:10px">
      ${f('a_bl_no','B/L number (optional)')}
      <div><label for="a_liner">Shipping line</label><select id="a_liner"><option value="">Detect automatically</option>${lines.map(l=>`<option>${esc(l)}</option>`).join('')}<option value="__other">Other (enter code)</option></select></div>
      <div id="scacBox" hidden><label for="a_scac">Line code (SCAC)</label><input id="a_scac" maxlength="5" placeholder="e.g. HDMU"></div>
      ${f('a_container_nos','Container numbers (optional, comma separated)','text','',1)}</div></details>
      <div class="full"><button class="btn pri">Add shipment</button></div></form></div></div>
    <div class="card"><h3>Import your report</h3><div class="pad"><div class="drop" id="drop"><p style="margin-top:0">Drop your Container Tracking Report here (.xlsx or .csv)</p><input type="file" id="file" accept=".xlsx,.csv"><p class="muted" style="font-size:12.5px;margin-bottom:0">Totals rows are skipped. Only booking, line, B/L and container numbers are read; everything else in the file is ignored.</p></div>
      <p><a href="/api/template.xlsx">Download the Excel template</a> with the columns the system reads.</p><div id="impResult"></div></div></div></div>
    <div class="card"><h3>Add vessel-only shipments in bulk</h3><div class="pad"><p class="muted" style="margin:0 0 8px">For bulk or break-bulk cargo with no container booking. One ship per line: its IMO (7 digits) and/or MMSI (9 digits). The ship's name and the missing number are fetched automatically (free), and each ship is then tracked from its own AIS signal.</p>
      <textarea id="bulkV" rows="6" style="width:100%;font-family:var(--mono,monospace)" placeholder="9353747 305510000&#10;9245770&#10;563195300"></textarea>
      <div class="bar" style="margin:8px 0 0"><button class="btn pri" id="bulkVAdd">Add ships</button><span class="muted" id="bulkVCount"></span></div><div id="bulkVRes"></div></div></div>
    <div class="card"><h3>Vendor tracking status<span class="r"><button class="btn sm" id="tSync">Refresh all from shipping lines</button></span></h3><div class="wrap"><table><thead><tr><th>Shipment</th><th>Route</th><th>Line</th><th>Tracking status</th><th>Registered</th><th>Last vendor check</th><th></th></tr></thead><tbody>
      ${tr.map(t=>`<tr class="${t.closed?'closed':''}"><td><a href="#/shipments/${t.id}">${esc(t.booking_no)}</a></td>${routeCell(t.pol,t.pod)}<td>${esc(t.liner||'')} <span class="muted mono">${esc(t.scac||'')}</span></td>
      <td>${t.closed?'<span class="tag">Stopped</span>':t.provider_ref?`<span class="tag ${t.status==='failed'?'crit':'ok'}">${esc(t.status||'tracking')}</span>`:'<span class="tag warn">Not registered yet</span>'}${t.failed_reason?'<span class="sub">'+esc(t.failed_reason)+'</span>':''}</td>
      <td>${fdt(t.registered_at)}</td><td>${t.last_sync?ago(t.last_sync):'never'}</td><td>${t.closed?'':`<button class="btn sm" data-sy="${t.id}">Refresh</button>`}</td></tr>`).join('')||'<tr><td colspan="7" class="empty">No shipments yet.</td></tr>'}</tbody></table></div></div>`);
  $('#a_liner').onchange=e=>{$('#scacBox').hidden=e.target.value!=='__other'};
  const bv=$('#bulkV'),cnt=()=>{const n=bv.value.split('\n').filter(x=>x.trim()).length;$('#bulkVCount').textContent=n?n+' ship'+(n>1?'s':''):''};bv.oninput=cnt;
  $('#bulkVAdd').onclick=async()=>{const bt=$('#bulkVAdd');bt.disabled=true;$('#bulkVRes').innerHTML='<p><span class="sp"></span> Looking up the ships</p>';
    try{const r=await post('/api/vessels/bulk',{text:bv.value});const T={added:['ok','Added'],exists:['','Already tracked'],error:['crit','Not added']};
      $('#bulkVRes').innerHTML=`<p><b>${r.added} added.</b></p><div class="wrap"><table><thead><tr><th>Line</th><th>Ship</th><th>IMO</th><th>MMSI</th><th>Result</th></tr></thead><tbody>${r.results.map(x=>`<tr><td class="muted">${x.line}</td><td>${x.id?`<a href="#/shipments/${x.id}">${esc(x.name||'')}</a>`:esc(x.name||'')}</td><td class="mono">${esc(x.imo||'')}</td><td class="mono">${esc(x.mmsi||'')}</td><td><span class="tag ${T[x.status][0]}">${T[x.status][1]}</span>${x.note?'<span class="sub">'+esc(x.note)+'</span>':''}</td></tr>`).join('')}</tbody></table></div>`;
      if(r.added)bv.value=r.results.filter(x=>x.status==='error').map(x=>x.text).join('\n'),cnt();toast(r.added+' ship'+(r.added===1?'':'s')+' added','good')}
    catch(e){$('#bulkVRes').innerHTML='';toast(e.message,'bad')}bt.disabled=false};
  $('#addForm').onsubmit=async e=>{e.preventDefault();const g=k=>$('#a_'+k).value.trim();const other=g('liner')==='__other';
    try{const r=await post('/api/bookings',{booking_no:g('booking_no'),bl_no:g('bl_no'),liner:other?g('scac'):g('liner'),scac:other?g('scac'):'',container_nos:g('container_nos')});
      toast('Added. Fetching it from the shipping line now: line, route, ships and ETA appear in a minute.','good');location.hash='#/shipments/'+r.id;
      setTimeout(()=>runSync(r.id).catch(()=>{}),400)}catch(x){toast(x.message,'bad')}};
  const send=async file=>{if(!file)return;$('#impResult').innerHTML='<span class="sp"></span> Reading '+esc(file.name);
    const buf=new Uint8Array(await file.arrayBuffer());let bin='';for(let i=0;i<buf.length;i+=0x8000)bin+=String.fromCharCode.apply(null,buf.subarray(i,i+0x8000));
    try{const r=await post('/api/import',{filename:file.name,content_b64:btoa(bin)});const x=r.result;
      $('#impResult').innerHTML=`<div class="note"><b>Imported.</b> ${Object.entries(x).filter(([k,v])=>typeof v==='number').map(([k,v])=>v+' '+esc(k.replace(/_/g,' '))).join(', ')}.</div>${(x.warnings||[]).length?`<div class="note warn">${x.warnings.map(esc).join('<br>')}</div>`:''}<a class="btn pri" href="#/shipments">See shipments</a> <button class="btn" id="afterSync">Refresh from shipping lines now</button>`;
      $('#afterSync').onclick=()=>runSync()}catch(x){$('#impResult').innerHTML='<div class="err">'+esc(x.message)+'</div>'}};
  $('#file').onchange=e=>send(e.target.files[0]);
  const dz=$('#drop');dz.ondragover=e=>{e.preventDefault();dz.classList.add('over')};dz.ondragleave=()=>dz.classList.remove('over');dz.ondrop=e=>{e.preventDefault();dz.classList.remove('over');send(e.dataTransfer.files[0])};
  $('#tSync').onclick=()=>runSync();
  $$('[data-sy]').forEach(b=>b.onclick=()=>runSync(+b.dataset.sy));
});

/* ---------------- Analytics ---------------- */
page(/^#\/analytics$/,'analytics',async quiet=>{
  const [a,dw]=await Promise.all([api('/api/analytics'),api('/api/dwell')]);
  const bars=(rows,label,val,fmt=v=>v)=>{const mx=Math.max(1,...rows.map(r=>val(r)));return rows.map(r=>`<div class="hbar"><span>${esc(label(r))}</span><span class="t"><i style="width:${val(r)/mx*100}%"></i></span><b>${fmt(val(r))}</b></div>`).join('')||'<span class="muted">No data yet</span>'};
  const weeks=a.arrivals_by_week,wmax=Math.max(1,...weeks.map(w=>w.containers));
  setView(`<h2 class="pg">Analytics</h2><p class="pgsub">Worked out from the shipments in this system (${a.totals.bookings} shipments, ${a.totals.containers} containers). The more you track, the more useful these become.</p>
    <div class="grid2"><div class="card"><h3>Arrivals by week (containers)</h3><div class="pad">${weeks.length?`<div class="cols">${weeks.map(w=>`<div><b>${w.containers}</b><i style="height:${w.containers/wmax*100}%"></i><span class="muted">${fd(w.week)}</span></div>`).join('')}</div>`:'<span class="muted">No upcoming arrivals</span>'}</div></div>
      <div class="card"><h3>ETA against first-seen ETA</h3><div class="pad">${bars(a.eta_vs_original,r=>r.bucket,r=>r.bookings)}</div></div></div>
    ${dwellCards(dw)}
    <div class="card"><h3>By shipping line</h3><div class="wrap"><table><thead><tr><th>Line</th><th>Shipments</th><th>Containers</th><th>Average transit (days)</th><th>Average ETA change (days)</th><th>Delayed shipments</th></tr></thead><tbody>
      ${a.by_line.map(l=>`<tr><td>${esc(l.liner)}</td><td>${l.bookings}</td><td>${l.containers}</td><td>${l.avg_transit_days==null?'n/a':l.avg_transit_days}</td><td>${l.avg_slip_days==null?'n/a':(l.avg_slip_days>0?'+':'')+l.avg_slip_days}</td><td>${l.delayed_bookings?'<span class="tag warn">'+l.delayed_bookings+'</span>':'0'}</td></tr>`).join('')||'<tr><td colspan="6" class="empty">No data yet</td></tr>'}</tbody></table></div></div>
    <div class="grid2"><div class="card"><h3>Time waiting at transshipment ports</h3><div class="wrap"><table><thead><tr><th>Port</th><th>Visits</th><th>Average days</th><th>Longest</th></tr></thead><tbody>
      ${a.hub_dwell.map(h=>`<tr><td>${esc(h.hub)}</td><td>${h.visits}</td><td>${h.avg_days}</td><td>${h.max_days}</td></tr>`).join('')||'<tr><td colspan="4" class="empty">No completed transshipments yet</td></tr>'}</tbody></table></div></div>
      <div class="card"><h3>Top destinations (containers)</h3><div class="pad">${bars(a.by_pod.slice(0,8),r=>r.pod,r=>r.containers)}</div></div></div>
    <div class="grid2"><div class="card"><h3>Shipments by status</h3><div class="pad">${bars(a.status,r=>r.status,r=>r.bookings)}</div></div>
      <div class="card"><h3>Alerts by rule</h3><div class="pad">${a.alerts_by_rule.map(r=>`<div class="hbar"><span>${esc(r.rule.replace(/_/g,' '))}</span><span class="t"><i style="width:${r.total/Math.max(...a.alerts_by_rule.map(x=>x.total))*100}%"></i></span><b>${r.open}/${r.total}</b></div>`).join('')||'<span class="muted">No alerts raised yet</span>'}<p class="muted" style="font-size:12px;margin-bottom:0">open / total</p></div></div></div>`);
});

/* ---------------- Settings ---------------- */
const THR=[['plant_dwell_days','Days in plant before dispatch','Alert when cargo sits in the plant longer than this after gate-in'],['plant_to_sail_days','Days from plant dispatch to sailing','Idle time between the plant and the vessel'],
  ['eta_slip_warn','ETA slip, warning (days)','Warn when the ETA is this many days later than first seen'],['eta_slip_crit','ETA slip, critical (days)',''],
  ['hub_wait_warn','Wait at transshipment port, warning (days)','Normal waits are 1 to 3 days'],['hub_wait_crit','Wait at transshipment port, critical (days)',''],
  ['pol_wait_warn','Wait at loading port, warning (days)','Cargo gated in or loaded but the vessel has not sailed'],['pol_wait_crit','Wait at loading port, critical (days)',''],
  ['pod_wait_warn','Wait at discharge port, warning (days)','Cargo arrived but not yet gated out'],['pod_wait_crit','Wait at discharge port, critical (days)',''],
  ['deviation_warn_nm','Ship off its route, warning (nm)','Distance from the planned sea-lane route of the current leg'],['deviation_crit_nm','Ship off its route, critical (nm)',''],
  ['slow_knots','Slow at sea below (knots)','A ship under way slower than this, away from any port'],['slow_hours','Slow at sea for (hours)','... for at least this long. Under 1 knot counts as stopped (critical)'],
  ['zone_alerts','Watch zone notices (1 = on, 0 = off)','Tell me when a ship enters the Red Sea, Hormuz, Black Sea or the piracy area'],
['congestion_wait_days','Port congested when cargo waits (days)','Average wait at the discharge port before pickup, over the last 45 days (two or more samples)'],['congestion_ships','... or ships at anchor nearby','Number of our own ships lying at anchor close to the port'],['congestion_notice_days','Warn about shipments due within (days)',''],
['empty_return_warn','Empty not returned, warning (days)','Days since the box left the port with the empty still not back at the line. The shipping line gives no free days, so set your own limit'],['empty_return_crit','Empty not returned, critical (days)',''],['escalate_hours','Escalate unanswered critical alerts after (hours)','If nobody acknowledges a critical alert in this time, the escalation address is emailed once'],
['free_time_warn_days','Last free day warning (days left)','Warn when the last free day at the destination is close'],
  ['stale_hours','No fresh data for (hours)','Warn when the vendor or line has gone quiet'],
  ['arrival_notice_days','Arrival notice starts (days before ETA)','A reminder every day from this many days before arrival until the cargo arrives'],['arrival_alert_hour','Arrival notice sent from (hour, 0 to 23)','The new day\'s notice is created from this local hour, so it reaches you in the morning'],
  ['arrival_radius_nm','Counts as arrived within (nautical miles)','When the ship\'s own AIS shows it this close to the port, slow or moored, before the line reports it'],
  ['vessel_dark_hours','Ship silent for (hours)','Warn when a loaded ship has sent no position for this long'],['eta_drift_warn_days','Ship ETA differs from the line, warning (days)','Only when the ship is bound for your discharge port'],
  ['eta_drift_crit_days','Ship ETA differs from the line, critical (days)',''],['anchored_hours','At anchor for (hours)','Warn when the ship has waited at anchor this long']];
page(/^#\/settings$/,'settings',async quiet=>{
  if(quiet)return;
  const [s,ln,h]=await Promise.all([api('/api/settings'),api('/api/lines'),api('/api/health')]);
  const ok=(v,yes,no)=>v?`<span class="tag ok">${yes}</span>`:`<span class="tag warn">${no}</span>`;
  const rowGe=(g,a)=>`<div class="gerow" style="display:grid;grid-template-columns:1fr 2fr auto;gap:8px;margin-bottom:6px"><input class="gk" list="geGroups" value="${esc(g)}" placeholder="Group name" aria-label="Group name"><input class="gv" value="${esc(a)}" placeholder="buyer@company.com, other@company.com" aria-label="Email addresses"><button type="button" class="btn sm" data-germ>Remove</button></div>`;
  const rowSc=(k,v)=>`<div class="scrow" style="display:grid;grid-template-columns:1fr 110px auto;gap:8px;margin-bottom:6px"><input class="sk" value="${esc(k)}" aria-label="Line name"><input class="sv" value="${esc(v)}" maxlength="5" aria-label="SCAC code"><button type="button" class="btn sm" data-rm>Remove</button></div>`;
  setView(`<h2 class="pg">Settings</h2><p class="pgsub">Changes are saved to config.json on the server. Passwords and API keys are never shown or stored here; they live in the .env file.</p>
    <div class="card"><h3>Alert thresholds</h3><div class="pad"><div class="form">${THR.map(([k,l,hint])=>`<div><label for="t_${k}">${l}</label><input id="t_${k}" type="number" min="0" value="${s.thresholds[k]}">${hint?`<span class="sub">${hint}</span>`:''}</div>`).join('')}</div></div></div>
    <div class="card"><h3>Email</h3><div class="pad"><div class="form"><div><label for="m_mode">Mode</label><select id="m_mode"><option value="dry-run" ${s.email.mode==='dry-run'?'selected':''}>Dry run (save to a folder, send nothing)</option><option value="smtp" ${s.email.mode==='smtp'?'selected':''}>Send for real (SMTP)</option></select></div><div></div>
      <div><label for="m_to">Send alerts to (one address per line)</label><textarea id="m_to" rows="3">${esc((s.email.to||[]).join('\n'))}</textarea></div>
      <div><label for="m_crit">Critical alerts also go to</label><textarea id="m_crit" rows="3">${esc((s.email.critical_to||[]).join('\n'))}</textarea></div>
      <div><label for="m_esc">Escalation: unanswered critical alerts also go to</label><textarea id="m_esc" rows="2">${esc((s.email.escalate_to||[]).join('\n'))}</textarea></div>
      <div><label for="m_sum">Morning summary goes to (CEO)</label><textarea id="m_sum" rows="2">${esc((s.email.summary_to||[]).join('\n'))}</textarea></div>
      <div><label for="m_cc">Copy (CC)</label><textarea id="m_cc" rows="2">${esc((s.email.cc||[]).join('\n'))}</textarea></div>
      <div><label>Sending account</label><div class="muted" style="padding-top:6px">${esc(s.email.smtp_host||'')} ${s.email.from?'&middot; from '+esc(s.email.from):'&middot; from the login mailbox'}</div><button type="button" class="btn" id="mTest" style="margin-top:8px">Send a test email</button></div></div></div></div>
    <div class="card"><h3>Email updates to buyers<span class="r"><button type="button" class="btn sm" id="geAdd">Add group</button></span></h3><div class="pad"><p class="muted" style="margin-top:0">Opt-in, per group (the group name you give shipments). When the status of a shipment in that group changes, these people get a short email with the booking, route, status and ETA. They never see alerts or notes. A shipment's first status is only recorded, so nobody is mailed for what already happened.</p>
      <datalist id="geGroups">${(s.groups||[]).map(g=>`<option value="${esc(g)}">`).join('')}</datalist>
      <div id="geList">${Object.entries(s.group_emails||{}).map(([g,a])=>rowGe(g,a.join(', '))).join('')}</div></div></div>
    <div class="card"><h3>SMS / WhatsApp for critical alerts</h3><div class="pad"><div class="form">
      <div><label for="s_mode">Mode</label><select id="s_mode"><option value="dry-run" ${(s.sms||{}).mode!=='twilio'?'selected':''}>Dry run (save the text, send nothing)</option><option value="twilio" ${(s.sms||{}).mode==='twilio'?'selected':''}>Send for real (Twilio)</option></select></div>
      <div><label for="s_ch">Channel</label><select id="s_ch"><option value="sms" ${(s.sms||{}).channel!=='whatsapp'?'selected':''}>SMS</option><option value="whatsapp" ${(s.sms||{}).channel==='whatsapp'?'selected':''}>WhatsApp</option></select></div>
      <div><label for="s_from">Sending number (from your Twilio account)</label><input id="s_from" value="${esc((s.sms||{}).from||'')}" placeholder="+14155238886"></div>
      <div><label for="s_to">Send to (one number per line, with country code)</label><textarea id="s_to" rows="3" placeholder="+919876543210">${esc(((s.sms||{}).to||[]).join('\n'))}</textarea></div></div>
      <p class="muted" style="font-size:12.5px">${ok(s.secrets_present.twilio,'Twilio login set','Twilio login missing (TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN in .env)')} Each critical alert is texted once.</p><button type="button" class="btn" id="sTest">Send a test message</button></div></div>
    <div class="card"><h3>Map</h3><div class="pad"><label style="display:flex;gap:8px;align-items:center;font-size:14px;font-weight:500;color:var(--ink)"><input type="checkbox" id="mp_red" ${(s.map||{}).avoid_red_sea?'checked':''}> Draw routes round Africa instead of through the Red Sea and Suez</label></div></div>
    <div class="card"><h3>Shipping lines<span class="r"><button type="button" class="btn sm" id="scAdd">Add line</button></span></h3><div class="pad"><p class="muted" style="margin-top:0">The code (SCAC) tells the tracking service which line to ask. Lines it does not support will show as "Not registered yet" on the Add / Import page.</p><div id="scList">${Object.entries(s.scac_map||{}).map(([k,v])=>rowSc(k,v)).join('')}</div></div>
      <div class="wrap"><table><thead><tr><th>Line in use</th><th>Code</th><th>Shipments</th><th>Registered for tracking</th><th>Fields the line supplies</th></tr></thead><tbody>${ln.lines.map(l=>`<tr><td>${esc(l.liner||'')}</td><td class="mono">${esc(l.scac||'')}</td><td>${l.bookings}</td><td>${l.tracked}</td><td>${l.vendor&&l.vendor.provides?l.vendor.provides.map(k=>`<span class="tag ok">${esc(fname(k))}</span>`).join(''):'<span class="muted">Not known yet</span>'}</td></tr>`).join('')||'<tr><td colspan="5" class="empty">No shipments yet</td></tr>'}</tbody></table></div></div>
    <div class="card"><h3>Connections</h3><div class="pad"><div class="kv">
      <div><span>Tracking vendor</span>${esc(s.provider||'n/a')} ${ok(s.secrets_present.vendor_api_key,'API key set','API key missing')}</div>
      <div><span>Live ship positions</span>${ok(h.live_vessel_positions,'Available','None in the last 48 hours')}</div>
      <div><span>Vessel data (Zylalabs)</span>${ok(h.vessel_api&&h.vessel_api.configured,(h.vessel_api&&h.vessel_api.remaining!=null?num(h.vessel_api.remaining)+' of '+h.vessel_api.limit+' calls left':'Key set'),'Key missing')}${h.vessel_api&&h.vessel_api.blocked?'<span class="sub err">Stopped: '+esc(h.vessel_api.blocked)+'</span>':''}</div>
      <div><span>Email login</span>${ok(s.secrets_present.smtp_login,'Set','Missing')}</div>
      <div><span>Push updates (webhook)</span>${ok(s.secrets_present.webhook_secret,'Secret set','Off, using polling')}${h.webhook.last?'<span class="sub">Last '+fdt(h.webhook.last.received_at)+'</span>':''}</div>
      <div><span>Dashboard login</span>${ok(s.secrets_present.dashboard_password,'Password protected','Open (local use only)')}</div></div>
      <p class="muted" style="margin-bottom:0;font-size:12.5px">To change keys or passwords, edit the .env file on the server and restart. This page never displays them.</p></div></div>
    <div class="card"><h3>Download your data</h3><div class="pad bar" style="margin:0"><a class="btn" href="/api/export/shipments.csv">Shipments</a><a class="btn" href="/api/export/containers.csv">Containers</a><a class="btn" href="/api/export/events.csv">Events</a><a class="btn" href="/api/export/alerts.csv">Alerts</a><a class="btn" href="/api/export/vessel_positions.csv">Ship positions</a></div></div>
    <div class="bar"><button class="btn pri" id="saveSet">Save settings</button></div>`);
  const lines=id=>$('#'+id).value.split(/[\n,;]+/).map(x=>x.trim()).filter(Boolean);
  const bindRm=()=>$$('[data-rm]').forEach(b=>b.onclick=()=>b.closest('.scrow').remove());bindRm();
  const bindGe=()=>$$('[data-germ]').forEach(b=>b.onclick=()=>b.closest('.gerow').remove());bindGe();
  $('#geAdd').onclick=()=>{$('#geList').insertAdjacentHTML('beforeend',rowGe('',''));bindGe()};
  $('#scAdd').onclick=()=>{$('#scList').insertAdjacentHTML('beforeend',rowSc('',''));bindRm()};
  const collect=()=>{const th={};THR.forEach(([k])=>th[k]=$('#t_'+k).value);const sc={};$$('.scrow').forEach(r=>{const k=$('.sk',r).value.trim(),v=$('.sv',r).value.trim();if(k||v)sc[k]=v});
    return {thresholds:th,email:{mode:$('#m_mode').value,to:lines('m_to'),critical_to:lines('m_crit'),escalate_to:lines('m_esc'),summary_to:lines('m_sum'),cc:lines('m_cc')},group_emails:Object.fromEntries($$('.gerow').map(r=>[$('.gk',r).value.trim(),$('.gv',r).value.split(/[\n,;]+/).map(x=>x.trim()).filter(Boolean)]).filter(x=>x[0])),sms:{mode:$('#s_mode').value,channel:$('#s_ch').value,from:$('#s_from').value,to:lines('s_to')},map:{avoid_red_sea:$('#mp_red').checked},scac_map:sc}};
  $('#saveSet').onclick=async()=>{try{await post('/api/settings',collect());toast('Settings saved','good')}catch(e){toast(e.message,'bad')}};
  $('#mTest').onclick=async()=>{try{await post('/api/settings',collect())}catch(e){return toast(e.message,'bad')}
    const mode=$('#m_mode').value,to=lines('m_to').join(', ')||'nobody';
    confirmBox('Send a test email?',mode==='smtp'?'A real test email will be sent to <b>'+esc(to)+'</b>.':'Dry-run mode: the email is saved to a folder on the server and nothing is sent.',async()=>{const r=await post('/api/testmail');toast(r.result,'good')},'Send test')};
  $('#sTest').onclick=async()=>{try{await post('/api/settings',collect())}catch(e){return toast(e.message,'bad')}
    const real=$('#s_mode').value==='twilio';
    confirmBox('Send a test message?',real?'A real message will be sent to <b>'+esc(lines('s_to').join(', ')||'nobody')+'</b>.':'Dry-run mode: the text is saved to a folder on the server and nothing is sent.',async()=>{const r=await post('/api/sms/test');toast(r.result,'good')},'Send test')};
});

function dwellCards(dw){
  const d=x=>x==null?'<span class="muted">n/a</span>':x+' days';
  const now=dw.waiting_now.length?`<table><thead><tr><th>Shipment</th><th>Route</th><th>Where</th><th>Since</th><th>Waiting</th><th>Limit</th></tr></thead><tbody>${dw.waiting_now.map(r=>`<tr><td><a href="#/shipments/${r.booking_id}/events">${esc(r.booking_no)}</a><span class="sub">${esc(r.liner)}${r.boxes>1?' &middot; '+r.boxes+' containers':''}</span></td>${routeCell(r.pol,r.pod)}
    <td>${esc(r.port)}<span class="sub">${esc({pol:'Loading port',hub:'Transshipment port',pod:'Discharge port'}[r.stage])}</span></td><td>${fdt(r.start)}</td>
    <td><span class="tag ${r.over?(r.days>=2*dw.limits[r.stage]?'crit':'warn'):'ok'}">${r.days.toFixed(1)} days</span></td><td>${dw.limits[r.stage]} days</td></tr>`).join('')}</tbody></table>`:'<div class="pad"><span class="muted">Nothing is waiting at a port right now.</span></div>';
  const ports=dw.by_port.length?`<table><thead><tr><th>Port</th><th>Stage</th><th>Visits</th><th>Average (finished)</th><th>Longest</th><th>Over limit</th></tr></thead><tbody>${dw.by_port.map(p=>`<tr><td>${esc(p.port)}</td><td>${esc(p.stage_name)}</td><td>${p.visits}${p.ongoing?' <span class="tag acc">'+p.ongoing+' now</span>':''}</td><td>${d(p.avg_days)}</td><td>${d(p.longest_days)}</td><td>${p.over_limit?'<span class="tag warn">'+p.over_limit+'</span>':'0'}</td></tr>`).join('')}</tbody></table>`:'<div class="pad"><span class="muted">No port stays yet.</span></div>';
  const lines=dw.by_line.length?`<table><thead><tr><th>Line</th><th>Stage</th><th>Visits</th><th>Average (finished)</th><th>Longest</th></tr></thead><tbody>${dw.by_line.map(p=>`<tr><td>${esc(p.liner)}</td><td>${esc(p.stage_name)}</td><td>${p.visits}</td><td>${d(p.avg_days)}</td><td>${d(p.longest_days)}</td></tr>`).join('')}</tbody></table>`:'';
  return `<div class="card"><h3>Waiting at a port now<span class="r muted" style="font-size:12.5px">cargo that has not moved on</span></h3><div class="wrap">${now}</div></div>
    <div class="card"><h3>Time cargo sits at each port<span class="r muted" style="font-size:12.5px">${esc(dw.note)}</span></h3><div class="wrap">${ports}</div></div>
    ${lines?`<div class="card"><h3>Time at each stage, by shipping line</h3><div class="wrap">${lines}</div></div>`:''}`;
}
