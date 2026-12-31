'use strict';
const $ = id => document.getElementById(id);
const stateNames = {
  running:"运行中",queued:"排队中",resuming:"继续中",cancelling:"取消中",
  waiting_for_dependencies:"等待依赖",waiting_for_handoff:"等待交接",waiting_for_parent:"等待 GPT",
  succeeded:"已完成",cancelled:"已取消",interrupted:"已中断",failed:"失败",skipped:"已跳过"
};
const events = {
  "regression rolled back":"新回归已撤回", "tool apply_patch":"已保存修改","tool read_file":"读取文件","tool search_code":"搜索代码",
  "tool list_files":"查看文件列表","tool run_tests":"执行测试","tool run_build":"执行编译",
  "tool report_progress":"更新进度","tool refused":"工具请求被拒绝",
  "waiting for parent":"向 GPT 提问","parent answered":"GPT 已答复","resumed":"继续执行",
  "recovery approved":"已接受恢复委派","interrupt requested":"已请求暂停","request started":"发起模型请求",
  "request completed":"收到模型回复","clean verification started":"开始全量干净验证",
  "clean verification failed":"全量干净验证失败","waiting for handoff":"等待 GPT 审查交接",
  "handoff approved":"已批准交接","dependencies satisfied":"依赖已就绪","reviewed files loaded":"已读取审核后的改动"
};
const filters = {all:"全部",active:"进行中",attention:"待处理",done:"已完成"};
const category = s => ["interrupted","failed","waiting_for_parent","waiting_for_handoff"].includes(s)
  ? "attention" : s==="succeeded" ? "done" : ["cancelled","skipped"].includes(s) ? "closed":"active";
const color = s => s==="failed"?"bad":({attention:"warn",active:"hot",done:"good"}[category(s)]||"");
// Heartbeats update execution clocks several times a second. Leave controls,
// focus and an open patch intact until visible evidence changes.
const evidence = r => JSON.stringify(r,(key,value)=>
  ["elapsed_seconds","remaining_seconds","updated_at"].includes(key)?undefined:value);
