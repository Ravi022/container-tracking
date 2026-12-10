/* Management pages: one-page summary, arrival calendar, delay tracker with carrier reliability. */

/* ---------------- CEO summary (print it, or save as PDF from the browser) ---------------- */
page(/^#\/summary$/,'summary',async quiet=>{
  const s=await api('/api/ceo-summary');
  const tile=(l,v,sub,k)=>`<div class="tile" ${k?`style="--k:var(--${k})"`:''}><div class="l">${l}</div><div class="v">${v}</div><div class="s">${sub||''}</div></div>`;
  setView(`<div class="bar" style="justify-content:space-between"><div><h2 class="pg">One-page summary</h2><p class="pgsub">Updated ${esc(s.generated_at)}, next update ${esc((s.next_update||'').slice(11))} (every ${s.update_hours||6} hours). Emailed daily at 8:00. Everything below is from the shipping lines and ship AIS.</p></div>
      <div><button class="btn" onclick="window.print()">Print / save as PDF</button> <button class="btn pri" id="sumMail">Email it now</button></div></div>
    <div class="tiles">${tile('Shipments on the way',s.shipments)}${tile('Containers',s.containers)}${tile('Critical alerts',s.critical,s.warnings+' warnings',s.critical?'crit':'ok')}${tile('Due in 14 days',s.arrivals_14d_containers,'containers')}</div>
    <div class="grid2"><div class="card"><h3>Where everything is</h3><div class="wrap"><table><thead><tr><th>Status</th><th>Shipments</th><th>Containers</th></tr></thead><tbody>${s.by_status.map(r=>`<tr><td>${esc(r.status)}</td><td>${r.shipments}</td><td>${r.containers}</td></tr>`).join('')||'<tr><td colspan="3" class="empty">Nothing tracked yet</td></tr>'}</tbody></table></div></div>
      <div class="card"><h3>Next arrivals (14 days)</h3><div class="wrap"><table><thead><tr><th>ETA</th><th>Booking</th><th>Route</th><th>Containers</th></tr></thead><tbody>${s.arrivals.map(a=>`<tr><td style="white-space:nowrap">${fd(a.eta)}</td><td>${esc(a.booking_no)}</td>${routeCell(a.pol,a.pod)}<td>${a.containers}</td></tr>`).join('')||'<tr><td colspan="4" class="empty">None</td></tr>'}</tbody></table></div></div></div>
    <div class="card"><h3>Cargo at a transshipment port right now<span class="r muted">${s.transshipment.length} shipments &middot; ${s.transshipment.reduce((a,x)=>a+x.containers,0)} containers</span></h3><div class="wrap"><table><thead><tr><th>Booking</th><th>Line</th><th>Loaded at</th><th>Waiting at</th><th>Final port</th><th>Vessel</th><th>Boxes</th><th>Waiting</th><th>Line ETA</th><th>Flag</th></tr></thead><tbody>
      ${s.transshipment.map(t=>`<tr><td><a href="#/shipments/${t.id}">${esc(t.booking_no)}</a></td><td>${esc(t.liner||'')}</td><td>${esc(t.pol||'')}</td><td><b>${esc(t.hub)}</b>${t.since?`<span class="sub">${t.moved_on?'loaded onward':'since'} ${fd(t.since)}</span>`:''}</td><td>${esc(t.pod||'')}</td><td>${esc(t.vessel||'')}</td><td>${t.containers}</td><td>${t.moved_on?'<span class="muted">Left the hub</span>':t.days==null?'<span class="muted">n/a</span>':`<b>${t.days}</b> days`}</td><td>${fd(t.eta)}${t.eta_passed?' <span class="tag crit">passed</span>':''}</td><td>${{check:'<span class="tag warn" title="Probably a missing departure report from the line. Check with the line.">Check data</span>',crit:'<span class="tag crit">Critical</span>',warn:'<span class="tag warn">Warning</span>',ok:'<span class="tag ok">Normal</span>',unknown:'<span class="tag">No hub date</span>',onward:'<span class="tag acc" title="Already loaded on the onward vessel">On onward vessel</span>'}[t.flag]}</td></tr>`).join('')||'<tr><td colspan="10" class="empty">No cargo is waiting at a transshipment port.</td></tr>'}</tbody></table></div>
      <p class="muted" style="font-size:12.5px;padding:0 16px 12px;margin:0">Waiting = time since the line reported arrival at that port. Warning from ${s.hub_limits[0]} days and critical from ${s.hub_limits[1]} days (Settings). A wait over 30 days is marked "Check data": the line has probably not reported the departure.</p></div>
    ${s.congestion&&s.congestion.length?`<div class="card"><h3>Port congestion</h3><div class="pad">${s.congestion.map(c=>`<div style="padding:6px 0"><span class="tag warn">${esc(c.port)}</span> ${esc(c.reasons.join('; '))}</div>`).join('')}</div></div>`:''}
    <div class="card"><h3>Top 5 problems</h3><div class="pad">${s.urgent.map(u=>`<div style="padding:8px 0;border-bottom:1px solid var(--line)"><span class="tag ${u.severity==='crit'?'bad':'warn'}">${u.severity==='crit'?'Critical':'Warning'}</span> <b>${esc(u.booking_no)}</b> ${esc(u.title)}<div class="muted" style="font-size:12.5px">${esc(u.pol||'?')} to ${esc(u.pod||'?')} &middot; ${esc(u.liner||'')} &middot; ${u.containers||1} containers</div><div style="color:var(--accent)">Next: ${esc(u.action||'')}</div></div>`).join('')||'<span class="muted">No open problems.</span>'}</div></div>
    <div class="card"><h3>Biggest ETA delays</h3><div class="wrap"><table><thead><tr><th>Booking</th><th>Route</th><th>First ETA</th><th>Now</th><th>Moved</th></tr></thead><tbody>${s.delays.map(d=>`<tr><td>${esc(d.booking_no)}</td>${routeCell(d.pol,d.pod)}<td>${fd(d.first_eta)}</td><td>${fd(d.eta)}</td><td><span class="tag ${d.moved_days>=3?'crit':'warn'}">+${d.moved_days} days later</span></td></tr>`).join('')||'<tr><td colspan="5" class="empty">No ETA has moved by 2 days or more</td></tr>'}</tbody></table></div></div>`);
  $('#sumMail').onclick=async()=>{try{const r=await post('/api/ceo-summary/send',{});toast('Summary '+r.result,'good')}catch(e){toast(e.message,'bad')}};
});

