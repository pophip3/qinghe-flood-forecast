'use strict';
const $ = id => document.getElementById(id);
const state = {datasets:[], params:[], runs:[], schedules:[], selectedRun:null, runOffset:0, user:null, token:sessionStorage.getItem("qh-token")||""};
const escapeHtml = text => String(text??'').replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const fnum = (v,n=3) => v===null||v===undefined?"—":Number(v).toLocaleString('zh-CN',{maximumFractionDigits:n,minimumFractionDigits:0});
const dt = iso => iso ? iso.replace('T',' ').slice(0,19) : '—';
const tag = (value,bad=false) => `<span class="tag ${bad?'bad':''}">${escapeHtml(value)}</span>`;
const table = (head,rows) => `<table><thead><tr>${head.map(x=>`<th>${escapeHtml(x)}</th>`).join('')}</tr></thead><tbody>${rows.join('')||`<tr><td colspan="${head.length}">暂无记录</td></tr>`}</tbody></table>`;
let noticeTimer;
function notify(msg,error=false){const el=$('notice');el.hidden=false;el.className='notice'+(error?' error':'');el.textContent=msg;clearTimeout(noticeTimer);noticeTimer=setTimeout(()=>el.hidden=true,7000)}
const statusName = v => ({completed:'已计算',pending:'待审核',issued:'已签发',rejected:'已退回'}[v]||v);
const roleName = v => ({admin:'管理员',forecaster:'预报员',reviewer:'审核员',viewer:'只读用户'}[v]||v);
const canWrite = () => ['admin','forecaster'].includes(state.user?.role);
const canManage = () => state.user?.role==='admin';
const canReview = () => ['admin','reviewer'].includes(state.user?.role);
function showLogin(){state.token='';state.user=null;state.selectedRun=null;sessionStorage.removeItem('qh-token');document.querySelector('.layout').hidden=true;$('login-panel').hidden=false;$('identity').textContent='';$('logout').hidden=true;}
function applyRole(){
 $('login-panel').hidden=true;document.querySelector('.layout').hidden=false;$('logout').hidden=false;
 $('identity').textContent=state.user.username+' / '+roleName(state.user.role);
 document.querySelector('[data-target=quality]').hidden=!canReview();$('quality-run').hidden=!canManage();
 for(const [id,allowed] of [['upload-form',canWrite()],['forecast-form',canWrite()],['schedule-form',canWrite()],['param-form',canManage()],['warning-rule-form',canManage()],['ensemble-form',canWrite()],['correction-form',canWrite()],['model-register',canManage()],['model-rollout-form',canManage()]]){
   $(id).querySelectorAll('input,select,button,textarea').forEach(x=>x.disabled=!allowed);
 }
}
async function request(url,options={}){
 const headers=new Headers(options.headers||{});if(state.token)headers.set('Authorization','Bearer '+state.token);
 const r=await fetch(url,{...options,headers});if(r.status===401&&url!=='/api/auth/login')showLogin();let data;try{data=await r.json()}catch{throw Error('服务器响应不是 JSON')}
 if(!r.ok)throw Error(typeof data.detail==='string'?data.detail:JSON.stringify(data.detail||data));return data;
}
const post=(url,body)=>request(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
function navigate(tab){document.querySelectorAll('.nav-button').forEach(x=>x.classList.toggle('active',x.dataset.target===tab));document.querySelectorAll('.page').forEach(x=>x.classList.toggle('active',x.id===tab));window.scrollTo({top:0,behavior:'smooth'});if(tab==='model-admin')refreshModels().catch(e=>notify(e.message,true));if(tab==='quality')refreshQuality().catch(e=>notify(e.message,true));if(tab==='forecast')setTimeout(()=>drawChart(state.selectedRun?.points),50);if(tab==='correction'){refreshCorrections().catch(e=>notify(e.message,true));setTimeout(()=>drawCorrection(state.selectedCorrection?.result),50)}if(tab==='warnings')refreshWarnings(true).catch(e=>notify(e.message,true));if(tab==='ensemble'){refreshEnsembles().catch(e=>notify(e.message,true));setTimeout(()=>drawEnsemble(state.selectedEnsemble?.result),50)}}
function selectOptions(select,rows,value,label,first){const prev=select.value;select.innerHTML=(first||'')+rows.map(row=>`<option value="${row[value]}">${escapeHtml(label(row))}</option>`).join('');if([...select.options].some(x=>x.value===prev))select.value=prev}
function parameterLabel(p){return `${p.scenario} v${p.version}${p.is_active?'（当前）':''}`}
function dataLabel(d){return `${d.event_name} v${d.version} · ${d.source==='demo'?'教学示例':'自行导入'}`}
async function refresh(){
 const [o,d,p,r,ing,a,s]=await Promise.all(['/api/overview','/api/datasets','/api/parameters','/api/forecasts','/api/ingestions','/api/audit','/api/schedules'].map(u=>request(u)));
 state.datasets=d;state.params=p;state.runs=r;state.schedules=s;
 selectOptions($('correction-run'),r,'id',x=>`#${x.id} / ${x.event_name} v${x.data_version} / ${x.scenario}`);
 selectOptions($('ensemble-run'),r,'id',x=>`#${x.id} / ${x.event_name} v${x.data_version} / ${x.scenario}`);
 await refreshWarnings(false);
 $('stat-datasets').textContent=o.datasets;$('stat-runs').textContent=o.runs;$('stat-issued').textContent=o.issued;$('stat-issues').textContent=o.quality_issues;
 $('active-name').textContent=o.active_parameter?`${o.active_parameter.scenario} v${o.active_parameter.version}`:'—';
 const runRows = r.map(x=>`<tr><td>#${x.id}</td><td>${escapeHtml(x.event_name)} v${x.data_version}</td><td>${fnum(x.metrics.DC,6)}</td><td>${fnum(x.metrics['RMSE(m³/s)'])}</td><td>${tag(statusName(x.status),x.status==='rejected')}</td><td><button data-run="${x.id}">查看</button></td></tr>`);
 $('recent-runs').innerHTML=table(['编号','事件','DC','RMSE (m³/s)','状态','操作'],runRows.slice(0,5));
 selectOptions($('filter-event'),[...new Set(d.map(x=>x.event_name))].sort().map(x=>({name:x})),'name',x=>x.name,'<option value="">全部</option>');
 const query=new URLSearchParams({limit:'51',offset:String(state.runOffset)});
 if($('filter-event').value)query.set('event',$('filter-event').value);if($('filter-status').value)query.set('status',$('filter-status').value);
 const matches=await request('/api/forecasts?'+query.toString());const filtered=matches.slice(0,50);
 $('runs-prev').disabled=state.runOffset===0;$('runs-next').disabled=matches.length<=50;$('runs-page').textContent='第 '+(Math.floor(state.runOffset/50)+1)+' 页';
 $('runs-table').innerHTML=table(['编号','数据版本','参数方案','起报时间','DC','状态','详情'],filtered.map(x=>`<tr><td>#${x.id}</td><td>${escapeHtml(x.event_name)} v${x.data_version}</td><td>${escapeHtml(x.scenario)} v${x.parameter_version}</td><td>${dt(x.created_at)}</td><td>${fnum(x.metrics.DC,6)}</td><td>${tag(statusName(x.status),x.status==='rejected')}</td><td><button data-run="${x.id}">过程线</button></td></tr>`));
 $('datasets-table').innerHTML=table(['编号','事件','版本','来源','SHA-256','操作'],d.map(x=>`<tr><td>#${x.id}</td><td>${escapeHtml(x.event_name)}</td><td>v${x.version}</td><td>${x.source==='demo'?'内置示例':'手动导入'}</td><td title="${x.sha256}">${x.sha256.slice(0,12)}…</td><td><button data-preview="${x.id}">查看数据</button> <button data-choose-data="${x.id}" ${canWrite()?'':'disabled'}>用于预报</button></td></tr>`));
 $('ingestions-table').innerHTML=table(['导入编号','事件','文件名','质控','问题数','明细'],ing.map(x=>`<tr><td>#${x.id}</td><td>${escapeHtml(x.event_name)}</td><td>${escapeHtml(x.file_name)}</td><td>${tag(x.status==='accepted'?'通过':'拒绝',x.status!=='accepted')}</td><td>${x.issue_count}</td><td><button data-ingestion="${x.id}">查看</button> ${x.has_raw?`<button data-raw="${x.id}">原文件</button>`:''}</td></tr>`));
 document.querySelectorAll('[data-raw]').forEach(b=>b.onclick=()=>download(`/api/ingestions/${b.dataset.raw}/raw`,`ingestion-${b.dataset.raw}.csv`));
 document.querySelectorAll('[data-ingestion]').forEach(b=>b.onclick=()=>{const item=ing.find(x=>x.id===+b.dataset.ingestion);$('issues-detail').hidden=false;$('issues-detail').innerHTML=item.issues.length?`<b>导入 #${item.id}：${item.issue_count} 项问题（最多展示前 20 项）</b><ul>${item.issues.map(v=>`<li>第 ${v.row_no??'-'} 行 · ${escapeHtml(v.message)}</li>`).join('')}</ul>`:'质量检查通过，没有异常。'});
 selectOptions($('forecast-dataset'),d,'id',dataLabel);selectOptions($('forecast-parameter'),p.filter(x=>!x.archived_at),'id',parameterLabel,'<option value="">按模型发布配置（或生效参数）</option>');
 selectOptions($('base-param'),p.filter(x=>!x.archived_at),'id',parameterLabel);selectOptions($('param-left'),p,'id',parameterLabel);selectOptions($('param-right'),p,'id',parameterLabel);
 if(p.length>=2&&$('param-left').value===$('param-right').value)$('param-right').value=String(p[p.length-1].id);
 $('parameters-table').innerHTML=table(['编号','名称','版本','状态','创建时间','操作'],p.map(x=>`<tr><td>#${x.id}</td><td>${escapeHtml(x.scenario)}</td><td>v${x.version}</td><td>${x.archived_at?tag('已归档'):x.is_active?tag('当前'):tag('可用')}</td><td>${dt(x.created_at)}</td><td>${x.is_active||x.archived_at||!canManage()?'—':`<button data-activate="${x.id}">设为当前</button> <button data-archive="${x.id}">归档删除</button>`}</td></tr>`));
 $('audit-table').innerHTML=table(['时间(UTC)','操作者','动作','对象','详情'],a.map(x=>`<tr><td>${dt(x.timestamp)}</td><td>${escapeHtml(x.operator)}</td><td>${escapeHtml(x.action)}</td><td>${escapeHtml(x.target_type)} #${x.target_id??'-'}</td><td title="${escapeHtml(JSON.stringify(x.detail))}">${escapeHtml(JSON.stringify(x.detail)).slice(0,65)}</td></tr>`));
 $('schedules-table').innerHTML=table(['编号','数据/参数版本 ID','间隔','下次运行(UTC)','开关'],s.map(x=>`<tr><td>#${x.id}</td><td>#${x.dataset_id} / #${x.parameter_version_id??"当前"}</td><td>${x.interval_minutes} 分钟</td><td>${dt(x.next_run_utc)}</td><td><button data-schedule="${x.id}" data-enabled="${x.enabled}" ${canWrite()?"":"disabled"}>${x.enabled?'停用':'启用'}</button></td></tr>`));
 document.querySelectorAll('[data-run]').forEach(b=>b.onclick=()=>openRun(+b.dataset.run));
 document.querySelectorAll('[data-choose-data]').forEach(b=>b.onclick=()=>{$('forecast-dataset').value=b.dataset.chooseData;navigate('forecast');notify('已选择数据版本，可以运行预报')});
 document.querySelectorAll('[data-preview]').forEach(b=>b.onclick=async()=>{try{const result=await request(`/api/datasets/${b.dataset.preview}/rows?limit=40`);$('data-preview').innerHTML='<p class="hint">数据预览：共 '+result.count+' 个时段，显示前 40 行</p>'+table(result.columns,result.rows.map(row=>'<tr>'+result.columns.map(k=>'<td>'+escapeHtml(row[k])+'</td>').join('')+'</tr>'))}catch(e){notify(e.message,true)}});
 document.querySelectorAll('[data-archive]').forEach(b=>b.onclick=async()=>{if(!confirm('归档后不能用于新预报，旧记录仍保留。确认归档？'))return;try{await request(`/api/parameters/${b.dataset.archive}`,{method:'DELETE'});await refresh();notify('方案已归档')}catch(e){notify(e.message,true)}});
 document.querySelectorAll('[data-activate]').forEach(b=>b.onclick=async()=>{try{await post(`/api/parameters/${b.dataset.activate}/activate`,{});await refresh();notify('参数方案已切换')}catch(e){notify(e.message,true)}});
 document.querySelectorAll('[data-schedule]').forEach(b=>b.onclick=async()=>{try{await post(`/api/schedules/${b.dataset.schedule}/enabled`,{enabled:!Number(b.dataset.enabled)});await refresh()}catch(e){notify(e.message,true)}});
 if(state.selectedRun){let previous=state.selectedRun.id;const match=r.find(x=>x.id===previous);if(match&&match.status!==state.selectedRun.status)await openRun(previous,false)}
}
function metricBox(title,value){return `<div class="metric-cell"><label>${escapeHtml(title)}</label><b>${escapeHtml(value)}</b></div>`}
async function openRun(id,nav=true){
 try{
  const [item,warning]=await Promise.all([request(`/api/forecasts/${id}`),request(`/api/forecasts/${id}/warning`)]);state.selectedRun=item;
  const ev=warning.evaluation; $('run-warning').textContent=ev?`教学阈值判定：${({none:'未超阈',watch:'关注',severe:'高流量'})[ev.level]} · 规则 v${ev.rule_id} · 洪峰 ${fnum(ev.peak)} m³/s · 阈值 ${ev.watch}/${ev.severe} m³/s`:'旧记录未保存阈值判定；可新起报进行评估。';
  $('current-run-caption').textContent=`#${item.id} / ${item.event_name} / ${item.scenario} v${item.parameter_version} / ${statusName(item.status)}`;
  $('metrics').innerHTML=[metricBox('DC',fnum(item.metrics.DC,6)),metricBox('RMSE',fnum(item.metrics['RMSE(m³/s)'])+' m³/s'),metricBox('洪峰相对误差',fnum(item.metrics['洪峰相对误差(%)'])+'%'),metricBox('峰时差',fnum(item.metrics['洪峰时间偏差(h)'],0)+' h'),metricBox('水量平衡',item.balance['水量检验'].startsWith('通过')?'通过':'不通过'),metricBox('最大闭合残差',item.balance['全链路最大时段残差(mm)'].toExponential(2)+' mm')].join('');
  const allowedReview=canReview()&&item.status==='pending'&&![item.operator,item.submitted_by].includes(state.user?.username);
  $('submit-run').disabled=!canWrite()||!['completed','rejected'].includes(item.status);$('sign-run').disabled=!allowedReview;$('reject-run').disabled=!allowedReview;
  $('replay-run').disabled=false;$('snapshot-run').disabled=false;$('export-errors').disabled=false;$('export-run').disabled=$('export-json').disabled=item.status!=='issued';
  $('run-feedback').textContent=`计算人：${item.operator} · 计算时间：${dt(item.created_at)} · ${item.points.length} 时段`;
  $('review-history').innerHTML=table(['审核时间(UTC)','操作人','操作','说明'],(item.reviews||[]).map(x=>`<tr><td>${dt(x.created_at)}</td><td>${escapeHtml(x.operator)}</td><td>${escapeHtml(({forecast_submit:'提交审核',forecast_issue:'签发',forecast_reject:'退回'})[x.action]||x.action)}</td><td>${escapeHtml(x.note)}</td></tr>`));
  if(nav)navigate('forecast');drawChart(item.points);
 }catch(e){notify(e.message,true)}
}
function drawChart(points){
 const canvas=$('hydrograph');const bounds=canvas.getBoundingClientRect();const w=Math.max(480,Math.floor(bounds.width)),h=350;
 const ratio=Math.min(2,window.devicePixelRatio||1);canvas.width=w*ratio;canvas.height=h*ratio;
 const ctx=canvas.getContext('2d');ctx.scale(ratio,ratio);ctx.clearRect(0,0,w,h);ctx.fillStyle='#fff';ctx.fillRect(0,0,w,h);
 if(!points?.length){ctx.fillStyle='#98a4aa';ctx.font='14px sans-serif';ctx.textAlign='center';ctx.fillText('选择一条预报记录以查看流量过程线',w/2,h/2);return}
 const l=60,r=w-25,top=45,bottom=h-44;const upper=78;const maxQ=Math.max(10,...points.map(x=>Math.max(x.observed,x.simulated)))*1.13;const maxP=Math.max(1,...points.map(x=>x.rainfall))*1.15;
 const X=i=>l+(r-l)*(i/(points.length-1||1));const Y=q=>bottom-(bottom-upper)*q/maxQ;const Yp=p=>top+27*p/maxP;
 ctx.font='11px sans-serif';ctx.strokeStyle='#edf1f2';ctx.lineWidth=1;ctx.textAlign='right';ctx.fillStyle='#7c8991';
 for(let i=0;i<=4;i++){const v=maxQ*i/4;const y=Y(v);ctx.beginPath();ctx.moveTo(l,y);ctx.lineTo(r,y);ctx.stroke();ctx.fillText(fnum(v,0),l-10,y+4)}
 ctx.fillStyle='#c4d8e3';const barW=Math.max(3,(r-l)/points.length*.56);points.forEach((x,i)=>ctx.fillRect(X(i)-barW/2,top,barW,Yp(x.rainfall)-top));
 function line(key,color){ctx.beginPath();ctx.strokeStyle=color;ctx.lineWidth=2;points.forEach((v,i)=>i?ctx.lineTo(X(i),Y(v[key])):ctx.moveTo(X(i),Y(v[key])));ctx.stroke()}
 if($('show-observed').checked)line('observed','#244e64');line('simulated','#d38745');
 ctx.fillStyle='#6d7b84';ctx.textAlign='left';ctx.fillText('降雨 / mm',l,top-12);ctx.fillText('流量 / m³/s',l,upper-8);ctx.textAlign='center';
 const ticks=[0,Math.round((points.length-1)/4),Math.round((points.length-1)/2),Math.round((points.length-1)*.75),points.length-1];
 ticks.forEach(i=>{const label=points[i].time_label.slice(5,16);ctx.fillText(label,X(i),bottom+24)});
}
function init(){
 document.querySelectorAll('.nav-button').forEach(b=>b.addEventListener('click',()=>navigate(b.dataset.target)));
 document.querySelectorAll('[data-go]').forEach(b=>b.addEventListener('click',()=>navigate(b.dataset.go)));
 $('refresh').onclick=()=>refresh().then(()=>notify('已刷新')).catch(e=>notify(e.message,true));
 $('upload-form').onsubmit=async e=>{e.preventDefault();const file=$('file-input').files[0];if(!file)return;const form=new FormData();form.append('file',file);form.append('event_name',$('event-name').value.trim());if($('state-json').value.trim())form.append('initial_state_json',$('state-json').value.trim());try{const res=await request('/api/datasets/import',{method:'POST',body:form});await refresh();notify(res.status==='accepted'?`${res.event_name} v${res.version} 入库成功`:`质控发现 ${res.issue_count} 项异常，已拒绝入库`,res.status!=='accepted')}catch(err){notify(err.message,true)}};
 $('forecast-form').onsubmit=async e=>{e.preventDefault();try{let item=await post('/api/forecasts',{dataset_id:Number($('forecast-dataset').value),parameter_version_id:Number($('forecast-parameter').value)||null});await refresh();await openRun(item.id);notify(`预报 #${item.id} 已完成`)}catch(err){notify(err.message,true)}};
 $('schedule-form').onsubmit=async e=>{e.preventDefault();try{await post('/api/schedules',{dataset_id:Number($('forecast-dataset').value),parameter_version_id:Number($('forecast-parameter').value)||null,interval_minutes:Number($('schedule-minutes').value)});await refresh();notify('定时任务已保存')}catch(err){notify(err.message,true)}};
 for(const [id,action,msg] of [['submit-run','submit','已提交审核，请切换到审核员账号'],['sign-run','sign','产品已签发，可以导出'],['reject-run','reject','预报已退回']]){
  $(id).onclick=async()=>{if(!state.selectedRun)return;try{const note=$('review-note').value.trim();if(action==='reject'&&!note)throw Error('请填写退回原因');const ans=await post(`/api/forecasts/${state.selectedRun.id}/${action}`,{note});$('review-note').value='';await refresh();await openRun(ans.id,false);notify(msg)}catch(err){notify(err.message,true)}};
 }
 $('snapshot-run').onclick=()=>download(`/api/forecasts/${state.selectedRun.id}/snapshot`,`snapshot-${state.selectedRun.id}.json`);
 $('export-run').onclick=()=>download(`/api/forecasts/${state.selectedRun.id}/product?format=csv`,`forecast-${state.selectedRun.id}.csv`);
 $('export-errors').onclick=()=>download(`/api/forecasts/${state.selectedRun.id}/errors`,`forecast-${state.selectedRun.id}-errors.csv`);
 $('export-json').onclick=()=>download(`/api/forecasts/${state.selectedRun.id}/product?format=json`,`forecast-${state.selectedRun.id}.json`);
 $('replay-run').onclick=async()=>{if(!state.selectedRun)return;try{const ans=await post(`/api/forecasts/${state.selectedRun.id}/replay`,{});$('run-feedback').textContent=ans.passed?'快照复算一致，最大差值 '+fnum(ans.max_abs_error_m3s,9)+' m³/s':'复算结果存在差异';notify(ans.passed?'快照复算通过':'快照复算不一致',!ans.passed);await refresh()}catch(err){notify(err.message,true)}};
 $('param-form').onsubmit=async e=>{e.preventDefault();try{let params=state.params.find(x=>x.id===Number($('base-param').value));const key=$('change-param').value;const value=Number($('change-value').value);if(!key||!Number.isFinite(value))throw Error('请输入合法参数值');await post('/api/parameters',{scenario:$('scenario-name').value.trim(),base_id:params.id,changes:{[key]:value},activate:$('activate-created').checked});await refresh();notify('参数方案已保存为新版本')}catch(err){notify(err.message,true)}};
 $('compare-form').onsubmit=async e=>{e.preventDefault();try{const a=Number($('param-left').value),b=Number($('param-right').value);const res=await request(`/api/parameters/compare/${a}/${b}`);$('diff-table').innerHTML=table(['参数','左版本','右版本','变化值'],res.differences.map(x=>`<tr><td>${x.parameter}</td><td>${fnum(x.left,6)}</td><td>${fnum(x.right,6)}</td><td>${fnum(x.delta,6)}</td></tr>`));if(!res.differences.length)notify('两方案数值完全一致')}catch(err){notify(err.message,true)}};
 $('base-param').addEventListener('change',syncParamValue);$('change-param').addEventListener('change',syncParamValue);
 $('filter-event').onchange=$('filter-status').onchange=()=>{state.runOffset=0;refresh().catch(e=>notify(e.message,true))};
 $('runs-prev').onclick=()=>{state.runOffset=Math.max(0,state.runOffset-50);refresh().catch(e=>notify(e.message,true))};
 $('runs-next').onclick=()=>{state.runOffset+=50;refresh().catch(e=>notify(e.message,true))};
 $('show-observed').onchange=()=>drawChart(state.selectedRun?.points);
 $('login-form').onsubmit=async e=>{e.preventDefault();$('login-error').textContent='';try{const u=await post('/api/auth/login',{username:$('login-user').value,password:$('login-password').value});state.token=u.access_token;sessionStorage.setItem('qh-token',state.token);state.user=u;$('login-password').value='';await startSession()}catch(e){$('login-error').textContent=e.message}};
 $('logout').onclick=async()=>{try{await post('/api/auth/logout',{})}finally{showLogin()}};
 if(state.token)request('/api/auth/me').then(u=>{state.user=u;return startSession()}).catch(()=>showLogin());else showLogin();
 window.addEventListener('resize',()=>{if($('forecast').classList.contains('active'))drawChart(state.selectedRun?.points);if($('ensemble').classList.contains('active'))drawEnsemble(state.selectedEnsemble?.result);if($('correction').classList.contains('active'))drawCorrection(state.selectedCorrection?.result)});
 initExtensions();
 initCorrection();
}
async function download(url,name){try{const r=await fetch(url,{headers:{Authorization:'Bearer '+state.token}});if(r.status===401){showLogin();throw Error('请重新登录')}if(!r.ok){const e=await r.json();throw Error(e.detail||'导出失败')}const blob=await r.blob();const href=URL.createObjectURL(blob);const a=document.createElement('a');a.href=href;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(href),1000)}catch(e){notify(e.message,true)}}
async function startSession(){applyRole();resetCorrection();state.selectedEnsemble=null;state.lastWarningId=null;state.warningOffset=0;$('run-warning').textContent='';state.ensembleOffset=0;$('ensemble-caption').textContent='请选择一条集合记录';$('ensemble-metrics').innerHTML='';$('ensemble-feedback').textContent='';$('ensemble-replay').disabled=$('ensemble-download').disabled=true;state.selectedRun=null;state.runOffset=0;$('metrics').innerHTML='';$('review-history').innerHTML='';$('current-run-caption').textContent='请选择下方预报记录';$('run-feedback').textContent='';for(const id of ['submit-run','sign-run','reject-run','replay-run','snapshot-run','export-run','export-json','export-errors'])$(id).disabled=true;navigate('overview');await refresh();const current=state.params.find(p=>p.is_active);if(current)$('base-param').value=String(current.id);syncParamValue();drawChart()}
function syncParamValue(){const p=state.params.find(x=>x.id===Number($('base-param').value));if(p&&$('change-param').value)$('change-value').value=p.params[$('change-param').value]}
document.addEventListener('DOMContentLoaded',()=>{$('change-param').innerHTML=['K','WUM','WLM','WDM','C','B','IM','SM','EX','KI','KG','CS','CI','CG','KE','X'].map(k=>`<option value="${k}">${k}</option>`).join('');init()});

