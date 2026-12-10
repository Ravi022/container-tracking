"use strict";
/* Pages: Overview, Shipments, Shipment detail. */

const who=()=>localStorage.getItem('who')||'';
function ackDialog(a,after){
  modal('Acknowledge alert',`<p style="margin-top:0"><b>${esc(a.title)}</b></p><div class="form"><div><label for="ab">Your name</label><input id="ab" value="${esc(who())}"></div><div class="full"><label for="an">Note (what you did or will do)</label><textarea id="an" rows="3"></textarea></div></div>
    <p class="muted" style="font-size:12px">Acknowledged alerts stay on record but stop counting as needing attention. If the problem gets worse a new alert is raised.</p>`,
    {ok:'Acknowledge',onOk:async v=>{const by=$('#ab',v).value.trim();localStorage.setItem('who',by);await post('/api/alerts/'+a.id+'/ack',{by,note:$('#an',v).value});toast('Acknowledged','good');after()}});
}
function alertCard(a,after,showShipment){
  const acked=!!a.ack_at;
  return `<div class="issue ${a.severity} ${acked?'acked':''}"><div class="body"><span class="sev">${a.severity==='crit'?'Critical':a.severity==='warn'?'Warning':'Info'}</span><b>${esc(a.title)}</b>
    ${showShipment?`<span class="sub"><a href="#/shipments/${a.booking_id}">${esc(a.booking_no)}</a> &middot; ${esc(a.pol||'?')} &rarr; ${esc(a.pod||'?')} &middot; ${esc(a.liner||'')}</span>`:''}
    <span class="dt">${esc(a.detail||'')}</span>${a.action?`<span class="next"><i>Next step</i> ${esc(a.action)}</span>`:''}
    ${a.exposure?`<br><b style="color:var(--crit)">Penalty exposure ${num(a.exposure)}</b>`:''}
    ${acked?`<span class="sub">Acknowledged by ${esc(a.ack_by||'someone')} ${ago(a.ack_at)}${a.ack_note?': '+esc(a.ack_note):''}</span>`:''}
    ${a.status==='resolved'?`<span class="sub">Resolved ${fdt(a.resolved_at)}</span>`:''}</div>
    ${a.status!=='resolved'?(acked?`<button class="btn sm" data-unack="${a.id}">Undo</button>`:`<button class="btn sm" data-ack="${a.id}">Acknowledge</button>`):''}</div>`;
}
function bindAlerts(list,after){
  $$('[data-ack]').forEach(b=>b.onclick=()=>ackDialog(list.find(a=>a.id==b.dataset.ack),after));
  $$('[data-unack]').forEach(b=>b.onclick=async()=>{await post('/api/alerts/'+b.dataset.unack+'/unack');after()});
}

