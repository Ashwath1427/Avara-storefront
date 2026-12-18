(() => {
  const $ = s => document.querySelector(s);
  const state = { csrf:'', actor:'', panel:'overview', tool:'', pending:new Map(), controllers:new Set(), pageHidden:false };
  const labels = {overview:'Overview',customers:'Customers',installations:'Installations',activity:'Activity',more:'More'};
  const el=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined&&text!==null)n.textContent=String(text);return n;};
  const wipe=p=>(p.id==='panel-overview'?[p]:p.querySelectorAll('#customer-results,#install-results,#activity-results,#tool-results')).forEach(x=>x.replaceChildren());
  function wipeAll(){state.controllers.forEach(c=>c.abort());document.querySelectorAll('[data-panel]').forEach(wipe);document.querySelectorAll('input[type=search]').forEach(x=>x.value='');}
  function showLogin(message='') { wipeAll(); state.csrf=''; $('#dashboard').hidden=true; $('#tabs').hidden=true; $('#signout').hidden=true; $('#login').hidden=false; $('#login-message').textContent=message; }
  function showDashboard(session) { state.csrf=session.csrf||state.csrf; state.actor=session.actor||state.actor; $('#login').hidden=true; $('#dashboard').hidden=false; $('#tabs').hidden=false; $('#signout').hidden=false; $('#login-message').textContent=''; openPanel('overview'); }
  async function api(path,method='GET',body) {
    const headers={Accept:'application/json'}; if(body!==undefined)headers['Content-Type']='application/json'; if(method!=='GET')headers['X-CSRF-Token']=state.csrf;
    const controller=new AbortController();state.controllers.add(controller);let r;try{r=await fetch(path,{method,credentials:'same-origin',cache:'no-store',headers,body:body===undefined?undefined:JSON.stringify(body),signal:controller.signal});}finally{state.controllers.delete(controller);}
    if(r.status===401){showLogin('Your Owner session expired. Sign in again.');throw new Error('Owner session expired.');}
    let data={}; try{data=await r.json();}catch{}
    if(!r.ok)throw new Error(data.detail||`Request failed (${r.status}).`);
    return data;
  }
  function stat(label,value,note='Server data') { const c=el('article','stat-card');c.append(el('small','',label),el('strong','',value),el('p','',note));return c; }
  function card(title,lines=[],tag='') { const c=el('article','data-card');c.append(el('h3','',title));lines.filter(x=>x!==undefined&&x!==null&&x!=='').forEach(x=>c.append(el('p','',x)));if(tag)c.append(el('span','tag',tag));return c; }
  function empty(text) { return el('div','empty-card',text); }
  async function once(key, fn) { if(state.pending.has(key))return state.pending.get(key);const p=fn().finally(()=>state.pending.delete(key));state.pending.set(key,p);return p; }
  function panelMessage(panel,message){panel.replaceChildren(empty(message));}
  function section(title,note='') { const n=el('div','section-head');n.append(el('h2','',title),el('span','',note));return n; }
  async function loadOverview() {
    const root=$('#panel-overview');root.replaceChildren((function(){const n=el('div','skeleton');for(let i=0;i<4;i++)n.append(el('i'));return n;})());
    try {
      const [orders,ents,ai,calls,audit]=await Promise.all([
        api('/api/owner/license-orders?status=recent'),api('/api/owner/entitlements'),api('/api/owner/ai'),api('/api/owner/calls'),api('/api/owner/audit?limit=6')
      ]);
      const rows=Array.isArray(ents.entitlements)?ents.entitlements:[], now=Number(ents.server_time||Math.floor(Date.now()/1000));
      const active=rows.filter(x=>x.state==='active'&&(!x.expires_at||x.expires_at>now));
      const paid=active.filter(x=>!['free','pro_trial'].includes(x.plan_id));
      const free=active.filter(x=>x.plan_id==='free'), trials=active.filter(x=>x.plan_id==='pro_trial');
      const soon=active.filter(x=>x.expires_at&&x.expires_at>now&&x.expires_at<now+7*86400);
      const installs=new Set(active.map(x=>x.installation_id).filter(Boolean)).size;
      root.replaceChildren();const grid=el('div','stats');[
        stat('Active installations',installs,`From ${rows.length} entitlements returned (max 300)`),
        stat('Paid-plan entitlements',paid.length,'Not a verified customer or revenue count'),
        stat('Free entitlements',free.length,'Server-reported AVARA Free'),
        stat('Trial entitlements',trials.length,'Server-reported trial'),
        stat('Expiring in 7 days',soon.length,'Based on returned active entitlements'),
        stat('Pending order actions',orders.counts?.pending||0,'Existing order records')
      ].forEach(x=>grid.append(x));root.append(grid);
      root.append(section('Account and payment metrics','Not exposed by safe read-only APIs'));root.append(stat('Registered accounts','Unavailable','The existing account list also links installations; excluded to keep this view read-only'));root.append(stat('Verified paying customers','Unavailable','Existing summaries do not reconcile verified payment records'));root.append(stat('Manual assignments','Unavailable','The current read responses do not authoritatively label manual plans'));root.append(section('Verified revenue','Unavailable from current read APIs'),empty('Revenue is not estimated from plan prices. This dashboard will show it only when verified payment records are available.'));
      root.append(section('Service status','Current server responses'));
      root.append(card('AVARA AI',[`Enabled: ${ai.enabled?'Yes':'No'}`,`Ready: ${ai.ready?'Yes':'No'}`,`Usage records: ${Number(ai.messages||0)}`],'Server-reported'));
      root.append(card('AVARA Calls',[`Enabled: ${calls.enabled?'Yes':'No'}`,`Paired phones: ${Number(calls.phones||0)}`,`Waiting: ${Number(calls.waiting||0)}`],'Server-reported'));
      root.append(section('Recent activity','Latest 6 entries'));
      const entries=Array.isArray(audit.entries)?audit.entries:[];if(!entries.length)root.append(empty('No recent audit activity.'));
      entries.forEach(x=>root.append(card(x.action||'Activity',[`${x.actor||'Owner'} · ${date(x.at)}`,x.target?`Target ${x.target}`:''])));
      if((orders.counts?.pending||0)>0)root.prepend(el('div','message status-warn',`${orders.counts.pending} order record(s) are awaiting Owner review.`));
    } catch(e) { panelMessage(root,e.message); }
  }
  function date(t){const n=Number(t);return n?new Date(n*1000).toLocaleString(): 'Time unavailable';}
  async function loadInstallations(query='') {
    const root=$('#install-results');root.replaceChildren(el('div','skeleton'));const q=query.trim();
    if(q&&!q.includes('@')&&!/^#?\d+$/.test(q)&&!/^ins_[0-9a-f]{24}$/i.test(q)&&!/^AVR-[A-Z0-9-]+$/i.test(q)){panelMessage(root,'Search by customer email, entitlement/order number, activation code or installation ID.');return;}
    try { const data=await api('/api/owner/entitlements'+(q?'?q='+encodeURIComponent(q):'')); const rows=Array.isArray(data.entitlements)?data.entitlements:[];root.replaceChildren(section('Subscriptions & installations',`${rows.length} shown · max 300`));if(!rows.length){root.append(empty('No matching installation or plan records.'));return;}
      rows.forEach(x=>{const usage=x.usage&&typeof x.usage==='object'?Object.entries(x.usage).map(([k,v])=>`${k}: ${typeof v==='object'?JSON.stringify(v):v}`).join(' · '):'';root.append(card(x.plan_name||'Plan',[`${x.customer_name||'Customer name unavailable'}${x.customer_email?' · '+x.customer_email:''}`,`${x.platform||'Platform unavailable'} · ${x.state||'status unavailable'}`,`First seen ${date(x.first_seen)} · Last seen ${date(x.last_seen)}`,x.expires_at?`Expires ${date(x.expires_at)}`:'',usage],x.plan_id||'Plan'))});
    }catch(e){panelMessage(root,e.message);}
  }
  let searchTimer=0;
  async function loadCustomers(query='') {
    const root=$('#customer-results');root.replaceChildren(el('div','skeleton'));const q=query.trim();
    try {let data;if(q){data=await api('/api/owner/license-orders?status=all&q='+encodeURIComponent(q));}else{data=await api('/api/owner/license-orders?status=recent');}
      const rows=Array.isArray(data.orders)?data.orders:[];root.replaceChildren(section(q?'Matching order-backed customer records':'Recent customer order records',`${rows.length} shown`));
      if(!rows.length){root.append(empty(q?'No matching order records.':'No recent orders. Search by email, order number, code or installation ID.'));return;}
      rows.slice(0,100).forEach(x=>root.append(card(x.customer_email||x.name||'Customer record',[`Order ${x.id??'—'} · ${x.plan||x.plan_name||'Plan unavailable'}`,`${x.platform||'Platform unavailable'} · ${x.status||'Status unavailable'}`,x.created?`Created ${date(x.created)}`:'',x.installation_id?`Installation ${x.installation_id}`:''],x.source||'Order')));
      if(rows.length>100)root.append(empty('Showing first 100 returned rows. Narrow the search for more detail.'));
      root.append(el('p','fine',q?'Results are limited to order-backed records. Accounts without orders are not included.':'Recent view includes pending and recently decided order records.'));
    }catch(e){panelMessage(root,e.message);}
  }
  async function loadActivity(){const root=$('#activity-results');root.replaceChildren(el('div','skeleton'));try{const d=await api('/api/owner/audit?limit=100'),rows=Array.isArray(d.entries)?d.entries:[];root.replaceChildren(section('Audit activity',`${rows.length} recent records`));if(!rows.length)root.append(empty('No audit events are available.'));rows.forEach(x=>root.append(card(x.action||'Activity',[date(x.at),`Actor: ${x.actor||'Unknown'}`,x.target?`Target: ${x.target}`:'',x.detail?`Details: ${safeDetail(x.detail)}`:''])))}catch(e){panelMessage(root,e.message)}}
  function safeDetail(v){try{return JSON.stringify(v).slice(0,240)}catch{return 'Details unavailable'}}
  const tools=[['codes','⌑','Codes & orders'],['asp','↗','ASP partners'],['reviews','☆','Reviews'],['ai','✦','AI management'],['calls','◉','Calls'],['emails','✉','Email log'],['subscriptions','▣','Subscriptions'],['number-lock','◈','Number lock'],['full-owner','↗','Full Owner dashboard']];
  function showMoreMenu(){const menu=$('#more-menu'),out=$('#tool-results');out.hidden=true;menu.hidden=false;menu.replaceChildren();tools.forEach(([id,icon,title])=>{const b=el('button','tool-button');b.type='button';b.dataset.tool=id;b.append(el('span','',icon),document.createTextNode(title));b.addEventListener('click',()=>openTool(id,title));menu.append(b);});}
  async function openTool(id,title){if(id==='full-owner'){location.href='/owner';return;}state.tool=id;const menu=$('#more-menu'),out=$('#tool-results');menu.hidden=true;out.hidden=false;out.replaceChildren(el('div','subhead'));out.firstChild.append(Object.assign(el('button','','← More'),{type:'button'}),el('strong','',title));out.firstChild.querySelector('button').addEventListener('click',showMoreMenu);out.append(el('div','skeleton'));
    const endpoints={codes:'/api/owner/license-orders?status=recent',asp:'/api/owner/asp/dashboard',reviews:'/api/admin/reviews',ai:'/api/owner/ai',calls:'/api/owner/calls',emails:'/api/owner/emails?bin=false',subscriptions:'/api/owner/entitlements'};
    if(id==='number-lock'){out.replaceChildren(...[out.firstChild,empty('This Owner section is not exposed in the PWA. Open the existing Owner dashboard to view the protected lock controls.')]);return;}
    try{const data=await api(endpoints[id]);renderTool(id,data,out)}catch(e){panelMessage(out,e.message);}
  }
  function renderTool(id,data,out){out.replaceChildren(out.firstChild);const root=out;
    if(id==='codes'){root.append(section('Recent codes & orders',`${(data.orders||[]).length} records`));const counts=data.counts||{};root.append(el('div','stats'));Object.entries(counts).slice(0,6).forEach(([k,v])=>root.lastChild.append(stat(k,v,'Server count')));(data.orders||[]).slice(0,80).forEach(x=>root.append(card(x.customer_email||`Order ${x.id}`,[`${x.plan||x.plan_name||'Plan'} · ${x.status||'Status unavailable'}`,`${x.platform||'Platform unavailable'} · ${date(x.created)}`,x.code?`Code ${x.code}`:'',x.installation_id?`Installation ${x.installation_id}`:''],x.source||'Order')));if(!data.orders?.length)root.append(empty('No recent order records.'));return;}
    if(id==='reviews'){const rows=data.reviews||[];root.append(section('Customer reviews',`${rows.length} returned`));rows.slice(0,100).forEach(x=>root.append(card(x.name||'Review',[x.body||'',x.status||'Status unavailable',date(x.created)])));if(!rows.length)root.append(empty('No reviews returned.'));return;}
    if(id==='subscriptions'){const rows=data.entitlements||[];root.append(section('Subscription records',`${rows.length} shown · read-only`));rows.forEach(x=>root.append(card(x.plan_name||'Plan',[`${x.customer_name||'Customer'}${x.customer_email?' · '+x.customer_email:''}`,`${x.state||'Status unavailable'} · ${x.platform||'Platform unavailable'}`,x.expires_at?`Expires ${date(x.expires_at)}`:'',x.source_order_id?`Order-backed · #${x.source_order_id}`:x.legacy_order_id?`Legacy order · #${x.legacy_order_id}`:'Source not recorded'],x.plan_id||'')));if(!rows.length)root.append(empty('No subscription records.'));root.append(empty('Plan changes, pause, cancel and extension actions are disabled while subscription authorization is under separate review.'));return;}
    const entries= id==='asp'?(data.referrals||data.partners||[]):id==='ai'?(data.accounts||[]):id==='calls'?(data.days||data.phones_list||[]):(data.emails||data.messages||[]);
    root.append(section(({asp:'ASP partner summary',ai:'AI management status',calls:'Calls status',emails:'Email records'})[id]||'Server data','Read-only'));
    const summaryKeys={asp:['month','joined','pending','income_paise','join_target','income_target_paise'],ai:['enabled','ready','messages','calls','beta_only'],calls:['enabled','phones','waiting'],emails:['total','sent','failed','bin']};
    const stats=el('div','stats');(summaryKeys[id]||[]).forEach(k=>{if(data[k]!==undefined)stats.append(stat(k.replaceAll('_',' '),data[k],'Server-reported'));});if(stats.childElementCount)root.append(stats);
    if(id==='ai'&&data.keys){root.append(card('Provider configuration',Object.entries(data.keys).map(([k,v])=>`${k}: ${v?'configured':'not configured'}`),'Key values are not returned'));}
    if(entries.length)entries.slice(0,60).forEach(x=>{const vals=Object.entries(x).filter(([k,v])=>!/(key|token|secret|password|csrf)/i.test(k)&&v!==null&&typeof v!=='object').slice(0,5).map(([k,v])=>`${k.replaceAll('_',' ')}: ${v}`);root.append(card(x.name||x.email||x.action||x.plan||'Record',vals));});else root.append(empty(id==='emails'?'No email records are available in this response.':'This API does not return a mobile detail list for this section.'));
  }
  function openPanel(name){state.panel=name;state.tool='';document.querySelectorAll('#tabs [data-tab]').forEach(b=>b.setAttribute('aria-selected',String(b.dataset.tab===name)));document.querySelectorAll('[data-panel]').forEach(p=>{const active=p.dataset.panel===name;p.hidden=!active;p.classList.toggle('active',active);if(!active)wipe(p);});$('#page-title').textContent=labels[name]||'Overview';$('#page-subtitle').textContent=name==='overview'?'Live read-only data from the AVARA server':name==='more'?'More Owner tools · read-only mobile access':'Server-authorized, online-only data';if(name==='overview')loadOverview();if(name==='customers')loadCustomers($('#customer-search').value);if(name==='installations')loadInstallations($('#install-search').value);if(name==='activity')loadActivity();if(name==='more')showMoreMenu();}
  document.querySelectorAll('#tabs [data-tab]').forEach((b,i,arr)=>{b.addEventListener('click',()=>openPanel(b.dataset.tab));b.addEventListener('keydown',e=>{if(!['ArrowLeft','ArrowRight'].includes(e.key))return;e.preventDefault();arr[(i+(e.key==='ArrowRight'?1:-1)+arr.length)%arr.length].focus();});});
  $('#refresh').addEventListener('click',()=>openPanel(state.panel));
  $('#customer-search').addEventListener('input',()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>loadCustomers($('#customer-search').value),350);});
  $('#install-search').addEventListener('input',()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>loadInstallations($('#install-search').value),350);});
  $('#login-form').addEventListener('submit',async e=>{e.preventDefault();const field=$('#owner-key'),button=e.submitter;button.disabled=true;$('#login-message').textContent='Signing in…';const key=field.value;field.value='';try{const r=await fetch('/api/owner/login',{method:'POST',credentials:'same-origin',cache:'no-store',headers:{'Content-Type':'application/json',Accept:'application/json'},body:JSON.stringify({key})});let d={};try{d=await r.json()}catch{}if(!r.ok)throw new Error(d.detail||`Sign-in failed (${r.status}).`);state.csrf=d.csrf||'';showDashboard({actor:'owner:session',csrf:state.csrf});}catch(err){$('#login-message').textContent=err.message;field.value='';field.focus();}finally{button.disabled=false;}});
  $('#signout').addEventListener('click',async()=>{const b=$('#signout');b.disabled=true;try{await api('/api/owner/logout','POST',{});showLogin('Signed out. The server session was revoked.');}catch(e){$('#notice').textContent=e.message;}finally{b.disabled=false;}});
  $('#resume').addEventListener('click',async()=>{const cover=$('#privacy-cover');try{const session=await api('/api/owner/session');cover.hidden=true;$('#dashboard').hidden=false;$('#tabs').hidden=false;showDashboard(session);}catch(e){cover.hidden=true;showLogin(e.message);}});
  document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='hidden'&&!$('#dashboard').hidden){state.pageHidden=true;$('#dashboard').hidden=true;$('#tabs').hidden=true;$('#privacy-cover').hidden=false;wipeAll();state.pending.clear();}});
  if('serviceWorker'in navigator)addEventListener('load',()=>navigator.serviceWorker.register('/owner/app/sw.js',{scope:'/owner/app/'}).catch(()=>{}),{once:true});
  api('/api/owner/session').then(showDashboard).catch(()=>showLogin());
})();