// O2: account-specific message inbox and versioned thresholds.
async function refreshWarnings(loadRule=false){
 if(!state.user)return;
 const params=new URLSearchParams({unread_only:String($('unread-only').checked),limit:'51',offset:String(state.warningOffset||0)});
 const data=await request('/api/warnings?'+params);
 if(!state.warningOffset&&!$('unread-only').checked){const newest=data.items[0]?.run_id||0;if(state.lastWarningId!==null&&state.lastWarningId!==undefined&&newest>state.lastWarningId&&data.items[0]&&!data.items[0].read_at)notify(`新教学预警：${data.items[0].event_name} · ${data.items[0].level==='severe'?'高流量':'关注'}`);state.lastWarningId=Math.max(newest,state.lastWarningId||0)}
 $('warning-count').textContent=data.unread_count?'未读 '+data.unread_count:'O2';
 $('warnings-table').innerHTML=table(['预报编号','事件','级别','模拟洪峰 (m³/s)','首次超阈','阈值版本','状态','操作'],data.items.slice(0,50).map(x=>`<tr><td>#${x.run_id}</td><td>${escapeHtml(x.event_name)} v${x.data_version}</td><td>${tag(x.level==='severe'?'高流量':'关注',x.level==='severe')}</td><td>${fnum(x.peak)}</td><td>${escapeHtml(x.first_exceedance)}</td><td>v${x.rule_id} (${fnum(x.watch,1)}/${fnum(x.severe,1)})</td><td>${x.read_at?'已读':'未读'}</td><td><button data-warning-run="${x.run_id}">查看预报</button> <button data-read-warning="${x.run_id}" ${x.read_at?'disabled':''}>标记已读</button></td></tr>`));
 $('warnings-prev').disabled=!state.warningOffset;$('warnings-next').disabled=data.items.length<=50;$('warnings-page').textContent='第 '+(Math.floor((state.warningOffset||0)/50)+1)+' 页';
 document.querySelectorAll('[data-warning-run]').forEach(b=>b.onclick=()=>openRun(+b.dataset.warningRun));
 document.querySelectorAll('[data-read-warning]').forEach(b=>b.onclick=async()=>{try{await post('/api/warnings/'+b.dataset.readWarning+'/read',{});await refreshWarnings()}catch(e){notify(e.message,true)}});
 if(loadRule){const rule=await request('/api/warning-rules');$('warning-rule-caption').textContent=`当前 v${rule.id} · 关注 ${rule.watch} / 高流量 ${rule.severe} m³/s`;$('watch-threshold').value=rule.watch;$('severe-threshold').value=rule.severe}
}

