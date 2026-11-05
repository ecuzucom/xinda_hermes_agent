"""本地只读 Web 看板：http.server + 单文件前端，无任何写操作路由。

安全边界（Task 9 收紧为「真只读」）：
- 只绑 127.0.0.1；只暴露 GET，POST/PUT/PATCH/DELETE 一律 405；
- 每个请求都用 `store.connect_readonly`（SQLite mode=ro）打开既有库：既拒写、也不
  会在库缺失时顺手建一个空库掩盖采集失败；
- 响应全部来自看板库（已脱敏摘要，无原文），异常响应只回错误类型名，不泄露路径或 SQL；
- 所有区块共用 Task 7 的 filters 口径（`/api/filters` 暴露可选项，`/api/summary`、
  `/api/tasks`、`/api/anomalies` 消费同一套筛选键），杜绝「同一指标两处口径不一致」；
- 例外一处：`/api/kanban` 不读中枢库，它按 `kanban` 模块的只读口径直读 hermes 看板库
  （`mode=ro`，另一套状态机），因此不受上面那条 filters 口径约束。
"""
from __future__ import annotations

import json
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import errors, kanban, states
from .filters import clean_filters, task_rows
from .kpi import daily_trend, kpi
from .report import build_summary
from .store import DEFAULT_DB, connect_readonly, fetch_all, fetch_one

