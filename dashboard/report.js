/* ---------------- CEO report ---------------- */
page(/^#\/report$/,'report',async quiet=>{
  const r=await api('/api/report'),t=r.totals;
  const tone=x=>x.severity==='crit'?'rowcrit':x.severity==='warn'||(x.delay_days||0)>=2?'rowwarn':'';
  const cell=(k,x)=>{const v=x[k];
    if(k==='booking_no')return `<td><a class="mono" href="#/shipments/${x.id}">${esc(v)}</a></td>`;
    if(k==='status')return `<td><span class="pill ${statusClass(v)}">${esc(stLabel(v))}</span></td>`;
    if(k==='delay')return `<td>${v==='-'?'<span class="muted">-</span>':`<span class="tag ${x.delay_days>=5?'crit':x.delay_days>=2?'warn':x.delay_days<=-1?'ok':''}">${esc(v)}</span>`}</td>`;
    if(k==='alert')return `<td>${v==='-'?'<span class="muted">-</span>':`<span class="tag ${x.severity==='crit'?'crit':'warn'}">${x.severity==='crit'?'Critical':'Warning'}</span> ${esc(v)}`}</td>`;
    if(k==='routing')return `<td class="route">${esc(v).split(' &gt; ').join('<em>&rarr;</em>')}</td>`;
    return `<td class="${v==='-'?'muted':''}">${esc(String(v))}</td>`};
  setView(`<div class="subrow"><div><h2 class="pg">Report</h2><p class="pgsub">One row per ongoing shipment, in the CEO's column order. Extra columns on the right. Generated ${esc(r.generated)}.</p></div>
    <div class="bar"><a class="btn pri" href="/api/report.pdf" target="_blank" rel="noopener">Open PDF</a><a class="btn" href="/api/report.xlsx">Download Excel</a><button class="btn" id="rpMail">Email it now</button></div></div>
    <div class="tiles"><div class="tile" style="--k:var(--brand)"><div class="l">Shipments</div><div class="v">${t.shipments}</div></div><div class="tile" style="--k:var(--sea)"><div class="l">Containers</div><div class="v">${t.containers}</div></div>
      <div class="tile" style="--k:var(--warn)"><div class="l">Late (2+ days)</div><div class="v">${t.late}</div></div><div class="tile" style="--k:var(--crit)"><div class="l">Need action</div><div class="v">${t.action}</div></div></div>
    <div class="card"><div class="wrap"><table class="rep"><thead><tr>${r.columns.map((c,i)=>`<th class="${i>=13?'extra':''}">${esc(c.label)}</th>`).join('')}</tr></thead><tbody>
      ${r.rows.map(x=>`<tr class="click ${tone(x)}" data-go="${x.id}">${r.columns.map(c=>cell(c.key,x)).join('')}</tr>`).join('')||`<tr><td colspan="${r.columns.length}" class="empty">No ongoing shipments.</td></tr>`}</tbody></table></div>
      <div class="mapnote">ETA @ POL is the actual gate-in date at the loading port. A dash means the line has not reported it. Highlighted rows: red = critical problem, amber = warning or ETA 2+ days later.</div></div>`);
  $$('tr[data-go]').forEach(tr=>tr.onclick=e=>{if(!e.target.closest('a'))location.hash='#/shipments/'+tr.dataset.go});
  $('#rpMail').onclick=async()=>{try{const x=await post('/api/report/send',{});toast('Report '+x.result,'good')}catch(e){toast(e.message,'bad')}};
});