async function refreshEnsembles(){
 if(!state.user)return;
 const data=await request('/api/ensembles?limit=51&offset='+(state.ensembleOffset||0));
 $('ensembles-table').innerHTML=table(['编号','基础预报','事件','成员数','扰动范围','种子','操作'],data.slice(0,50).map(x=>`<tr><td>#${x.id}</td><td>#${x.run_id}</td><td>${escapeHtml(x.event_name)}</td><td>${x.spec.members}</td><td>±${fnum(x.spec.spread*100,1)}%</td><td>${x.spec.seed}</td><td><button data-ensemble="${x.id}">查看区间</button></td></tr>`));
 $('ensembles-prev').disabled=!state.ensembleOffset;$('ensembles-next').disabled=data.length<=50;$('ensembles-page').textContent='第 '+(Math.floor((state.ensembleOffset||0)/50)+1)+' 页';
 document.querySelectorAll('[data-ensemble]').forEach(b=>b.onclick=async()=>{try{showEnsemble(await request('/api/ensembles/'+b.dataset.ensemble))}catch(e){notify(e.message,true)}});
}
function showEnsemble(record){
 state.selectedEnsemble=record;const r=record.result;
 $('ensemble-caption').textContent=`集合 #${record.id} / 基础预报 #${record.run_id} / ${r.members} 个成员 / seed ${r.seed}`;
 $('ensemble-metrics').innerHTML=[metricBox('基础洪峰',fnum(Math.max(...r.baseline))+' m³/s'),metricBox('成员最小洪峰',fnum(Math.min(...r.member_peaks))+' m³/s'),metricBox('成员最大洪峰',fnum(Math.max(...r.member_peaks))+' m³/s'),metricBox('最大守恒残差',r.max_balance_residual_mm.toExponential(2)+' mm')].join('');
 $('ensemble-replay').disabled=$('ensemble-download').disabled=false;$('ensemble-feedback').textContent='';drawEnsemble(r);
}
function drawEnsemble(r){
 const c=$('ensemble-chart');const w=Math.max(300,Math.floor(c.getBoundingClientRect().width)),h=350,d=Math.min(2,devicePixelRatio||1);c.width=w*d;c.height=h*d;
 const ctx=c.getContext('2d');ctx.scale(d,d);ctx.fillStyle='#fff';ctx.fillRect(0,0,w,h);ctx.font='12px sans-serif';
 if(!r){ctx.fillStyle='#98a4aa';ctx.textAlign='center';ctx.fillText('选择一条集合预报记录',w/2,h/2);return}
 const l=62,right=w-24,top=34,bottom=h-46,n=r.time.length,maxQ=Math.max(10,...r.p95,...r.baseline)*1.12;
 const X=i=>l+(right-l)*i/(n-1||1),Y=q=>bottom-(bottom-top)*q/maxQ;
 ctx.strokeStyle='#e3e9ec';ctx.fillStyle='#60707a';ctx.textAlign='right';for(let i=0;i<=4;i++){const q=i*maxQ/4,y=Y(q);ctx.beginPath();ctx.moveTo(l,y);ctx.lineTo(right,y);ctx.stroke();ctx.fillText(fnum(q,0),l-9,y+4)}
 ctx.beginPath();r.p95.forEach((q,i)=>i?ctx.lineTo(X(i),Y(q)):ctx.moveTo(X(i),Y(q)));for(let i=n-1;i>=0;i--)ctx.lineTo(X(i),Y(r.p05[i]));ctx.closePath();ctx.fillStyle='#bcd6de';ctx.fill();
 const line=(values,color,dash=[])=>{ctx.strokeStyle=color;ctx.lineWidth=2;ctx.setLineDash(dash);ctx.beginPath();values.forEach((q,i)=>i?ctx.lineTo(X(i),Y(q)):ctx.moveTo(X(i),Y(q)));ctx.stroke();ctx.setLineDash([])};
 line(r.p50,'#245a70');line(r.baseline,'#d38745',[6,4]);ctx.fillStyle='#60707a';ctx.textAlign='left';ctx.fillText('流量 / m³/s',l,17);ctx.textAlign='center';[0,.25,.5,.75,1].forEach(frac=>{const i=Math.round((n-1)*frac);ctx.fillText(r.time[i].slice(5,16),X(i),bottom+22)});
}
function initExtensions(){
 $('refresh-warnings').onclick=()=>refreshWarnings(true).catch(e=>notify(e.message,true));
 $('unread-only').onchange=()=>{state.warningOffset=0;refreshWarnings().catch(e=>notify(e.message,true))};
 for(const [id,step] of [['warnings-prev',-50],['warnings-next',50]])$(id).onclick=()=>{state.warningOffset=Math.max(0,(state.warningOffset||0)+step);refreshWarnings().catch(e=>notify(e.message,true))};
 $('warning-rule-form').onsubmit=async e=>{e.preventDefault();try{await post('/api/warning-rules',{watch:+$('watch-threshold').value,severe:+$('severe-threshold').value});await refreshWarnings(true);notify('预警阈值新版本已保存')}catch(e){notify(e.message,true)}};
 $('refresh-ensembles').onclick=()=>refreshEnsembles().catch(e=>notify(e.message,true));
 for(const [id,step] of [['ensembles-prev',-50],['ensembles-next',50]])$(id).onclick=()=>{state.ensembleOffset=Math.max(0,(state.ensembleOffset||0)+step);refreshEnsembles().catch(e=>notify(e.message,true))};
 $('ensemble-form').onsubmit=async e=>{e.preventDefault();const btn=e.submitter;btn.disabled=true;try{if(!$('ensemble-run').value)throw Error('请先完成一场基础预报');const result=await post('/api/forecasts/'+$('ensemble-run').value+'/ensembles',{members:+$('ensemble-members').value,spread:+$('ensemble-spread').value/100,seed:+$('ensemble-seed').value});showEnsemble(result);state.ensembleOffset=0;await refreshEnsembles();notify('集合预报已完成')}catch(e){notify(e.message,true)}finally{btn.disabled=!canWrite()}};
 $('ensemble-replay').onclick=async()=>{try{const r=await post('/api/ensembles/'+state.selectedEnsemble.id+'/replay',{});$('ensemble-feedback').textContent=r.passed?'集合复算一致':'集合复算不一致';notify($('ensemble-feedback').textContent,!r.passed)}catch(e){notify(e.message,true)}};
 $('ensemble-download').onclick=()=>download('/api/ensembles/'+state.selectedEnsemble.id,'ensemble-'+state.selectedEnsemble.id+'.json');
 setInterval(async()=>{if(!state.user||document.hidden)return;try{if(state.warningOffset||$('unread-only').checked){const data=await request('/api/warnings?limit=1');const item=data.items[0];const newest=item?.run_id||0;if(state.lastWarningId!=null&&newest>state.lastWarningId&&item&&!item.read_at)notify(`新教学预警：${item.event_name} · ${item.level==='severe'?'高流量':'关注'}`);state.lastWarningId=Math.max(newest,state.lastWarningId||0)}await refreshWarnings()}catch{}},10000);
}