/* ---------------- Overview ---------------- */
page(/^#\/?$/,'overview',async quiet=>{
  const [sum,bk,al,mp]=await Promise.all([api('/api/summary'),api('/api/bookings'),api('/api/alerts'),api('/api/map')]);
  const vo=bk.filter(b=>!b.closed&&b.scac==='VSSL'),open=bk.filter(b=>!b.closed&&b.scac!=='VSSL'),cnt=b=>b.scac==='VSSL'?0:(b.n_containers||b.known_containers||1);
  const by=s=>open.filter(b=>b.status===s).reduce((n,b)=>n+cnt(b),0);
  const need=al.filter(a=>!a.ack_at);
  const IC={box:'<path d="M3 8l9-5 9 5v8l-9 5-9-5z"/><path d="M3 8l9 5 9-5M12 13v8"/>',ship:'<path d="M2 18c2 1.5 4 1.5 6 0s4-1.5 6 0 4 1.5 6 0"/><path d="M4 14l2-7h12l2 7z"/><path d="M12 7V3"/>',hub:'<circle cx="12" cy="12" r="3"/><path d="M12 3v6M12 15v6M3 12h6M15 12h6"/>',pin:'<path d="M12 21s7-6.2 7-11a7 7 0 10-14 0c0 4.8 7 11 7 11z"/><circle cx="12" cy="10" r="2.5"/>',bell:'<path d="M6 17V11a6 6 0 0112 0v6l2 2H4z"/><path d="M10 21h4"/>'};
  const t=(l,v,s,k,href,ic)=>`<a href="${href}" style="text-decoration:none;color:inherit"><div class="tile" style="--k:${k}">${ic?`<div class="ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${IC[ic]}</svg></div>`:''}<div class="l">${l}</div><div class="v">${v}</div><div class="s">${s}</div></div></a>`;
  const soon=open.filter(b=>b.eta_pod&&b.status!=='Delivered').sort((a,b)=>a.eta_pod<b.eta_pod?-1:1).slice(0,8);
  const ORDER=[['At plant','At plant','At the plant, not yet dispatched'],['By Rail','On the way to port','By rail to the port'],['At POL','At loading port','Waiting at the port of loading'],
    ['','Not started','Not on a ship yet (no sailing reported)'],['Mid Sea','At sea','On a ship'],['Transshipment','At transshipment port','At a transfer port'],
    ['At POD','At destination','Arrived at the port of destination'],['Delivered','Delivered','Delivered']];
  const known=ORDER.map(o=>o[0]);
  const stOf=b=>known.includes(b.status||'')?(b.status||''):'other';
  const total=open.reduce((n,b)=>n+cnt(b),0);
  const stats=[...ORDER.map(([k,l])=>[k,l]),['other','Other status']].map(([k,l])=>[k,open.filter(b=>stOf(b)===k).reduce((n,b)=>n+cnt(b),0),l]).filter(x=>x[1]);
  const stTile=([k,n,l])=>{const o=ORDER.find(x=>x[0]===k);return t(l,n,(o?o[2]:'Status not recognised')+' &middot; '+Math.round(100*n/(total||1))+'%',k==='Mid Sea'?'var(--accent)':k==='Transshipment'||k==='At POL'||k===''?'var(--warn)':k==='At POD'||k==='Delivered'?'var(--ok)':'var(--accent)','#/shipments')};
  const PK={'At plant':'var(--idle)','By Rail':'var(--sea)','At POL':'var(--idle)','':'var(--idle)','Mid Sea':'var(--sea)','Transshipment':'var(--hub)','At POD':'var(--ok)','Delivered':'var(--brand)','other':'var(--warn)'};
  const sN=k=>stats.filter(x=>x[0]===k).reduce((n,x)=>n+x[1],0);
  const noShip=open.filter(b=>b.ship_missing);
  setView(`<h2 class="pg">Overview</h2><p class="pgsub">Every ongoing shipment at a glance.</p>
    ${noShip.length?`<a href="#/vessels" class="card" style="display:block;text-decoration:none;color:inherit;border-color:var(--warn);margin-bottom:12px"><div class="pad"><span class="tag warn">Action needed</span> <b>${new Set(noShip.map(b=>b.vessel)).size} ship(s) cannot be tracked yet</b> <span class="muted">(${noShip.length} shipment${noShip.length>1?'s':''}). Add their IMO and MMSI on the Vessels page.</span></div></a>`:''}
    <div class="tiles ov">${t('Ongoing shipments',open.length,total+' containers in total','var(--brand)','#/shipments?status=all','box')+
      t('At sea',sN('Mid Sea'),'Containers on a ship now','var(--sea)','#/shipments?status=Mid%20Sea','ship')+
      t('At transshipment port',sN('Transshipment'),'Waiting for the next ship','var(--hub)','#/shipments?status=Transshipment','hub')+
      t('At destination',sN('At POD')+sN('Delivered'),'Arrived or delivered','var(--ok)','#/shipments?status=At%20POD,Delivered','pin')+
      t('Vessel-only shipments',vo.length,vo.length?vo.map(b=>esc(b.vessel)).join(', '):'Ships tracked without a booking','var(--sea)','#/shipments?status=all&line=VESSEL%20ONLY','ship')+
      t('Needs attention',need.length,need.filter(a=>a.severity==='crit').length+' critical',need.some(a=>a.severity==='crit')?'var(--crit)':need.length?'var(--warn)':'var(--ok)','#/alerts','bell')}</div>
    <div class="card"><h3>Where your ${total} containers are<span class="r"><a href="#/shipments?status=all">All shipments</a></span></h3><div class="pad"><div class="pipe">${stats.map(([k,n,l])=>`<i title="${esc(l)}: ${n}" style="flex:${n};--k:${PK[k]||'var(--idle)'}"></i>`).join('')}</div><div class="pipekey">${stats.map(([k,n,l])=>`<span><i style="--k:${PK[k]||'var(--idle)'}"></i>${esc(l)} <b>${n}</b> <span class="muted">${Math.round(100*n/(total||1))}%</span></span>`).join('')}</div></div></div>
    <div class="card"><h3>Live map<span class="r"><a href="#/map">Open full map</a></span></h3><div class="mapbox" id="ovmap"></div><div class="mapnote">${mapLegend(mp.bookings.some(b=>b.position&&b.position.source==='estimated'))}</div></div>
    <div class="grid2">
      <div class="card"><h3>Needs attention<span class="r"><a href="#/alerts">All alerts</a></span></h3><div class="pad">${need.length?need.slice(0,6).map(a=>alertCard(a,null,true)).join(''):'<div class="empty">Nothing needs attention. Everything tracked is on plan.</div>'}</div></div>
      <div class="card"><h3>Arriving next<span class="r"><a href="#/shipments?status=all">All shipments</a></span></h3><div class="wrap"><table><thead><tr><th>Shipment</th><th>Route</th><th>ETA</th><th>In</th></tr></thead><tbody>
        ${soon.map(b=>{const d=daysTo(b.eta_pod);return `<tr class="click" data-go="${b.id}"><td><span class="mono">${esc(b.booking_no)}</span><span class="sub">${esc(b.liner||'')}</span></td>${routeCell(b.pol,b.pod)}<td>${fd(b.eta_pod)}<span class="sub">${slipTag(b)}</span></td><td>${d==null?'':d<0?'<span class="tag crit">'+(-d)+'d late</span>':d+' days'}</td></tr>`}).join('')||'<tr><td colspan="4" class="empty">No shipments yet. <a href="#/add">Add one</a></td></tr>'}</tbody></table></div></div>
    </div>
`);
  $$('[data-go]').forEach(r=>r.onclick=()=>location.hash='#/shipments/'+r.dataset.go);
  bindAlerts(al,()=>route(true));
  drawMap($('#ovmap'),mp.bookings,{keep:true});
});

