/* ---------------- Groups and share links ---------------- */
const SHARE_BASE={url:''};
const shareUrl=t=>(SHARE_BASE.url||location.origin)+'/s/'+t;
const copyText=async t=>{try{await navigator.clipboard.writeText(t);toast('Link copied','good')}catch(e){prompt('Copy this link',t)}};
const localNote=()=>SHARE_BASE.url?'':`<p class="muted" style="margin:10px 0 0;font-size:12.5px">This link starts with <b>${esc(location.origin)}</b>, so it only opens from this computer or network. For a buyer outside, put the dashboard on an address they can reach and set <span class="mono">public_url</span> in config.json.</p>`;

function shareDialog(sc,after){
  const opts=[['7','7 days'],['30','30 days'],['90','90 days'],['365','1 year'],['never','No expiry']];
  modal('Share '+sc.title,`<p style="margin:0 0 10px" class="muted">Anyone with the link can see ${sc.kind==='group'?'the shipments of this group':'this shipment'}: route, status, expected arrival, vessel and container numbers. No login. Alerts, notes, penalties and other shipments are never shown.</p>
    <div class="form"><div class="full"><label for="sh_label">Name of the link (what the buyer sees as the title)</label><input id="sh_label" value="${esc(sc.title.charAt(0).toUpperCase()+sc.title.slice(1))}"></div>
    <div><label for="sh_days">Link works for</label><select id="sh_days">${opts.map(([v,l])=>`<option value="${v}" ${v==='30'?'selected':''}>${l}</option>`).join('')}</select></div>
    <div><label>&nbsp;</label><label style="display:flex;gap:8px;align-items:center;font-weight:400"><input type="checkbox" id="sh_map" checked> Show the ship on a map</label></div></div>`,
    {ok:'Create link',onOk:async v=>{
      const d={kind:sc.kind,label:$('#sh_label',v).value,days:$('#sh_days',v).value,show_map:$('#sh_map',v).checked};
      if(sc.kind==='group'){d.group_by=sc.group_by;d.group_value=sc.group_value}else d.booking_id=sc.booking_id;
      const r=await post('/api/shares',d);SHARE_BASE.url=r.public_url||'';
      const url=shareUrl(r.share.token);
      modal('Link ready',`<p style="margin:0 0 8px">Send this to the buyer:</p><input readonly id="sh_url" value="${esc(url)}" style="width:100%;font-family:var(--mono,monospace)" onclick="this.select()">
        <p class="muted" style="margin:10px 0 0;font-size:12.5px">${r.share.expires_at?'Works until '+esc(fd(r.share.expires_at))+'. ':'Never expires. '}Anyone who has it can open it, so send it only to the person it is meant for. You can switch it off any time on the Groups page.</p>${localNote()}`,{ok:'Copy link',onOk:async()=>{await copyText(url);return false},cancel:'Close'});
      if(after)after();}});
}

page(/^#\/groups$/,'groups',async quiet=>{
  const by=(Q.by&&['group_name','pod'].includes(Q.by))?Q.by:'group_name';
  const [g,sh]=await Promise.all([api('/api/groups?by='+by),api('/api/shares')]);
  SHARE_BASE.url=sh.public_url||'';
  const stateTag=s=>`<span class="tag ${s==='active'?'ok':s==='expired'?'warn':'crit'}">${s}</span>`;
  const titleOf=s=>s.kind==='booking'?'Shipment':'Group';
  setView(`<h2 class="pg">Groups</h2><p class="pgsub">See all shipments of an order or a destination together, and share one link for the whole group.</p>
    <div class="bar"><div class="seg">${Object.entries(g.options).map(([k,l])=>`<a class="btn ${k===by?'pri':''}" href="#/groups?by=${k}">${esc(l)}</a>`).join(' ')}</div>
      <span class="muted">${by==='group_name'?'Type a group or order name in Edit on each shipment to build groups.':''}</span></div>
    ${g.groups.map(x=>`<div class="card"><h3>${esc(x.name)}<span class="r">${x.value?`<button class="btn sm" data-share="${esc(x.value)}">Share this group</button>`:''}</span></h3>
      <div class="pad"><div class="tiles" style="margin-bottom:8px"><div class="tile"><div class="l">Shipments</div><div class="v">${x.shipments.length}</div></div><div class="tile"><div class="l">Containers</div><div class="v">${x.containers}</div></div>
      <div class="tile"><div class="l">On the way</div><div class="v">${x.at_sea}</div></div><div class="tile"><div class="l">Arrived</div><div class="v">${x.arrived}</div></div>
      <div class="tile"><div class="l">Arrivals</div><div class="v" style="font-size:18px">${x.first_eta?fd(x.first_eta)+(x.last_eta&&x.last_eta.slice(0,10)!==x.first_eta.slice(0,10)?' to '+fd(x.last_eta):''):'n/a'}</div></div></div>
      <div class="wrap"><table><thead><tr><th>Shipment</th><th>Route</th><th>Line</th><th>Status</th><th>ETA</th></tr></thead><tbody>${x.shipments.map(s=>`<tr class="click ${s.closed?'closed':''}" onclick="location.hash='#/shipments/${s.id}/overview'"><td class="mono">${esc(s.booking_no)}<span class="sub">${s.containers} containers</span></td><td>${esc(s.pol||'')} &rarr; ${esc(s.pod||'')}</td><td>${esc(s.liner||'')}</td><td>${esc(stLabel(s.status)||'Not started')}</td><td>${fd(s.eta)}</td></tr>`).join('')}</tbody></table></div></div></div>`).join('')||'<div class="empty">No shipments yet.</div>'}
    <div class="card"><h3>Share links<span class="r muted" style="font-size:12.5px">every link you have created</span></h3><div class="wrap"><table><thead><tr><th>Link</th><th>Covers</th><th>Created</th><th>Expires</th><th>Views</th><th>Status</th><th></th></tr></thead><tbody>
      ${sh.shares.map(s=>`<tr><td>${esc(s.label)}</td><td>${titleOf(s)}</td><td>${fd(s.created_at)}</td><td>${s.expires_at?fd(s.expires_at):'never'}</td><td>${s.views}${s.last_viewed_at?`<span class="sub">last ${fdt(s.last_viewed_at)}</span>`:''}</td><td>${stateTag(s.state)}</td>
        <td>${s.state==='active'?`<button class="btn sm" data-copy="${esc(s.token)}">Copy link</button> <button class="btn sm bad" data-revoke="${s.id}">Switch off</button>`:''}</td></tr>`).join('')||'<tr><td colspan="7" class="empty">No links yet. Open a shipment and press Share, or share a group above.</td></tr>'}</tbody></table></div>${localNote()}</div>`);
  $$('[data-share]').forEach(b=>b.onclick=()=>{const v=b.dataset.share;shareDialog({kind:'group',group_by:by,group_value:v,title:g.options[by]+': '+v},()=>route(true))});
  $$('[data-copy]').forEach(b=>b.onclick=()=>copyText(shareUrl(b.dataset.copy)));
  $$('[data-revoke]').forEach(b=>b.onclick=()=>confirmBox('Switch this link off?','The buyer will no longer be able to open it. This cannot be undone (you can create a new link).',async()=>{await post('/api/shares/'+b.dataset.revoke+'/revoke',{});toast('Link switched off','good');route(true)},'Switch off'));
});