// O1: observation arrivals create immutable correction revisions.
function resetCorrection(){
 state.selectedCorrection=null;state.correctionOffset=0;$('correction-caption').textContent='请选择一条校正记录';$('correction-metrics').innerHTML='';$('correction-cutoff').textContent='';$('correction-feedback').textContent='';$('advance-observed').value='';
 $('advance-form').querySelectorAll('input,button').forEach(x=>x.disabled=true);
 $('correction-replay').disabled=$('correction-download').disabled=true;
}
async function refreshCorrections(){
 if(!state.user)return;
 const rows=await request('/api/corrections?limit=51&offset='+(state.correctionOffset||0));
 $('corrections-table').innerHTML=table(['编号','基础预报','事件','观测时段数','增益','父记录','操作'],rows.slice(0,50).map(x=>`<tr><td>#${x.id}</td><td>#${x.run_id}</td><td>${escapeHtml(x.event_name)}</td><td>${x.observed_steps}</td><td>${fnum(x.gain,2)}</td><td>${x.parent_id?'#'+x.parent_id:'—'}</td><td><button data-correction="${x.id}">查看</button></td></tr>`));
 $('corrections-prev').disabled=!state.correctionOffset;$('corrections-next').disabled=rows.length<=50;$('corrections-page').textContent='第 '+(Math.floor((state.correctionOffset||0)/50)+1)+' 页';
 document.querySelectorAll('[data-correction]').forEach(b=>b.onclick=async()=>{try{showCorrection(await request('/api/corrections/'+b.dataset.correction))}catch(e){notify(e.message,true)}});
}
function showCorrection(record){
 state.selectedCorrection=record;const r=record.result;
 $('correction-caption').textContent=`校正 #${record.id} / 基础预报 #${record.run_id} / 已到达 ${r.observed_steps} / ${r.total_steps} 时段`;
 $('correction-metrics').innerHTML=[metricBox('基础 RMSE（已到达）',fnum(r.baseline_prefix_rmse)+' m³/s'),metricBox('一步预测 RMSE（校正前）',fnum(r.one_step_prefix_rmse)+' m³/s'),metricBox('下一时段预测',fnum(r.next_forecast)+' m³/s'),metricBox('河道蓄量净校正',fnum(r.net_storage_increment_m3,1)+' m³')].join('');
 $('correction-cutoff').textContent=r.observed_steps<r.total_steps?`截止：${r.cutoff_time||'尚无观测'}；下一时段：${r.time[r.observed_steps]}`:'全部观测已到达，无剩余预报时段。';
 $('advance-observed').value='';$('advance-form').querySelectorAll('input,button').forEach(x=>x.disabled=!canWrite()||r.observed_steps===r.total_steps);
 $('correction-replay').disabled=$('correction-download').disabled=false;$('correction-feedback').textContent='';drawCorrection(r);
}
function drawCorrection(r){
 const c=$('correction-chart'),w=Math.max(300,Math.floor(c.getBoundingClientRect().width)),h=350,d=Math.min(2,devicePixelRatio||1);c.width=w*d;c.height=h*d;const ctx=c.getContext('2d');ctx.scale(d,d);ctx.fillStyle='#fff';ctx.fillRect(0,0,w,h);ctx.font='12px sans-serif';
 if(!r){ctx.fillStyle='#98a4aa';ctx.textAlign='center';ctx.fillText('选择一条校正记录',w/2,h/2);return}
 const l=62,right=w-24,top=35,bottom=h-46,n=r.time.length,maxQ=Math.max(10,...r.baseline,...r.observed.filter(v=>v!==null),...r.analysis.filter(v=>v!==null),...r.forecast.filter(v=>v!==null))*1.12;
 const X=i=>l+(right-l)*i/(n-1||1),Y=q=>bottom-(bottom-top)*q/maxQ;
 if(r.observed_steps<n){ctx.fillStyle='#edf5f8';const start=X(Math.max(0,r.observed_steps-.5));ctx.fillRect(start,top,right-start,bottom-top)}
 ctx.strokeStyle='#e3e9ec';ctx.fillStyle='#60707a';ctx.textAlign='right';for(let i=0;i<=4;i++){const q=i*maxQ/4,y=Y(q);ctx.beginPath();ctx.moveTo(l,y);ctx.lineTo(right,y);ctx.stroke();ctx.fillText(fnum(q,0),l-9,y+4)}
 const line=(values,color,dash=[],points=false)=>{ctx.strokeStyle=color;ctx.fillStyle=color;ctx.lineWidth=2;ctx.setLineDash(dash);ctx.beginPath();let started=false;values.forEach((q,i)=>{if(q===null){started=false;return}if(started)ctx.lineTo(X(i),Y(q));else ctx.moveTo(X(i),Y(q));started=true});ctx.stroke();ctx.setLineDash([]);if(points)values.forEach((q,i)=>{if(q!==null){ctx.beginPath();ctx.arc(X(i),Y(q),2.4,0,Math.PI*2);ctx.fill()}})};
 line(r.baseline,'#7f8b91',[5,4]);line(r.observed,'#202a30',[],true);line(r.analysis,'#bb793c',[],true);const future=r.forecast.slice();if(r.observed_steps>0&&r.observed_steps<n)future[r.observed_steps-1]=r.analysis[r.observed_steps-1];line(future,'#286d89',[],true);
 if(r.observed_steps>0&&r.observed_steps<n){const x=X(r.observed_steps-.5);ctx.strokeStyle='#9ca9b0';ctx.setLineDash([4,4]);ctx.beginPath();ctx.moveTo(x,top);ctx.lineTo(x,bottom);ctx.stroke();ctx.setLineDash([])}
 ctx.fillStyle='#60707a';ctx.textAlign='left';ctx.fillText('流量 / m³/s',l,17);ctx.textAlign='center';[0,.25,.5,.75,1].forEach(frac=>{const i=Math.round((n-1)*frac);ctx.fillText(r.time[i].slice(5,16),X(i),bottom+22)});
}
function initCorrection(){
 $('refresh-corrections').onclick=()=>refreshCorrections().catch(e=>notify(e.message,true));
 for(const [id,step] of [['corrections-prev',-50],['corrections-next',50]])$(id).onclick=()=>{state.correctionOffset=Math.max(0,(state.correctionOffset||0)+step);refreshCorrections().catch(e=>notify(e.message,true))};
 $('correction-form').onsubmit=async e=>{e.preventDefault();const btn=e.submitter;btn.disabled=true;try{if(!$('correction-run').value)throw Error('请先完成一场基础预报');showCorrection(await post('/api/forecasts/'+$('correction-run').value+'/corrections',{observed_steps:+$('correction-steps').value,gain:+$('correction-gain').value}));state.correctionOffset=0;await refreshCorrections();notify('校正记录已建立')}catch(err){notify(err.message,true)}finally{btn.disabled=!canWrite()}};
 $('advance-form').onsubmit=async e=>{e.preventDefault();const record=state.selectedCorrection;if(!record)return;e.submitter.disabled=true;try{const value=$('advance-observed').value.trim();showCorrection(await post('/api/corrections/'+record.id+'/advance',{seq:record.result.observed_steps,observed:value===''?null:Number(value)}));state.correctionOffset=0;await refreshCorrections();notify('下一时段观测已接收')}catch(err){notify(err.message,true)}finally{e.submitter.disabled=!canWrite()||state.selectedCorrection?.result.observed_steps===state.selectedCorrection?.result.total_steps}};
 $('correction-replay').onclick=async()=>{try{const r=await post('/api/corrections/'+state.selectedCorrection.id+'/replay',{});$('correction-feedback').textContent=r.passed?'校正复算一致':'校正复算不一致';notify($('correction-feedback').textContent,!r.passed)}catch(err){notify(err.message,true)}};
 $('correction-download').onclick=()=>download('/api/corrections/'+state.selectedCorrection.id,'correction-'+state.selectedCorrection.id+'.json');
}