/* ---------------- Shipments list ---------------- */
const SH={sort:'eta_pod',dir:1,status:'all',line:'all',closed:false,q:''};
page(/^#\/shipments$/,'shipments',async quiet=>{
  const [bk,cn]=await Promise.all([api('/api/bookings'),api('/api/containers')]);
  if(!quiet&&Object.keys(Q).length){SH.q=Q.q||'';if(Q.status)SH.status=Q.status;SH.line=Q.line||'all'}   // a link with its own filter starts clean; plain #/shipments keeps the last view
  const boxes={};cn.forEach(c=>{boxes[c.booking_id]=(boxes[c.booking_id]||'')+' '+c.container_no});
  const statuses=[...new Set(bk.map(b=>b.status||'Not started'))],lines=[...new Set(bk.map(b=>b.liner).filter(Boolean))];
  const draw=()=>{
    const q=SH.q.toLowerCase();
    let rows=bk.filter(b=>(SH.closed||!b.closed||(SH.status!=='all'&&SH.status.split(',').includes(b.status)))&&   /* picking Delivered shows the finished ones */(SH.status==='all'||SH.status.split(',').includes(b.status||'Not started'))&&(SH.line==='all'||b.liner===SH.line)&&
      (!q||[b.booking_no,b.bl_no,b.liner,b.pod,b.pol,b.vessel,b.hub,boxes[b.id]].join(' ').toLowerCase().includes(q)));
    const k=SH.sort,val=b=>k==='slip'?slip(b):k==='alerts'?b.open_alerts:b[k];
    rows=rows.sort((a,b)=>{const x=val(a),y=val(b);if(x==null&&y==null)return 0;if(x==null)return 1;if(y==null)return -1;return (x<y?-1:x>y?1:0)*SH.dir});
    const th=(key,label)=>`<th class="sortable" data-sort="${key}">${label}${SH.sort===key?(SH.dir>0?' &#9650;':' &#9660;'):''}</th>`;
    $('#shbody').innerHTML=rows.map(b=>`<tr class="click ${b.closed?'closed':''}" data-go="${b.id}${b.scac==='VSSL'?'/vessel':''}"><td><span class="mono">${esc(b.booking_no)}</span><span class="sub">${b.bl_no?'B/L '+esc(b.bl_no):''}</span></td>
      <td><b>${b.scac==='VSSL'?'&ndash;':(b.n_containers||b.known_containers||1)}</b></td>
      <td>${esc(b.pol||'?')}</td>
      <td>${esc(b.pod||'?')}<span class="sub">${b.hub?'via '+esc(b.hub):esc(b.country||'')}</span></td>
      <td>${esc(b.liner||'')}<span class="sub">${esc(b.vessel||'')} ${esc(b.voyage||'')}</span>${b.ship_missing?'<span class="tag warn" title="Add this ship IMO and MMSI on the Vessels page">needs ship number</span>':''}</td>
      <td><span class="pill ${b.closed?'':health(b)==='ok'?statusClass(b.status):health(b)}">${esc(b.closed?'Tracking stopped':stLabel(b.status)||'Not started')}</span>${b.scac==='VSSL'?'<span class="sub">Vessel only (AIS)</span>':!b.provider_ref?'<span class="sub">Not at vendor yet</span>':''}</td>
      <td>${fd(b.etd_pol)}</td><td>${fd(b.eta_pod)}<span class="sub">${slipTag(b)}</span></td>
      <td>${b.open_alerts?`<span class="tag ${health(b)}">${b.open_alerts}</span>`:'<span class="muted">None</span>'}</td></tr>`).join('')||'<tr><td colspan="9" class="empty">No shipments match. <a href="#/add">Add or import shipments</a></td></tr>';
    $('#shcount').textContent=rows.length+' of '+bk.length+' shipments';
    $('#shhead').innerHTML='<tr>'+th('booking_no','Shipment')+th('n_containers','Containers')+th('pol','Port of loading')+th('pod','Port of destination')+th('liner','Line / vessel')+th('status','Status')+th('etd_pol','Sailed')+th('eta_pod','ETA')+th('alerts','Alerts')+'</tr>';
    $$('[data-sort]').forEach(h=>h.onclick=()=>{SH.dir=SH.sort===h.dataset.sort?-SH.dir:1;SH.sort=h.dataset.sort;draw()});
    $$('#shbody [data-go]').forEach(r=>r.onclick=()=>location.hash='#/shipments/'+r.dataset.go);
  };
  setView(`<h2 class="pg">Shipments</h2><p class="pgsub" id="shcount"></p>
    <div class="bar"><input type="search" id="shq" placeholder="Filter by booking, B/L, container, line, port" value="${esc(SH.q)}" style="flex:1;min-width:220px;max-width:420px">
      <select id="shline" aria-label="Shipping line"><option value="all">All lines</option>${lines.map(l=>`<option ${SH.line===l?'selected':''}>${esc(l)}</option>`).join('')}</select>
      <label style="display:flex;gap:6px;align-items:center;margin:0;font-weight:500"><input type="checkbox" id="shclosed" ${SH.closed?'checked':''}> Show stopped</label>
      <span class="grow"></span><a class="btn" href="/api/export/shipments.csv">Export CSV</a><a class="btn pri" href="#/add">Add shipment</a></div>
    <div class="bar">${['all',...statuses].map(s=>`<button class="chip ${SH.status.split(',').includes(s)?'on':''}" data-st="${esc(s)}">${s==='all'?'All':esc(stLabel(s))}</button>`).join('')}</div>
    <div class="card"><div class="wrap"><table><thead id="shhead"></thead><tbody id="shbody"></tbody></table></div></div>`);
  $('#shq').oninput=e=>{SH.q=e.target.value;draw()};
  $('#shline').onchange=e=>{SH.line=e.target.value;draw()};
  $('#shclosed').onchange=e=>{SH.closed=e.target.checked;draw()};
  $$('[data-st]').forEach(c=>c.onclick=()=>{SH.status=c.dataset.st;$$('[data-st]').forEach(x=>x.classList.toggle('on',x===c));draw()});
  draw();
});