/* ---------------- Arrival calendar ---------------- */
page(/^#\/calendar$/,'calendar',async quiet=>{
  const c=await api('/api/calendar'+(Q.month?'?month='+encodeURIComponent(Q.month):''));
  const [y,m]=c.month.split('-').map(Number);
  const shift=n=>{const d=new Date(y,m-1+n,1);return d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')};
  const name=new Date(y,m-1,1).toLocaleDateString('en-GB',{month:'long',year:'numeric'});
  let cells='';
  for(let i=0;i<c.first_weekday;i++)cells+='<div class="cal off"></div>';
  for(let d=1;d<=c.days_in_month;d++){
    const key=c.month+'-'+String(d).padStart(2,'0'),items=c.days[key]||[];
    cells+=`<div class="cal ${key===c.today?'today':''}"><b>${d}</b>${items.map(i=>`<a class="calit ${i.arrived?'done':''}" href="#/shipments/${i.id}" title="${esc(i.liner||'')} ${esc(i.vessel||'')} ${esc(i.status||'')}">${esc(i.pol||'?')} &rarr; ${esc(i.pod||'')} &middot; ${i.containers}c<br><span>${esc(i.booking_no)}</span></a>`).join('')}</div>`;
  }
  setView(`<h2 class="pg">Arrival calendar</h2><p class="pgsub">Expected arrival (the line's ETA) at the destination port. ${c.total_shipments} shipments, ${c.total_containers} containers in ${name}. Grey = already arrived.</p>
    <div class="bar"><a class="btn" href="#/calendar?month=${shift(-1)}">&larr; Previous</a><b style="margin:0 12px">${name}</b><a class="btn" href="#/calendar?month=${shift(1)}">Next &rarr;</a><a class="btn" href="#/calendar">This month</a></div>
    <div class="calhead">${['Mon','Tue','Wed','Thu','Fri','Sat','Sun'].map(x=>`<div>${x}</div>`).join('')}</div><div class="calgrid">${cells}</div>`);
});