const role = r => ({coder:"编程",reviewer:"审查",tester:"测试",researcher:"调研"}[r.role]||r.role);
const model = r => r.model==="deepseek-flash"?"Flash":r.model==="deepseek-v4-pro"?"V4 Pro":r.model;
const fmt = t => new Date(t*1000).toLocaleTimeString("zh-CN",{hour12:false});
const number = n => n.toLocaleString("zh-CN");
function shortTime(t) {
  const dt=new Date(t*1000);
  return dt.toDateString()===new Date().toDateString()?fmt(t).slice(0,5):(dt.getMonth()+1)+"/"+dt.getDate();
}
const money = (n,places=4) => "¥"+(n>0&&n<10**(-places)?n.toFixed(9).replace(/0+$/,""):n.toFixed(places));
function el(name,cls="",...kids) {
  const node=document.createElement(name);
  if(cls) node.className=cls;
  node.append(...kids.filter(x=>x!==null&&x!==undefined));
  return node;
}
function icon(name) {
  const ns="http://www.w3.org/2000/svg", svg=document.createElementNS(ns,"svg"), use=document.createElementNS(ns,"use");
  use.setAttribute("href","#"+name);svg.append(use);svg.setAttribute("aria-hidden","true");return svg;
}
function btn(text,action,cls="",pic="") {
  const b=el("button",cls,pic?icon(pic):null,text);
  b.onclick=action;return b;
}
const pill = (s,title) => el("span","state "+color(s),title||stateNames[s]||s);
const row=(name,value)=>el("div","row",el("span","sub",name),el("div","value",value));
const head=(name,sub="")=>el("div","sectionhead",el("h3","",name),el("span","sub",sub));
const chips=values=>el("div","paths",...values.map(x=>el("code","",x)));
const empty=text=>el("div","empty",text);
let token="",selected="",detail=null,items=[],filter="all",tab="info",live=true,closing=false,loading=false;
let lastAction=Date.now(),toastTimer,shown="",pageVersion=0;
const pairing=location.search==="?pair";
const nonce=location.hash.slice(1);
history.replaceState(null,"",location.pathname);
for(const name of ["keydown","pointerdown","wheel","touchstart"]) {
  document.addEventListener(name,()=>lastAction=Date.now(),{passive:true});
}
function toast(text) {
  clearTimeout(toastTimer);$("toast").hidden=false;$("toast").textContent=text;
  toastTimer=setTimeout(()=>$("toast").hidden=true,3000);
}
async function api(path,data) {
  const headers={};
  if(token) headers.Authorization="Bearer "+token;
  if(data) headers["Content-Type"]="application/json";
  const res=await fetch(path,{method:data?"POST":"GET",headers,body:data?JSON.stringify(data):undefined,
    cache:"no-store",credentials:"omit",redirect:"error",signal:AbortSignal.timeout(10000)});
  if(!res.ok) throw new Error(res.status);
  return res.json();
}
function terminate(text) {
  closing=true;token="";sessionStorage.removeItem("ds");
  $("shell").replaceChildren(empty(text));document.title="DS 面板已关闭";
}
function updateConnection(err=false) {
  const c=$("connection");
  c.className=err?"error":live?"live":"";
  c.textContent=err?"连接中断":live?"实时更新":"刷新已暂停";
  $("auto").replaceChildren(icon(live?"pause":"play"));
  $("auto").title=live?"暂停自动刷新":"开启自动刷新";
  $("auto").setAttribute("aria-label",$("auto").title);
}
function stats({counts,total,daily:d}) {
  const count=cat=>Object.entries(counts).reduce((n,[s,v])=>n+(category(s)===cat?v:0),0);
  const metric=(label,n,tone)=>el("div","metric",el("span","metric-label",tone?el("i","dot "+tone):null,label),el("strong","",n));
  const meter=el("progress",d.remaining_cny<d.limit_cny*.2?"high":"");
  meter.max=d.limit_cny;meter.value=d.estimated_cny+d.reserved_cny;
  meter.setAttribute("aria-label","今日估算及预留费用");
  $("overview").replaceChildren(metric("总任务",total),metric("进行中",count("active"),"hot"),
    metric("待处理",count("attention"),"warn"),metric("已完成",count("done"),"good"),
    el("div","budget",el("div","bar","今日费用 · UTC",el("b","",money(d.estimated_cny))),meter,
      el("div","bar minor",el("span","",d.reserved_cny?"预留 "+money(d.reserved_cny):d.requests+" 次请求"),
        el("span","","上限 "+money(d.limit_cny,2)))));
}
function list() {
  const q=$("query").value.trim().toLowerCase(),project=$("project").value;
  const visible=items.filter(r=>(filter==="all"||category(r.status)===filter)&&(!project||r.project_id===project)&&
    [r.project_id,r.job_id,r.role,r.model,r.workflow_id,r.node_id,role(r),stateNames[r.status]].join(" ").toLowerCase().includes(q));
  const jobs=$("jobs");
  const rows=visible.map(r=>{
    const b=btn("",()=>choose(r.job_id,true),"job"+(r.job_id===selected?" selected":""));
    b.dataset.job=r.job_id;
    b.setAttribute("aria-current",String(r.job_id===selected));
    b.append(el("div","jobtop",el("b","",r.project_id),pill(r.status,r.interrupt_requested?"正在暂停":"")),
      el("div","jobsub",el("span","",model(r)+" · "+(r.node_id||role(r))),"·",el("code","",r.job_id.slice(0,7)),el("time","",shortTime(r.created_at))));
    return b;
  });
  const key=JSON.stringify([selected,visible.map(r=>[r.job_id,r.status,r.interrupt_requested])]);
  if(key!==shown) {
    const focus=document.activeElement?.dataset.job;
    jobs.replaceChildren(...(rows.length?rows:[empty(items.length?"没有匹配的任务":"暂无任务")]));
    if(focus)rows.find(b=>b.dataset.job===focus)?.focus({preventScroll:true});
    shown=key;
  }
  return visible;
}
function choose(id,focus=false) {
  if(focus) $("shell").classList.add("focused");
  if(id===selected&&detail) return;
  selected=id;detail=null;tab="info";list();
  document.querySelector("article").scrollTop=0;
  $("detail").replaceChildren(empty(id?"正在读取任务…":"请选择任务"));
  if(id) loadDetail(id);
  else $("shell").classList.remove("focused");
}
function filterChanged() {
  const rows=list();$("jobs").scrollTop=0;
  if(!rows.some(r=>r.job_id===selected)) choose(rows[0]?.job_id||"");
}
function overview(r) {
  const box=el("div"),u=r.usage;
  const num=(title,v)=>el("div","",el("span","sub",title),el("b","",v));
  box.append(el("div","numbers",num("预估费用",money(u.estimated_cny,5)),num("总 Token",number(u.input_tokens+u.output_tokens)),
    num("模型请求",u.requests+" 次"),num("恢复次数",(r.resume_count||0)+" 次")));
  const bill=r.billing;
  box.append(head("模型与计费",bill.verified?"响应已核对":u.reserved_cny?"待核账":"未核实"),
    row("请求模型",r.model+" · "+(bill.available===true?"派发时可用":bill.available===false?"不可用":"可用性未记录")),
    row("服务端返回",[...new Set(bill.receipts.map(x=>x.reported||"未记录"))].join(" / ")||"暂无请求"));
  if(bill.receipts.length){
    const more=el("details","",el("summary","sub","查看 "+bill.receipts.length+" 笔请求和费率日期"));
    bill.receipts.forEach(x=>more.append(row("#"+x.local_id,(x.reported||"未知")+" · "+(x.pricing_date||"历史记录")+" · "+(x.reserved_cny?"预留 "+money(x.reserved_cny,7):money(x.estimated_cny,7)))));
    box.append(more);
  }
  for(const entry of r.integrations){
    const label={passed:"通过",failed:"失败",verifying:"验证中",integrated:"待验",rolled_back:"已撤销",interrupted:"中断"};
    box.append(head("集成记录 · "+entry.id.slice(0,8),label[entry.status]||entry.status));
    for(const x of entry.checks){
      box.append(el("div","test",el("span","", (x.platform||x.runner||"Python")+" · "+(x.scope==="format-only"?"格式检查 ":x.action==="build"?"编译 ":"测试 ")+(x.tests_run??"")+" 项"),
        el("span","sub","退出码 "+x.exit_code),pill(x.exit_code===0?"succeeded":"failed",x.exit_code===0?"通过":"失败")));
      if(x.build_seconds!=null)box.append(row(x.scheme||"耗时","排队 "+(x.queue_seconds??0)+"s · 编译 "+x.build_seconds+"s · 测试 "+(x.test_seconds??"含在编译中 ")+(x.test_seconds!=null?"s":"")));
    }
  }
  if(r.interrupted_from) {
    box.append(head("中断记录"),row("中断时",stateNames[r.interrupted_from]||r.interrupted_from));
    if(r.last_resumed_at)box.append(row("最近恢复",new Date(r.last_resumed_at*1000).toLocaleString("zh-CN")));
  }
  const runs=[...r.tests,...r.integrations.flatMap(entry=>entry.checks)];
  for (const x of runs.filter(item=>item.control_device)){
    box.append(row("原生控件 · "+x.control_device, (x.isolation_probe?"隔离检查通过":"隔离未确认")+" · "+x.required_controls+" 项必测 · "+(x.controls_verified?"通过":"未通过")+" · 未启动 App 宿主"));
  }
  const interactions=runs.filter(x=>x.run_id);
  if(interactions.length){
    box.append(head("交互与命令行复验","仅本机证据"));
    for(const x of interactions){
      const label=({browser:"浏览器","node-cli":"Node.js","python-cli":"Python"})[x.runner]||x.runner;
      const failed=x.failed_cases||[];
      box.append(row(label+" · "+(x.phase==="focused"?"定向":"全量"),(x.tests_run-failed.length)+"/"+x.tests_run+" 通过"+(failed.length?" · "+failed.join("、"):"")));
      if(x.regressions?.length)box.append(row("新回归",x.regressions.join("、")+(x.rolled_back?" · 候选修改已撤回":" · 未确认还原")));
      box.append(row("运行编号",el("code","",x.run_id)));
    }
  }
  const checks=[...r.builds.map(x=>["编译",x]),...r.tests.map(x=>[x.scope==="format-only"?"格式检查":x.test_filter?"定向测试":"测试",x]),
    ...r.clean_checks.map(x=>[x.action==="build"?"干净编译":"全量回归",x])];
  if(checks.length) {
    box.append(head("编译与测试",checks.length+" 次记录"));
    checks.forEach(([label,x],i)=>{
      const name=label+(Number.isInteger(x.tests_run)?" · "+x.tests_run+" 项":"");
      box.append(el("div","test",el("span","",String(i+1).padStart(2,"0")+"　"+name),
        el("span","sub","退出码 "+x.exit_code),pill(x.exit_code===0?"succeeded":"failed",x.exit_code===0?"通过":"失败")));
    });
  }
  if(r.nodes) {
    const w=r.workflow_budget;
    box.append(head("工作流依赖",money(w.estimated_cny)+" / "+money(w.limit_cny,2)));
    r.nodes.forEach(n=>{
      const b=btn("",()=>choose(n.job_id,true),"nodebox"+(n.job_id===selected?" selected":""));
      b.append(el("span","",(n.depends_on.length?n.depends_on.join(" + ")+" → ":"")+n.node_id),
        el("span","sub",model(n)),pill(n.status),icon("next"));box.append(b);
    });
  }
  box.append(head("运行信息",r.progress+" 轮"),row("任务编号",el("code","",r.job_id)),
    row("创建时间",new Date(r.created_at*1000).toLocaleString("zh-CN")),
    row("模型",r.model),row("令牌用量","输入 "+number(u.input_tokens)+" · 命中 "+number(u.cache_hit_tokens)+" · 输出 "+number(u.output_tokens)));
  if(r.job_budget_cny)box.append(row("任务预算",money(r.job_budget_cny,2)+" · 预留 "+money(u.reserved_cny,5)));
  if(r.questions_asked)box.append(row("向 GPT 提问",r.questions_asked+" 次 · 已答复 "+r.questions_answered+" 次"));
  box.append(head("权限与隔离",r.cleaned?"工作区已清理":r.authorized?"登记有效":"原授权已变更"));
  if(r.base_commit)box.append(row("Git 基线",el("code","",r.base_commit.slice(0,12))));
  if(r.authorized) {
    box.append(row("可读范围",chips(r.allowed_paths)),row("可写范围",r.write_paths.length?chips(r.write_paths):"只读"));
  }
  box.append(row("执行权限",[r.run_build?"编译":"",r.run_tests?"测试":""].filter(Boolean).join(" · ")||"不执行命令"));
  return box;
}
async function showPatch(r,box) {
  if(!r.authorized||!r.file_count) {
    box.append(empty(r.authorized?"没有文件变更":"原项目授权已变更，补丁不可见"));return;
  }
  box.append(head("变更文件",r.file_count+" 个文件"),...r.changed_files.map(f=>el("code","file",f)));
  try {
    const change=await api("/jobs/"+r.job_id+"/patch");
    if(change.sha256!==r.diff_sha256)throw new Error();
    box.append(head("已保存补丁","SHA-256 · "+change.sha256.slice(0,12)));
    const pre=el("pre");pre.tabIndex=0;
    change.text.split("\n").slice(0,2400).forEach(line=>{
      const type=line.startsWith("@@")?"hunk":line.startsWith("+")?"add":line.startsWith("-")?"del":"";
      pre.append(el("span",type,line));
    });
    box.append(pre);
    if(change.text.split("\n").length>2400)box.append(el("p","sub","仅预览前 2,400 行。请在本机审查完整补丁。"));
  } catch {box.append(empty("补丁不可预览，请核对本机授权、大小和校验值。"));}
}
function historyView(r) {
  return el("div","",head("执行记录","最近 "+r.events.length+" 条 · 新到旧"),
    ...r.events.map(x=>el("div","event",el("time","",fmt(x.ts)),el("i","dot"),events[x.event]||stateNames[x.event]||x.event)),
    r.events.length?null:empty("尚无执行记录"));
}
async function copy(text) {
  try {await navigator.clipboard.writeText(text);toast("已复制到剪贴板");}
  catch { popup("请手动复制",text,"完成"); }
}
function popup(title,text,button,fn) {
  const d=$("confirmation");
  if(d.open)return;
  $("confirmTitle").textContent=title;$("confirmText").textContent=text;
  $("confirmButton").textContent=button;
  d.returnValue="cancel";d.onclose=()=>{if(d.returnValue==="confirm"&&fn)fn();};d.showModal();
}
function change(r,op) {
  const pause=op==="interrupt";
  popup(pause?"暂停任务？":"永久取消此任务？",r.project_id+" · "+r.job_id.slice(0,8)+"\n"+
    (pause?"等待当前步骤结束并保留检查点。后续恢复需要明确委派。":"取消后无法恢复。保留已有补丁，已发出的请求仍可能计费。"),
    pause?"确认暂停":"确认取消",async()=>{
      try {
        await api("/action",{job_id:r.job_id,action:op,status:r.status,resume_count:r.resume_count||0});
        toast(pause?"已申请暂停":"已申请取消");
      } catch {toast("任务状态已变化或操作不可用，请刷新后核对");}
      await refresh();
    });
}
function render(r) {
  const pane=$("detail"),id=btn("",()=>copy(r.job_id),"small-icon","copy");id.title="复制任务编号";id.setAttribute("aria-label",id.title);
  const title=el("div","itemtitle",el("div","brief",el("span","glyph "+r.mode,icon(r.mode)),
    el("div","",el("h2","",r.project_id),el("div","idbar",role(r)+" · "+model(r)+" · "+(r.mode==="write"?"独立写入":"只读")+" · ",el("code","",r.job_id.slice(0,8)),id))),
    pill(r.status,r.interrupt_requested?"正在暂停":""));
  pane.replaceChildren(title);
  const paused=r.status==="interrupted";
  const resumable=paused&&r.checkpoint&&r.authorized;
  let note="";
  if(paused)note=resumable?"已中断，未自动重试。请在 Codex 复核检查点、权限和费用。":"此任务缺少有效检查点或原授权，无法恢复。";
  if(r.status==="failed")note=r.failure_hint||"任务失败。请在 Codex 核对任务结果和费用，避免重复请求。";
  if(r.status==="skipped")note="前置任务未成功，本节点没有执行。请查看工作流依赖。";
  if(r.status==="waiting_for_parent")note="正在等待 GPT 答复。请在原 Codex 对话中处理。";
  if(r.status==="waiting_for_handoff")note="等待 GPT 在原对话中审查并交接补丁。";
  if(r.usage.reserved_cny&&paused)note+="\n尚有 "+money(r.usage.reserved_cny,6)+" 预留费用未结算，需先确认。";
  if(note) {
    const instruction="委派 DS 恢复任务 "+r.job_id+"，先核验检查点。沿用原授权、模型和剩余预算，有未结算预留请先问我。";
    pane.append(el("div","notice",el("p","",note),resumable?btn("复制恢复指令",()=>copy(instruction),"","copy"):null));
  }
  const active=["active","attention"].includes(category(r.status))&&!["cancelling","failed","interrupted"].includes(r.status);
  if(active||(paused&&r.checkpoint)) {
    const actions=el("div","actions");
    if(active&&r.checkpoint&&!r.interrupt_requested)actions.append(btn("暂停任务",()=>change(r,"interrupt"),"","pause"));
    actions.append(btn("取消任务",()=>change(r,"cancel"),"danger"));pane.append(actions);
  }
  const tabs=el("div","tabs");
  for(const [key,name] of Object.entries({info:"概览",files:"变更",logs:"执行记录"})) {
    const b=btn(name,()=>{tab=key;render(r);},tab===key?"active":"");
    if(key==="files")b.append(el("span","",r.file_count));b.setAttribute("aria-pressed",String(tab===key));tabs.append(b);
  }
  pane.append(tabs);
  if(tab==="files"){const box=el("div");pane.append(box);showPatch(r,box);}
  else pane.append(tab==="info"?overview(r):historyView(r));
}
async function loadDetail(id) {
  const version=++pageVersion;
  try {
    const r=await api("/jobs/"+id);
    if(id===selected&&version===pageVersion&&!closing) {
      if(!detail||evidence(detail)!==evidence(r)) {detail=r;render(r);}
    }
  } catch {if(selected===id&&!detail)$("detail").replaceChildren(empty("任务不可用，请刷新后重试。"));}
}
async function refresh(manual=false) {
  if(loading||closing)return;
  loading=true;
  try {
    const data=await api("/jobs/0/list");
    const jobs=[...data.jobs];
    for(let n=100;n<data.total;n+=100)jobs.push(...(await api("/jobs/"+n+"/list")).jobs);
    if(closing)return;
    items=[...new Map(jobs.map(x=>[x.job_id,x])).values()];
    const projects=[...new Set(items.map(r=>r.project_id))].sort();
    if($("project").options.length!==projects.length+1||projects.some((p,i)=>$("project").options[i+1]?.value!==p)) {
      const old=$("project").value;$("project").replaceChildren(new Option("所有项目",""),...projects.map(p=>new Option(p,p)));
      if(projects.includes(old))$("project").value=old;
    }
    stats(data);
    const rows=list();
    if(!selected&&rows.length)choose(rows[0].job_id);
    else if(selected)await loadDetail(selected);
    updateConnection();if(manual)toast("数据已更新");
  } catch(e) {
    if(closing)return;
    if(e.message==="403")terminate("会话失效，请重新打开 DS 任务面板。");
    else {updateConnection(true);if(!detail)$("detail").replaceChildren(empty("暂时无法读取任务，请重新打开面板。"));}
  } finally {loading=false;}
}
async function start() {
  try {
    if(pairing) {
      const challenge=await api("/pair",{});
      const label=el("div","empty",el("h2","","连接本机面板"),el("p","","在启动终端核对并输入下方编号"),el("h1","",challenge.label));
      document.body.prepend(label);$("shell").hidden=true;
      for(;;) {
        await new Promise(resolve=>setTimeout(resolve,950));
        const result=await api("/session",{nonce:challenge.nonce});
        if(result.token) {token=result.token;sessionStorage.setItem("ds",token);break;}
      }
      label.remove(); $("shell").hidden=false;
    } else if(nonce) {token=(await api("/session",{nonce})).token;sessionStorage.setItem("ds",token);}
    else token=sessionStorage.getItem("ds");
    if(!token)throw new Error();
  } catch {document.body.querySelector(":scope > .empty")?.remove();$("shell").hidden=false;terminate("此链接已失效，请在本机重新打开 DS 任务面板。");return;}
  for(const [key,label] of Object.entries(filters)){
    const b=btn(label,()=>{
      filter=key;
      for(const c of $("filters").children)c.classList.toggle("active",c===b);
      filterChanged();
    },key===filter?"active":"");
    $("filters").append(b);
  }
  $("back").onclick=()=>{$("shell").classList.remove("focused");};
  $("auto").onclick=()=>{live=!live;updateConnection();if(live)refresh();};
  $("reload").onclick=()=>refresh(true);
  $("query").oninput=filterChanged;$("project").onchange=filterChanged;
  $("shutdown").onclick=()=>popup("关闭本地服务？","结束当前面板会话。正在执行的任务将继续运行。","关闭服务",async()=>{
    try {await api("/close",{});terminate("面板服务已关闭，运行中的任务不受影响。");}
    catch {toast("无法连接本地服务");}
  });
  await refresh();
  setInterval(()=>{
    if(!closing&&live&&!document.hidden&&!$("confirmation").open) {
      if(Date.now()-lastAction>900000){live=false;updateConnection();return;}
      refresh();
    }
  },3000);
  document.addEventListener("visibilitychange",()=>{if(live&&!document.hidden)refresh();});
}
start();