INDEX_HTML = """<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<title>hermes board · agent CLI 执行看板</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{--bg:#0d1117;--card:#161b22;--line:#30363d;--fg:#c9d1d9;--dim:#8b949e;
--ok:#3fb950;--bad:#f85149;--warn:#d29922;--acc:#58a6ff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:14px/1.5 ui-monospace,Menlo,Consolas,monospace}
header{padding:14px 20px;border-bottom:1px solid var(--line)}
h1{font-size:16px;margin:0 0 10px}h1 span{color:var(--acc)}
main{padding:16px 20px;max-width:1280px;margin:0 auto}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px}
.card .v{font-size:22px;font-weight:700}.card .l{color:var(--dim);font-size:12px}
section{margin-top:22px}h2{font-size:14px;color:var(--dim);text-transform:uppercase}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);
border-radius:8px;overflow:hidden}
th,td{padding:7px 10px;border-bottom:1px solid var(--line);text-align:left;font-size:13px;
white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:340px}
th{color:var(--dim);font-weight:400;background:#1c2129}
.ok{color:var(--ok)}.bad{color:var(--bad)}.warn{color:var(--warn)}.dim{color:var(--dim)}
.acc{color:var(--acc)}
.sbar{display:flex;height:22px;border-radius:6px;overflow:hidden;margin-bottom:8px}
.sbar span{display:flex;align-items:center;justify-content:center;font-size:11px;font-weight:700;color:#0d1117}
.slegend{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:8px;font-size:12px}
.slegend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:4px}
.filters{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
select,input{background:var(--card);color:var(--fg);border:1px solid var(--line);
border-radius:6px;padding:4px 8px}
svg{background:var(--card);border:1px solid var(--line);border-radius:8px}
.drawer{position:fixed;top:0;right:-620px;width:620px;height:100%;background:var(--card);
border-left:1px solid var(--line);transition:right .2s;padding:16px;overflow:auto;z-index:9}
.drawer.open{right:0}.close{float:right;cursor:pointer;color:var(--acc)}
tr[data-task-id]{cursor:pointer}tr[data-task-id]:hover{background:#1c2129}
</style></head><body>
<header>
<h1><span>hermes</span> board · agent CLI 会话与任务执行看板（只读）</h1>
<div class="filters">
<select id="fCli"><option value="">全部 CLI</option></select>
<select id="fStatus"><option value="">全部状态</option></select>
<select id="fModel"><option value="">全部模型</option></select>
<select id="fTool"><option value="">全部工具</option></select>
<select id="fTaskType"><option value="">全部类型</option></select>
<select id="fPromptProfile"><option value="">全部 profile</option></select>
<input id="fProject" placeholder="项目 含…">
<input id="fSince" placeholder="since 2026-11-01">
<input id="fUntil" placeholder="until 2026-11-30">
</div>
</header>
<main>
<div class="cards" id="kpis"></div>
<section><h2>九态分布</h2><div id="states"></div></section>
<section><h2>异常模式（七类）</h2><div id="anomalies"></div></section>
<section><h2>每日趋势</h2><div id="trend"></div></section>
<section><h2>问题归因（七类）</h2><div id="issues"></div></section>
<section><h2>经验沉淀</h2><div id="lessons"></div></section>
<section><h2>会话</h2><div id="sessions"></div></section>
<section><h2>任务</h2><div id="tasks"></div></section>
</main>
<div class="drawer" id="drawer"><span class="close" id="drawerClose">✕ 关闭</span>
<div id="drawerBody"></div></div>
<script>
const $=s=>document.querySelector(s);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
// 九态：颜色 + 中文标签 + 语义样式类（denied=被拒绝，与 errors.TASK_STATUSES 同口径）
const SC={queued:'#6e7681',running:'#58a6ff',awaiting_human:'#d29922',
 success:'#3fb950',failed:'#f85149',interrupted:'#da3633',timeout:'#b87a16',
 quota_limited:'#8b5cf6',denied:'#f0883e'};
const SL={queued:'排队中',running:'运行中',awaiting_human:'等待人工',
 success:'成功',failed:'失败',interrupted:'中断',timeout:'超时',
 quota_limited:'配额受限',denied:'被拒绝'};
const cls={success:'ok',failed:'bad',timeout:'bad',quota_limited:'bad',denied:'bad',
 interrupted:'warn',awaiting_human:'warn',running:'acc',queued:'dim'};
const ORDER=['queued','running','awaiting_human','success','failed','interrupted',
 'timeout','quota_limited','denied'];
async function jget(u){const r=await fetch(u);if(!r.ok)throw 0;return r.json()}
function qs(){const p=new URLSearchParams();
 for(const [id,k] of [['fCli','cli'],['fStatus','status'],['fModel','model'],
  ['fTool','tool'],['fTaskType','task_type'],['fPromptProfile','prompt_profile'],
  ['fProject','project'],['fSince','since'],['fUntil','until']]){
  const v=$('#'+id).value;if(v)p.set(k,v);}
 return p.toString();}
function tbl(cols,rows,taskid){
 let h='<table><tr>'+cols.map(c=>'<th>'+esc(c[0])+'</th>').join('')+'</tr>';
 for(const row of rows){h+='<tr'+(taskid?` data-task-id="${esc(row[taskid])}"`:'')+
  '>'+row.map((v,i)=>{const c=(i===row.length-1&&cls[v])?cls[v]:(cls[v]||'');
  return '<td class="'+c+'">'+esc(v)+'</td>';}).join('')+'</tr>';}
 return h+'</table>';}
function trendSvg(t){
 if(!t.length)return '<span class=dim>暂无数据</span>';
 const W=900,H=120,P=6,max=Math.max(...t.map(x=>x.tasks))||1;
 const bw=(W-P*2)/t.length;
 let s='<svg width="100%" viewBox="0 0 '+W+' '+H+'">';
 t.forEach((x,i)=>{const h=(H-30)*x.tasks/max;
  s+='<rect x='+(P+i*bw)+' y='+(H-20-h)+' width='+(bw-2)+' height='+h+' fill="#58a6ff" opacity=.7/>';
  const hf=(H-30)*x.fail/max;
  if(x.fail)s+='<rect x='+(P+i*bw)+' y='+(H-20-hf)+' width='+(bw-2)+' height='+hf+' fill="#f85149"/>';
  s+='<text x='+(P+i*bw)+' y='+(H-6)+' font-size=9 fill="#8b949e">'+esc(x.d.slice(5))+'</text>';});
 return s+'</svg>';}
function stateBar(sr){
 const tot=Object.values(sr).reduce((a,b)=>a+b,0)||1;
 let sh='<div class=sbar>'+ORDER.map(s=>{const n=sr[s]||0;
  return n?`<span style="width:${(100*n/tot).toFixed(1)}%;background:${SC[s]}" title="${SL[s]}: ${n}">${n}</span>`:'';}).join('')+'</div>';
 sh+='<div class=slegend>'+ORDER.map(s=>
  `<span><i style="background:${SC[s]}"></i>${SL[s]} ${sr[s]||0}</span>`).join('')+'</div>';
 return sh;}
function anomalyBlock(a){
 const spec=[['recurring_failures','同类复发',['工作项','失败次数','错误类型'],r=>[r.sample||'',r.fails,r.error_types||'']],
  ['repeat_waste','重复浪费',['CLI','工具','次数','含错误'],r=>[r.cli,r.tool_name,r.times,r.errors]],
  ['stalled_queue','排队卡口',['CLI','项目','标题'],r=>[r.cli,(r.project||'').split('/').pop(),r.title||r.instruction_head||'']],
  ['stale_active','陈旧活动',['CLI','状态','最后事件','进程'],r=>[r.cli,SL[r.status]||r.status,r.last_at||'',(r.alive?'存活':'已退')]],
  ['model_retry','高重试',['CLI','最大重试','带错','错误类型'],r=>[r.cli,r.max_attempt,r.errors,r.error_types||'']],
  ['nonconvergence','不收敛',['CLI','loop','续跑','归因'],r=>[r.cli,r.loop_count,r.continuation_count,r.error_type||'']],
  ['slow_outliers','慢离群',['CLI','类型','耗时ms','阈值ms'],r=>[r.cli,r.task_type,r.duration_ms,r.threshold_ms]]];
 let out='';
 for(const [key,label,cols,mk] of spec){const rows=(a[key]||[]).slice(0,6);
  if(!rows.length)continue;
  out+='<p style="color:var(--dim);margin:8px 0 4px">'+label+'</p><table><tr>'
   +cols.map(c=>'<th>'+esc(c)+'</th>').join('')+'</tr>';
  for(const r of rows){const tid=esc(r.task_id||r.instruction_digest||'');
   out+='<tr data-task-id="'+tid+'">'+mk(r).map(c=>'<td>'+esc(c)+'</td>').join('')+'</tr>';}
  out+='</table>';}
 return out||'<span class=dim>未发现异常模式</span>';}
async function openTask(id){
 if(!id)return;
 try{const d=await jget('/api/task?id='+encodeURIComponent(id));
  const t=d.task||{};
  let h='<h3>任务 '+esc(id)+'</h3><pre>'+esc(JSON.stringify({
    cli:t.cli,status:t.status,error_type:t.error_type,task_type:t.task_type,
    duration_ms:t.duration_ms,started_at:t.started_at,ended_at:t.ended_at,
    needs_human:t.needs_human,status_reason:t.status_reason},null,1))+'</pre>';
  h+='<h4>工具链路</h4>'+tbl(['工具','类别','输入摘要','err','ts'],
    (d.tool_calls||[]).map(x=>[x.tool_name,x.tool_kind,x.input_head||'',x.is_error?'✗':'',x.ts||'']));
  h+='<h4>模型调用</h4>'+tbl(['模型','端','attempt','in tok','out tok','错误'],
    (d.model_calls||[]).map(x=>[x.model,x.endpoint_kind||'',x.attempt||'',x.input_tokens||'',x.output_tokens||'',x.error_type||'']));
  h+='<h4>事件证据链</h4>'+tbl(['ts','类型','级别','摘要'],
    (d.events||[]).map(x=>[x.ts||'',x.type||'',x.level||'',x.text||'']));
  $('#drawerBody').innerHTML=h;$('#drawer').classList.add('open');
 }catch(e){$('#drawerBody').innerHTML='<p class=bad>任务证据加载失败</p>';
  $('#drawer').classList.add('open');}
}
function closeDrawer(){$('#drawer').classList.remove('open')}
async function refresh(){
 const q=qs();
 const d=await jget('/api/summary?'+q);const k=d.kpi;
 $('#kpis').innerHTML=[
  ['任务',k.tasks,''],['成功率',(k.success_rate==null?'-':(k.success_rate*100).toFixed(1)+'%'),'ok'],
  ['失败率',(k.failure_rate==null?'-':(k.failure_rate*100).toFixed(1)+'%'),'bad'],
  ['活跃',k.active,'warn'],['平均耗时',(k.avg_duration_ms??'-')+'ms',''],
  ['最长',(k.max_duration_ms??'-')+'ms',''],['问题',(d.issues||[]).length,'bad'],
  ['经验',(d.lessons||[]).length,'']].map(x=>'<div class=card><div class="v '+x[2]+'">'+
  x[1]+'</div><div class=l>'+x[0]+'</div></div>').join('');
 const sr=(d.states&&d.states.rollup&&d.states.rollup.by_status)||{};
 $('#states').innerHTML=stateBar(sr);
 $('#anomalies').innerHTML=anomalyBlock(d.anomalies||{});
 $('#trend').innerHTML=trendSvg(d.trend||[]);
 $('#issues').innerHTML=tbl(['类别','优先级','问题','次数','建议'],
  (d.issues||[]).map(x=>[x.category,x.priority,x.title,x.occurrences,x.suggestion]));
 const lsn=[];const seen=new Set();
 for(const x of [...(d.lessons_recent||[]),...(d.lessons||[])]){const k=x.kind+'|'+x.pattern;if(!seen.has(k)){seen.add(k);lsn.push(x);}}
 $('#lessons').innerHTML=tbl(['类型','模式','CLI','模型','置信'],
  lsn.map(x=>[x.kind,x.pattern,x.recommended_cli||'',x.recommended_model||'',x.confidence]));
 $('#sessions').innerHTML=tbl(['key','CLI','项目','模型','开始','消息','工具','状态'],
  (d.sessions_recent||[]).map(x=>[x.session_key.slice(0,28),x.cli,
   (x.project||'').split('/').pop(),x.model||'',x.started_at,x.message_count,x.tool_call_count,x.status||'']));
 const ts=await jget('/api/tasks?limit=80&'+q);
 $('#tasks').innerHTML='<table><tr><th>会话</th><th>CLI</th><th>#</th><th>指令</th>'
  +'<th>状态</th><th>失败原因</th><th>耗时ms</th></tr>'+ts.map(x=>
   '<tr data-task-id="'+esc(x.task_id)+'"><td>'+esc((x.session_key||'').slice(0,24))
   +'</td><td>'+esc(x.cli)+'</td><td>'+esc(x.seq)+'</td><td>'+esc(x.instruction_head)
   +'</td><td class="'+(cls[x.status]||'')+'">'+esc(x.status)+'</td><td>'+esc(x.error_type||'')
   +'</td><td>'+esc(x.duration_ms??'')+'</td></tr>').join('')+'</table>';
}
async function loadFilters(){
 const f=await jget('/api/filters');
 const fill=(id,vals)=>{const sel=$('#'+id);const keep=sel.value;
  sel.innerHTML='<option value="">'+sel.options[0].textContent+'</option>'+
   vals.map(v=>'<option>'+esc(v)+'</option>').join('');sel.value=keep;};
 fill('fCli',f.cli||[]);fill('fStatus',(f.status||[]).map(s=>s));
 fill('fModel',f.model||[]);fill('fTool',f.tool||[]);
 fill('fTaskType',f.task_type||[]);fill('fPromptProfile',f.prompt_profile||[]);
}
document.addEventListener('click',e=>{const tr=e.target.closest('tr[data-task-id]');
 if(tr)openTask(tr.getAttribute('data-task-id'));});
$('#drawerClose').addEventListener('click',closeDrawer);
['fCli','fStatus','fModel','fTool','fTaskType','fPromptProfile','fSince','fUntil']
 .forEach(id=>$('#'+id).addEventListener('change',refresh));
let pt;$('#fProject').addEventListener('input',()=>{clearTimeout(pt);pt=setTimeout(refresh,300)});
loadFilters();refresh();setInterval(refresh,30000);
</script></body></html>"""