/* ---------------- Delay tracker + carrier reliability ---------------- */
function etaSpark(points){
  const pts=points.filter(p=>p.t&&p.eta);if(pts.length<2)return '';
  const x=pts.map((p,i)=>i),y=pts.map(p=>+dt(p.eta));const lo=Math.min(...y),hi=Math.max(...y,lo+864e5);
  const W=260,H=70,px=i=>10+i*(W-20)/(pts.length-1),py=v=>H-10-(v-lo)/(hi-lo)*(H-20);
  return `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="ETA over time"><polyline fill="none" stroke="var(--accent)" stroke-width="2" points="${pts.map((p,i)=>px(i)+','+py(+dt(p.eta))).join(' ')}"/>${pts.map((p,i)=>`<circle cx="${px(i)}" cy="${py(+dt(p.eta))}" r="3.5" fill="var(--accent)"><title>${fdt(p.t)}: ETA ${fd(p.eta)}</title></circle>`).join('')}</svg>`;
}
page(/^#\/delays$/,'delays',async quiet=>{
  const r=await api('/api/delays');
  setView(`<h2 class="pg">Delay tracker</h2><p class="pgsub">How far each shipment's ETA has moved since we first saw it. Click a row for the history.</p>
    <div class="card"><div class="wrap"><table><thead><tr><th>Booking</th><th>Route</th><th>Line</th><th>First ETA</th><th>ETA now</th><th>Moved</th><th>Changes</th></tr></thead><tbody>
    ${r.delays.map((d,i)=>`<tr data-dl="${i}" style="cursor:pointer"><td><a href="#/shipments/${d.id}">${esc(d.booking_no)}</a></td>${routeCell(d.pol,d.pod)}<td>${esc(d.liner||'')}</td><td>${fd(d.first_eta)}</td><td>${fd(d.eta)}</td><td><span class="tag ${d.moved_days>=5?'bad':d.moved_days>=2?'warn':d.moved_days<0?'ok':''}">${d.moved_days>0?'+':''}${d.moved_days} days</span></td><td>${d.changes}</td></tr>
      <tr id="dh${i}" hidden><td colspan="8"><div style="display:flex;gap:24px;flex-wrap:wrap;align-items:center">${etaSpark(d.points)||'<span class="muted">Only one ETA seen so far</span>'}<div>${d.history.map(h=>`<div class="muted" style="font-size:12.5px">${fdt(h.seen_at)}: ETA ${fd(h.eta)} (${h.change_days>0?'+':''}${h.change_days} days)</div>`).join('')}</div></div></td></tr>`).join('')||'<tr><td colspan="8" class="empty">No ETA has changed yet. Changes appear here as the lines revise their schedules.</td></tr>'}</tbody></table></div></div>
    <h2 class="pg" style="margin-top:28px">Carrier reliability</h2><p class="pgsub">On time = the ETA is within 2 days of the first ETA we saw. The more shipments, the more meaningful the numbers.</p>
    <div class="card"><div class="wrap"><table><thead><tr><th>Line</th><th>Shipments</th><th>On time</th><th>Average ETA change</th><th>Worst</th><th>Rollovers</th><th>Average transit (days)</th></tr></thead><tbody>
    ${r.reliability.map(l=>`<tr><td>${esc(l.liner)}</td><td>${l.shipments}</td><td>${l.on_time_pct==null?'n/a':`<span class="tag ${l.on_time_pct>=80?'ok':l.on_time_pct>=50?'warn':'bad'}">${l.on_time_pct}%</span> <span class="muted">of ${l.judged}</span>`}</td><td>${l.avg_slip_days==null?'n/a':(l.avg_slip_days>0?'+':'')+l.avg_slip_days}</td><td>${l.worst_slip_days==null?'n/a':(l.worst_slip_days>0?'+':'')+l.worst_slip_days}</td><td>${l.rollovers}</td><td>${l.avg_transit_days==null?'n/a':l.avg_transit_days}</td></tr>`).join('')||'<tr><td colspan="7" class="empty">No data yet</td></tr>'}</tbody></table></div></div>`);
  $$('[data-dl]').forEach(tr=>tr.onclick=e=>{if(e.target.tagName==='A')return;const h=$('#dh'+tr.dataset.dl);h.hidden=!h.hidden});
});