/* ---------------- Shipment detail ---------------- */
const TABS=[['overview','Overview'],['containers','Containers'],['events','Events'],['map','Map'],['vessel','Vessel'],['alerts','Alerts & notes'],['vendor','Shipping line data']];
const dateVal=s=>s?String(s).slice(0,10):'';
function editDialog(b,after){
  const f=(id,label,val,type='text',full)=>`<div class="${full?'full':''}"><label for="${id}">${label}</label><input id="${id}" type="${type}" value="${esc(val==null?'':val)}"></div>`;
  modal('Edit shipment '+b.booking_no,`<div class="form">${f('e_bl_no','B/L number',b.bl_no)}${f('e_group_name','Group / order (to share several shipments together)',b.group_name)}
    
    ${f('e_remark1','Remark 1',b.remark1,'text',1)}${f('e_remark2','Remark 2',b.remark2,'text',1)}</div>`,
    {onOk:async v=>{const d={};['bl_no','group_name','remark1','remark2'].forEach(k=>d[k]=$('#e_'+k,v).value);
      await post('/api/bookings/'+b.id+'/update',d);toast('Saved','good');after()}});
}
page(/^#\/shipments\/(\d+)(?:\/(\w+))?$/,'shipments',async(id,tab,quiet)=>{
  tab=tab||'overview';
  const d=await api('/api/bookings/'+id),b=d.booking,m=d.map;
  const open=d.alerts.filter(a=>a.status!=='resolved'&&!a.ack_at);
  const reload=()=>route(true);
  const head=`<div class="bar" style="margin-bottom:6px"><a href="#/shipments">&larr; All shipments</a></div>
    <div class="bar"><h2 class="pg mono" style="font-family:var(--display);margin:0">${esc(b.booking_no)}</h2>
      <span class="pill ${b.closed?'':statusClass(b.status)}">${esc(b.closed?'Tracking stopped':stLabel(b.status)||'Not started')}</span>${slipTag(b)}<span class="grow"></span>
      ${d.line&&d.line.tracking_url?`<a class="btn" href="${esc(d.line.tracking_url)}" target="_blank" rel="noopener noreferrer">Open on ${esc(d.line.name||'line')} site</a>`:''}
      ${b.scac==='VSSL'?'':'<button class="btn" id="bSync">Refresh this shipment</button>'}<button class="btn" id="bShare">Share</button><button class="btn" id="bEdit">Edit</button>
      <button class="btn" id="bTrack">${b.closed?'Resume tracking':'Stop tracking'}</button><button class="btn bad" id="bDel">Delete</button></div>
    <div class="subrow"><div class="routebar"><span><i>From</i>${esc(b.pol||'Not known yet')}</span><em>&rarr;</em><span><i>To</i>${esc(b.pod||'Not known yet')}</span><span><i>Line</i>${esc(b.liner||'-')}</span><span><i>Containers</i>${b.scac==='VSSL'?'&ndash;':(Math.max(d.containers.length,b.n_containers||0)||1)}</span></div>${etaPanel(d.eta_panel)}</div>
    <div class="tabs">${TABS.map(([k,l])=>`<a href="#/shipments/${id}/${k}" class="${tab===k?'on':''}">${l}${k==='alerts'&&open.length?` (${open.length})`:''}</a>`).join('')}</div>`;
  let body='';
  if(tab==='overview')body=detOverview(d,open);
  else if(tab==='containers')body=detContainers(d);
  else if(tab==='events')body=detEvents(d);
  else if(tab==='map')body=`<div class="card"><div class="mapbox tall" id="dmap"></div><div class="mapnote">${mapLegend(m&&m.position&&m.position.source==='estimated')}</div></div>`;
  else if(tab==='vessel')body=detVessel(d);
  else if(tab==='alerts')body=detAlerts(d);
  else body=detVendor(d);
  setView(head+body);
  if($('#bSync'))$('#bSync').onclick=()=>runSync(+id);
  $('#bEdit').onclick=()=>editDialog(b,reload);
  $('#bShare').onclick=()=>shareDialog({kind:'booking',booking_id:id,title:'shipment '+b.booking_no},reload);
  $('#bTrack').onclick=()=>{const go=async()=>{await post('/api/bookings/'+id+'/track',{action:b.closed?'resume':'stop'});toast(b.closed?'Tracking resumed':'Tracking stopped','good');reload()};
    b.closed?go():confirmBox('Stop tracking?','The shipment is removed from your tracking service account (so it stops counting against your plan) and hidden from the main lists. It cannot be restored there, but you can resume here later: it is then registered again and counts against the plan again.',go,'Stop tracking')};
  $('#bDel').onclick=()=>confirmBox('Delete this shipment?','This removes <b>'+esc(b.booking_no)+'</b> and all its events, alerts and notes from this system. It does not cancel tracking at the tracking service. This cannot be undone.',async()=>{await post('/api/bookings/'+id+'/delete');toast('Deleted','good');location.hash='#/shipments'},'Delete');
  if(tab==='map')drawMap($('#dmap'),[m],{onOpen:false,key:'s'+id});
  if(tab==='alerts'){bindAlerts(d.alerts,reload);const nf=$('#noteForm');if(nf)nf.onsubmit=async e=>{e.preventDefault();await post('/api/bookings/'+id+'/notes',{text:$('#noteText').value,author:who()});toast('Note added','good');reload()}}
  if(tab==='vessel')bindVessel(d,reload);
  if(tab==='overview')bindAlerts(d.alerts,reload);
  if(tab==='events'){const upd=()=>{const c=$('#evc').value,p=$('#evp').checked;$$('#evbody tr').forEach(r=>r.hidden=(c!=='all'&&r.dataset.c!==c)||(!p&&r.dataset.p==='1'))};$('#evc').onchange=upd;$('#evp').onchange=upd;upd()}
});
function detOverview(d,open){
  const b=d.booking,m=d.map,p=m&&m.position,dl=daysTo(b.eta_pod),c=slip(b);
  const stops=(m&&m.stops)||[],legs=(m&&m.legs)||[];
  const stepper=stops.length>1?`<div class="steps">${stops.map((s,i)=>{const leg=legs[i];let pct=0;if(leg){pct=leg.done?100:(p&&p.leg&&leg===legs.find(l=>!l.done)?Math.round((p.progress||0)*100):0)}
    return `<div class="step ${s.planned?'plan':''}"><div class="dot"></div><b>${esc(s.name)}</b><span class="sub">${i===0?'Loading port':i===stops.length-1?'Destination':'Transshipment'}</span><span class="sub">${s.planned?'expected ':''}${fd(s.first)}</span></div>`+
      (leg?`<div class="leg">${num(leg.nm)} nm<i><s style="width:${pct}%"></s></i>${leg.done?'done':pct?pct+'%':'to come'}</div>`:'')}).join('')}</div>`:'<span class="muted">Not enough events yet to draw the journey.</span>';
  const g=[];d.events.forEach(e=>{const k=e.type+'|'+e.location+'|'+e.planned,x=g.find(y=>y.k===k);if(x){x.n++;x.ts.push(e.ts)}else g.push({k,e,n:1,ts:[e.ts]})});
  g.sort((a,b)=>a.ts[0]<b.ts[0]?-1:1);const last=g.map((x,i)=>x.e.planned?-1:i).reduce((a,b)=>Math.max(a,b),-1);
  return `${open.length?open.map(a=>alertCard(a,null,false)).join(''):''}
    ${bestEtaBox(d.best_eta,b)}
    <div class="tiles"><div class="tile"><div class="l">First seen ETA</div><div class="v">${fd(b.eta_pod_original)}</div><div class="s">when tracking started</div></div>
      <div class="tile"><div class="l">Current ETA</div><div class="v">${fd(b.eta_pod)}</div><div class="s">${dl==null?'':dl<0?(-dl)+' days past':'in '+dl+' days'}</div></div>
      <div class="tile" style="--k:${c>=2?'var(--warn)':'var(--ok)'}"><div class="l">Change</div><div class="v">${c==null?'n/a':c>0?'+'+c+'d':c<0?c+'d':'None'}</div><div class="s">against first seen ETA</div></div>
      <div class="tile"><div class="l">Sailed</div><div class="v">${fd(b.etd_pol)}</div><div class="s">${b.vessel?esc(b.vessel):''}</div></div></div>
    <div class="card"><h3>Journey</h3><div class="pad">${stepper}</div></div>
    <div class="grid2"><div class="card"><h3>Shipment</h3><div class="pad"><div class="kv">
      <div><span>Booking number</span><span class="mono" style="color:var(--ink)">${esc(b.booking_no)}</span></div><div><span>B/L number</span>${esc(b.bl_no||(d.shipment||{}).bill_of_lading_number||'n/a')}</div>
      <div><span>Shipping line</span>${esc(b.liner||'')} <span class="muted">${esc(b.scac||'')}</span></div><div><span>Current vessel</span>${esc(b.vessel||'n/a')} ${esc(b.voyage||'')}</div>
      <div><span>Vessel IMO</span>${esc(b.vessel_imo||'n/a')}</div><div><span>Transshipment</span>${esc(b.hub||'None seen')}</div>
      <div><span>Last event</span>${fdt(b.last_event_ts)}</div><div><span>Last update from shipping line</span>${fdt(b.last_sync)}</div>
      <div><span>Shipping line checked</span>${fdt(b.line_checked_at)}</div>      </div>
      ${b.remark1||b.remark2?`<p style="margin-bottom:0"><span class="muted">Remarks:</span> ${esc(b.remark1||'')} ${esc(b.remark2||'')}</p>`:''}</div></div>
    <div class="card"><h3>Where is it now<span class="r"><a href="#/shipments/${b.id}/map">Show on map</a></span></h3><div class="pad">${p?`<div class="kv"><div><span>Position</span>${p.lat.toFixed(2)}, ${p.lon.toFixed(2)}</div><div><span>Source</span>${p.source==='ais'?`<span class="tag ok">${esc(srcName(p.src))}</span> <span class="muted">${ageTxt(p.age_h)} old</span>`:'<span class="tag warn">Estimated</span>'}</div>
      ${p.leg?`<div><span>Leg</span>${esc(p.leg)}</div>`:''}${p.nm_left?`<div><span>Distance to go</span>about ${num(p.nm_left)} nm</div>`:''}${p.speed!=null?`<div><span>${p.source==='ais'?'Speed':'Average speed needed'}</span>${p.speed} knots</div>`:''}
      ${p.source==='ais'?`${p.navstat_name?`<div><span>Status</span>${esc(p.navstat_name)}</div>`:''}${p.zone?`<div><span>Sea area</span>${esc(p.zone)}</div>`:''}${p.destination?`<div><span>Heading for</span>${esc(p.destination)}</div>`:''}${p.eta_predicted||p.eta_ais?`<div><span>Ship's ETA</span>${fdt(p.eta_predicted||p.eta_ais)}</div>`:''}<div><span>More</span><a href="#/shipments/${b.id}/vessel">Vessel tab</a></div>`:''}</div>`:(m&&m.vessel_live?`<div class="kv"><div><span>Last heard</span><span class="tag crit">${ageTxt(m.vessel_live.age_h)} ago</span></div><div><span>Position then</span>${m.vessel_live.lat.toFixed(2)}, ${m.vessel_live.lon.toFixed(2)}</div><div><span>More</span><a href="#/shipments/${b.id}/vessel">Vessel tab</a></div></div>`:'<span class="muted">Not at sea at the moment.</span>')}
      <h4 style="margin:16px 0 8px;font:600 13px var(--display);letter-spacing:.08em;text-transform:uppercase;color:var(--muted)">Journey log</h4>
      <ul class="tl">${g.map((x,i)=>`<li class="${x.e.planned?'fut':i===last?'now':''}"><b>${esc(evLabel(x.e))}</b><small>${esc(x.e.location)}${x.e.vessel?' · '+esc(x.e.vessel)+' '+esc(x.e.voyage):''} · ${x.e.planned?'expected ':''}${fdt(x.ts.slice().sort()[0])}${x.n>1?' · '+x.n+' containers':''}</small></li>`).join('')}</ul></div></div></div>`;
}
function detContainers(d){
  const last={};d.events.filter(e=>!e.planned).forEach(e=>{if(!last[e.container_no]||e.ts>last[e.container_no].ts)last[e.container_no]=e});
  return `<div class="card"><div class="wrap"><table><thead><tr><th>Container</th><th>Type</th><th>Status</th><th>Last event</th><th>Holds, fees, pickup</th><th>Weight / seal</th></tr></thead><tbody>
    ${d.containers.map(c=>{const e=last[c.container_no];return `<tr><td><span class="mono">${esc(c.container_no)}</span></td><td>${esc((c.size||'')+' '+(c.ctype||''))}</td><td>${esc(CSTATUS[c.status]||c.status||'n/a')}</td>
      <td>${e?esc(evLabel(e))+'<span class="sub">'+esc(e.location)+' · '+fdt(e.ts)+'</span>':'<span class="muted">None yet</span>'}</td>
      <td>${c.holds.length?'<span class="tag crit">Hold: '+esc(c.holds.join(', '))+'</span> ':''}${c.fees.length?'<span class="tag warn">Fees due</span> ':''}${c.pickup_lfd?'Last free day '+fd(c.pickup_lfd):c.available?'<span class="tag ok">Ready for pickup</span>':'<span class="muted">Not at destination yet</span>'}</td>
      <td>${c.weight_kg?num(c.weight_kg)+' kg':'<span class="muted">n/a</span>'}${c.seal?'<span class="sub">Seal '+esc(c.seal)+'</span>':''}</td></tr>`}).join('')||'<tr><td colspan="6" class="empty">Container numbers appear once the line reports them.</td></tr>'}</tbody></table></div></div>
    <div class="card"><h3>Everything the shipping line reports, per container</h3><div class="pad">${d.containers.map(c=>`<details><summary class="mono">${esc(c.container_no)}</summary><div class="fld">${Object.entries(c.vendor_fields||{}).map(([k,v])=>`<span>${esc(fname(k))}</span><b style="font-weight:500">${esc(typeof v==='string'&&/^\d{4}-\d\d-\d\dT/.test(v)?fdt(v):v)}</b>`).join('')||'<span>No extra data yet</span>'}</div></details>`).join('')||'<span class="muted">None yet</span>'}</div></div>`;
}
function detEvents(d){
  const evs=d.events.slice().sort((a,b)=>(a.ts_utc||a.ts)<(b.ts_utc||b.ts)?-1:1);
  return `<div class="bar"><select id="evc" aria-label="Container"><option value="all">All containers</option>${d.containers.map(c=>`<option>${esc(c.container_no)}</option>`).join('')}</select>
    <label style="display:flex;gap:6px;align-items:center;margin:0;font-weight:500"><input type="checkbox" id="evp" checked> Include expected events</label><span class="grow"></span><a class="btn" href="/api/export/events.csv">Export all events CSV</a></div>
    <div class="card"><div class="wrap"><table><thead><tr><th>Local time at port</th><th>Event</th><th>Place</th><th>Vessel</th><th>Container</th><th>Carrier wording</th></tr></thead><tbody id="evbody">
    ${evs.map(e=>`<tr data-c="${esc(e.container_no)}" data-p="${e.planned?1:0}" style="${e.planned?'color:var(--muted)':''}"><td>${lt(e.ts_utc||e.ts,e.tz)}${e.planned?' <span class="tag">expected</span>':''}</td><td>${esc(evLabel(e))}</td><td>${esc(e.location)}</td><td>${esc(e.vessel||'')}<span class="sub">${esc(e.voyage||'')}</span></td><td class="mono">${esc(e.container_no)}</td><td>${esc(e.raw_name||'')}<span class="sub">${esc(srcWord(e.data_source||e.source))}</span></td></tr>`).join('')||'<tr><td colspan="6" class="empty">No events yet.</td></tr>'}</tbody></table></div></div>`;
}
function detAlerts(d){
  return `<div class="grid2"><div class="card"><h3>Alerts</h3><div class="pad">${d.alerts.length?d.alerts.map(a=>alertCard({...a,booking_no:d.booking.booking_no},null,false)).join(''):'<div class="empty">No alerts for this shipment.</div>'}</div></div>
    <div class="card"><h3>Notes</h3><div class="pad"><form id="noteForm"><textarea id="noteText" rows="3" placeholder="What was agreed with the line or plant" required></textarea><div style="margin-top:8px"><button class="btn pri">Add note</button></div></form>
    ${d.notes.map(n=>`<div style="border-top:1px solid var(--line);margin-top:12px;padding-top:8px"><span class="muted" style="font-size:12px">${esc(n.author||'Someone')} &middot; ${fdt(n.created_at)}</span><div>${esc(n.text)}</div></div>`).join('')}</div></div></div>`;
}
function detVendor(d){
  const L=d.line||{},T=d.tracking_request;
  return `<div class="grid2"><div class="card"><h3>Shipping line</h3><div class="pad">
      ${L.tracking_url?`<a href="${esc(L.tracking_url)}" target="_blank" rel="noopener noreferrer">Open ${esc(L.name||'the line')} tracking page</a>`:'<span class="muted">No line page known yet</span>'}
      ${L.provides?`<p class="muted" style="font-size:12px;margin:12px 0 2px">Data this line supplies</p><div class="chips">${L.provides.map(k=>`<span class="tag ok">${esc(fname(k))}</span>`).join('')}</div>
      <p class="muted" style="font-size:12px;margin:12px 0 2px">Not supplied by this line</p><div class="chips">${(L.does_not_provide||[]).map(k=>`<span class="tag">${esc(fname(k))}</span>`).join('')||'<span class="muted">Nothing missing</span>'}</div>`:''}</div></div>
    <div class="card"><h3>Vendor tracking</h3><div class="pad">${T?`<div class="kv"><div><span>Status</span><span class="tag ${T.status==='created'?'ok':T.status==='failed'?'crit':'warn'}">${esc(T.status)}</span>${T.is_retrying?' retrying':''}</div><div><span>Registered</span>${fdt(T.created_at)}</div>
      <div><span>Last check with shipping line</span>${fdt(d.booking.last_sync)}</div><div><span>Tracking reference</span><span class="mono">${esc((d.booking.provider_ref||'').slice(0,8))}</span></div>${T.failed_reason?`<div style="grid-column:1/-1"><span>Reason</span>${esc(T.failed_reason)}</div>`:''}</div>`:'<span class="muted">Not registered for tracking yet. Use "Refresh this shipment".</span>'}</div></div></div>
    <div class="grid2"><div class="card"><h3>Terminals at the ports</h3><div class="pad">${Object.entries(d.terminals||{}).map(([c,v])=>`<div style="margin-bottom:8px"><b>${esc(v.name||c)}</b> <span class="muted mono">${esc(c)}</span><div class="muted" style="font-size:12.5px">${v.terminals.map(t=>esc(t.name)).join(' · ')||'None listed'}</div></div>`).join('')||'<span class="muted">None yet</span>'}</div></div>
    <div class="card"><h3>Vessels</h3><div class="pad">${d.vessels.map(v=>`<div class="kv" style="margin-bottom:10px"><div><span>Name</span><b>${esc(v.name)}</b></div><div><span>IMO</span>${esc(v.imo)}</div><div><span>MMSI</span>${esc(v.mmsi||'n/a')}</div>
      <div><span>Last position</span>${v.lat!=null?v.lat.toFixed(2)+', '+v.lon.toFixed(2)+' <span class="muted">('+ageTxt(v.age_h)+' ago)</span>':'<span class="muted">None yet</span>'}</div></div>`).join('')||'<span class="muted">None yet</span>'}</div></div></div>
    <div class="card"><h3>ETA history</h3><div class="wrap"><table><thead><tr><th>Seen</th><th>ETD</th><th>ETA</th></tr></thead><tbody>${d.eta_history.map(h=>`<tr><td>${fdt(h.seen_at)}</td><td>${fd(h.etd_pol)}</td><td>${fd(h.eta_pod)}</td></tr>`).join('')||'<tr><td colspan="3" class="empty">No changes recorded yet.</td></tr>'}</tbody></table></div></div>
    <div class="card"><h3>Raw shipment data from the shipping line</h3><div class="pad"><details><summary>Show</summary><div class="fld">${Object.entries(d.shipment||{}).map(([k,v])=>[k,k==='vendor'?srcWord(v):v]).filter(([k,v])=>v!=null&&v!==''&&!(Array.isArray(v)&&!v.length)).map(([k,v])=>`<span>${esc(fname(k))}</span><b style="font-weight:500">${esc(typeof v==='object'?JSON.stringify(v):v)}</b>`).join('')}</div></details></div></div>`;
}