def _json(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")


def _filters(qs: dict) -> dict:
    return clean_filters(qs)


def _available(conn, sql: str, params=()) -> list[str]:
    """distinct 取值列表（供筛选下拉），过滤掉空值。"""
    return sorted({r[list(r.keys())[0]] for r in fetch_all(conn, sql, params)
                   if r[list(r.keys())[0]]})


def make_handler(db_path: Path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # 安静模式
            pass

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _readonly(self):
            """每个请求都开一条 mode=ro 连接：库缺失或不可读只回笼统错误，不外泄路径。"""
            try:
                return connect_readonly(db_path)
            except (sqlite3.Error, OSError):
                self._send(503, _json({"error": "database unavailable"}), "application/json")
                return None

        def _reject_write(self):
            # 只读观察层：任何写方法一律 405，不提供「执行/修改/删除」入口
            self._send(405, _json({"error": "method not allowed"}), "application/json")

        do_POST = do_PUT = do_PATCH = do_DELETE = lambda self: self._reject_write()  # noqa: E731

        def do_GET(self):  # noqa: N802 - http.server 约定
            parsed = urlparse(self.path)
            qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            conn = self._readonly()
            if conn is None:
                return
            try:
                self._route(conn, parsed.path, qs)
            except Exception as exc:  # noqa: BLE001 - 只回类型名，不泄露 SQL/路径
                self._send(500, _json({"error": type(exc).__name__}), "application/json")
            finally:
                conn.close()

        def _route(self, conn, path: str, qs: dict):
            if path == "/":
                self._send(200, INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path == "/api/filters":
                models = set(_available(conn, "SELECT DISTINCT model FROM tasks WHERE model<>''"))
                models |= set(_available(conn, "SELECT DISTINCT model FROM model_calls WHERE model<>''"))
                self._send(200, _json({
                    "cli": _available(conn, "SELECT DISTINCT cli FROM tasks WHERE cli<>''"),
                    "status": list(errors.TASK_STATUSES),
                    "model": sorted(m for m in models if m),
                    "tool": _available(conn,
                                       "SELECT DISTINCT tool_name FROM tool_calls WHERE tool_name<>''"),
                    "task_type": _available(conn,
                                            "SELECT DISTINCT task_type FROM tasks WHERE task_type<>''"),
                    "prompt_profile": _available(conn,
                                                 "SELECT DISTINCT prompt_profile FROM tasks WHERE prompt_profile<>''"),
                    "project": _available(conn,
                                          "SELECT DISTINCT project FROM tasks WHERE project<>''"),
                }), "application/json")
                return
            if path == "/api/summary":
                filters = _filters(qs)
                summary = build_summary(conn, filters)
                summary["anomalies"] = states.anomalies(conn, filters, limit=10)
                self._send(200, _json(summary), "application/json")
                return
            if path == "/api/anomalies":
                self._send(200, _json(states.anomalies(conn, _filters(qs),
                                                       limit=min(int(qs.get("limit", 20)), 100))),
                           "application/json")
                return
            if path == "/api/tasks":
                limit = min(int(qs.get("limit", 100)), 500)
                self._send(200, _json(task_rows(conn, _filters(qs), limit)), "application/json")
                return
            if path == "/api/task":
                tid = qs.get("id", "")
                task = fetch_one(conn, "SELECT * FROM tasks WHERE task_id=?", (tid,))
                if not task:
                    self._send(404, _json({"error": "task not found"}), "application/json")
                    return
                self._send(200, _json({
                    "task": task,
                    "tool_calls": fetch_all(
                        conn, "SELECT * FROM tool_calls WHERE task_id=? ORDER BY ts, call_id", (tid,)),
                    "model_calls": fetch_all(
                        conn, "SELECT * FROM model_calls WHERE task_id=? ORDER BY ts, call_id", (tid,)),
                    "events": fetch_all(
                        conn, "SELECT * FROM events WHERE task_id=? ORDER BY ts, event_key", (tid,)),
                }), "application/json")
                return
            if path == "/api/session":
                key = qs.get("key", "")
                sess = fetch_all(conn, "SELECT * FROM sessions WHERE session_key=?", (key,))
                tasks = fetch_all(conn, "SELECT * FROM tasks WHERE session_key=? ORDER BY seq", (key,))
                tools = fetch_all(conn, "SELECT * FROM tool_calls WHERE session_key=? ORDER BY ts LIMIT 50", (key,))
                models = fetch_all(conn, "SELECT * FROM model_calls WHERE session_key=? ORDER BY ts LIMIT 50", (key,))
                self._send(200, _json({"session": sess[0] if sess else None,
                                       "tasks": tasks, "tools": tools, "models": models}),
                           "application/json")
                return
            if path == "/api/cli_usage":
                self._send(200, _json(kpi(conn, _filters(qs))["cli_usage"]), "application/json")
                return
            if path == "/api/issues":
                self._send(200, _json(fetch_all(
                    conn, "SELECT * FROM issues ORDER BY occurrences DESC LIMIT 100")),
                    "application/json")
                return
            if path == "/api/lessons":
                self._send(200, _json(fetch_all(
                    conn, "SELECT * FROM lessons ORDER BY confidence DESC LIMIT 100")),
                    "application/json")
                return
            if path == "/api/trend":
                self._send(200, _json(daily_trend(conn, int(qs.get("days", 14)), _filters(qs))),
                           "application/json")
                return
            if path == "/api/kanban":
                # 统筹卡分派与执行进度：读 hermes 看板库，与中枢库无关
                self._send(200, _json(kanban.snapshot_all(
                    stall_minutes=max(int(qs.get("stall-minutes", 5)), 1),
                    hours=max(float(qs.get("hours", 0)), 0),
                    slug=qs.get("board", ""))), "application/json")
                return
            self._send(404, _json({"error": "not found"}), "application/json")

    return Handler


def serve(db_path: Path | str | None = None, host: str = "127.0.0.1", port: int = 8788) -> None:
    """启动只读看板服务。**不创建缺失库**：先用只读连接验证库存在，缺失即抛
    FileNotFoundError（早于绑端口、早于 serve_forever），避免误建空库掩盖采集失败。"""
    path = Path(db_path) if db_path else DEFAULT_DB
    probe = connect_readonly(path)   # 库不存在 → FileNotFoundError，且不会建库
    probe.close()
    httpd = ThreadingHTTPServer((host, port), make_handler(path))
    print(f"hermes board serving http://{host}:{port}  (只读看板，Ctrl+C 退出)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.shutdown()