async function refreshModels(){
 const [models,cfg,params]=await Promise.all(['/api/model-versions','/api/model-rollout','/api/parameters'].map(u=>request(u)));
 $('model-list').innerHTML=table(['编号','版本','参数绑定','实现摘要'],models.map(m=>`<tr><td>${m.id}</td><td>${escapeHtml(m.name)}</td><td>${m.parameter_version_id??'显式/当前参数'}</td><td>${escapeHtml(m.engine_sha256.slice(0,16))}</td></tr>`));
 selectOptions($('model-param'),params.filter(x=>!x.archived_at),'id',parameterLabel);
 selectOptions($('model-stable'),models,'id',m=>m.name);
 selectOptions($('model-candidate'),models,'id',m=>m.name,'<option value="">无候选（回滚）</option>');
 $('model-stable').value=String(cfg.stable_id);$('model-candidate').value=cfg.candidate_id??'';$('model-percent').value=cfg.percent;
}
async function refreshQuality(){
 const [scans,alerts,report,deliveries]=await Promise.all(['/api/quality/inspections','/api/quality/alerts','/api/quality/report?date='+new Date().toISOString().slice(0,10),'/api/notifications'].map(u=>request(u)));
 $('quality-scans').innerHTML=table(['执行时间','状态','扫描对象','新告警','耗时(ms)'],scans.map(x=>`<tr><td>${dt(x.started_at)}</td><td>${escapeHtml(x.status)}</td><td>${x.scanned}</td><td>${x.alerts}</td><td>${x.duration_ms}</td></tr>`));
 $('quality-alerts').innerHTML=table(['时间','对象','问题','值班确认'],alerts.map(x=>`<tr><td>${dt(x.created_at)}</td><td>${escapeHtml(x.target)}</td><td>${escapeHtml(x.message)}</td><td>${x.acknowledged_at?escapeHtml(x.acknowledged_by):'<button class="outline quality-ack" data-id="'+x.id+'">确认</button>'}</td></tr>`));
 document.querySelectorAll('.quality-ack').forEach(b=>b.onclick=async()=>{try{await post('/api/quality/alerts/'+b.dataset.id+'/ack',{});await refreshQuality()}catch(e){notify(e.message,true)}});
 $('arrival-report').innerHTML=table(['雨量站','应报行','有效行','缺测/异常','有效率'],report.arrival.stations.map(x=>`<tr><td>${escapeHtml(x.station)}</td><td>${x.expected}</td><td>${x.valid}</td><td>${x.missing_or_invalid}</td><td>${x.arrival_rate===null?'无数据':(100*x.arrival_rate).toFixed(2)+'%'}</td></tr>`))+'<p>导入 '+report.arrival.import_attempts+' 次；拒绝 '+report.arrival.rejected_imports+' 次；无法解析 '+report.arrival.unparseable_files+' 份。非实时站网统计。</p>';
 $('delivery-status').innerHTML=table(['类别','事件','状态','尝试','投递时间'],deliveries.map(x=>`<tr><td>${escapeHtml(x.kind)}</td><td>${escapeHtml(x.event_key.slice(0,35))}</td><td>${x.status==='delivered'?'已投递':'待投递'}</td><td>${x.attempts}</td><td>${x.delivered_at?dt(x.delivered_at):'—'}</td></tr>`));
 $('quality-report').innerHTML=table(['巡检','扫描','告警','未确认','起报错误'],[`<tr><td>${report.inspections}</td><td>${report.scanned}</td><td>${report.alerts}</td><td>${report.unacknowledged}</td><td>${report.forecast_errors}</td></tr>`]);
}
document.addEventListener('DOMContentLoaded',()=>{
 $('model-register').onsubmit=async e=>{e.preventDefault();try{await post('/api/model-versions',{name:$('model-name').value,parameter_version_id:Number($('model-param').value)});await refreshModels();notify('模型版本已登记')}catch(err){notify(err.message,true)}};
 $('model-rollout-form').onsubmit=async e=>{e.preventDefault();try{await request('/api/model-rollout',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({stable_id:Number($('model-stable').value),candidate_id:$('model-candidate').value?Number($('model-candidate').value):null,percent:Number($('model-percent').value)})});await refreshModels();notify('发布配置已保存')}catch(err){notify(err.message,true)}};
 $('quality-refresh').onclick=()=>refreshQuality().catch(e=>notify(e.message,true));
 $('quality-run').onclick=async()=>{try{await post('/api/quality/inspect',{});await refreshQuality()}catch(e){notify(e.message,true)}};
});
