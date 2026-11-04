"""本地只读 Web 看板：http.server + 单文件前端，无任何写操作路由。

安全边界：
- 只绑 127.0.0.1；只暴露 GET；响应全部来自看板库（已脱敏摘要，无原文）。
- 不提供任何"执行/修改/删除"接口——本模块没有 POST 处理路径。
"""
from __future__ import annotations

import json
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .kpi import daily_trend, kpi
from .report import build_summary
from .store import connect, fetch_all, init_db

INDEX_HTML = """<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<title>hermes board · agent CLI 执行看板</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{--bg:#0d1117;--card:#161b22;--line:#30363d;--fg:#c9d1d9;--dim:#8b949e;
--ok:#3fb950;--bad:#f85149;--warn:#d29922;--acc:#58a6ff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:14px/1.5 ui-monospace,Menlo,Consolas,monospace}
header{padding:14px 20px;border-bottom:1px solid var(--line);display:flex;
justify-content:space-between;align-items:center}
h1{font-size:16px;margin:0}h1 span{color:var(--acc)}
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
.sbar{display:flex;height:22px;border-radius:6px;overflow:hidden;margin-bottom:8px}
.sbar span{display:flex;align-items:center;justify-content:center;font-size:11px;font-weight:700;color:#0d1117}
.slegend{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:8px;font-size:12px}
.slegend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:4px}
select,input{background:var(--card);color:var(--fg);border:1px solid var(--line);
border-radius:6px;padding:4px 8px}
svg{background:var(--card);border:1px solid var(--line);border-radius:8px}
.drawer{position:fixed;top:0;right:-560px;width:560px;height:100%;background:var(--card);
border-left:1px solid var(--line);transition:right .2s;padding:16px;overflow:auto;z-index:9}
.drawer.open{right:0}.close{float:right;cursor:pointer;color:var(--acc)}
</style></head><body>
<header><h1><span>hermes</span> board · agent CLI 会话与任务执行看板（只读）</h1>
<div>
<select id="fCli"><option value="">全部 CLI</option></select>
<select id="fStatus"><option value="">全部状态</option>
<option>success</option><option>failed</option><option>timeout</option>
<option>interrupted</option><option>awaiting_human</option>
<option>quota_limited</option></select>
<input id="fSince" placeholder="since 2026-11-01">
</div></header>
<main>
<div class="cards" id="kpis"></div>
<section><h2>八态分布</h2><div id="states"></div></section>
<section><h2>每日趋势</h2><div id="trend"></div></section>
<section><h2>问题归因（七类）</h2><div id="issues"></div></section>
<section><h2>经验沉淀</h2><div id="lessons"></div></section>
<section><h2>会话</h2><div id="sessions"></div></section>
<section><h2>任务</h2><div id="tasks"></div></section>
</main>
<div class="drawer" id="drawer"><span class="close" onclick="closeDrawer()">✕ 关闭</span>
<div id="drawerBody"></div></div>
<script>
const $=s=>document.querySelector(s);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const cls={success:'ok',failed:'bad',timeout:'bad',quota_limited:'bad',
interrupted:'warn',awaiting_human:'warn',
running:'acc',queued:'dim'};
async function jget(u){const r=await fetch(u);return r.json()}
function tbl(cols,rows,onclick){
 let h='<table><tr>'+cols.map(c=>'<th>'+esc(c[0])+'</th>').join('')+'</tr>';
 for(const row of rows){h+='<tr'+(onclick?' onclick="rowClick(\\''+esc(row[0])+'\\')"':'')+
 ' style="'+(onclick?'cursor:pointer':'')+'">'+
 row.map((v,i)=>'<td class="'+(i===cols.length-1&&cls[v]?cls[v]:(cls[v]||''))+'">'+
 esc(v)+'</td>').join('')+'</tr>';}
 return h+'</table>';
}
async function rowClick(sk){
 const d=await jget('/api/session?key='+encodeURIComponent(sk));
 let h='<h3>'+esc(d.session?.cli)+' 会话 '+esc(sk)+'</h3><pre>'+
  esc(JSON.stringify(d.session,null,1))+'</pre>';
 h+='<h4>任务轮</h4>'+tbl(['#','指令','状态','耗时ms','工具','错误'],
  (d.tasks||[]).map(t=>[t.seq,t.instruction_head,t.status,t.duration_ms??'',t.tool_count,t.error_type]));
 h+='<h4>工具链路（前 50）</h4>'+tbl(['工具','类别','输入摘要','err','ts'],
  (d.tools||[]).map(x=>[x.tool_name,x.tool_kind,x.input_head,x.is_error?'✗':'',x.ts]));
 h+='<h4>模型调用</h4>'+tbl(['模型','端','in tok','out tok','错误'],
  (d.models||[]).map(x=>[x.model,x.endpoint_kind,x.input_tokens??'',x.output_tokens??'',x.error_type]));
 $('#drawerBody').innerHTML=h;$('#drawer').classList.add('open');
}
function closeDrawer(){$('#drawer').classList.remove('open')}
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
 return s+'</svg>';
}
async function refresh(){
 const f='/api/summary?cli='+encodeURIComponent($('#fCli').value)+
  '&status='+encodeURIComponent($('#fStatus').value)+
  '&since='+encodeURIComponent($('#fSince').value);
 const d=await jget(f);const k=d.kpi;
 $('#kpis').innerHTML=[
  ['任务',k.tasks,''],['成功率',(k.success_rate==null?'-':(k.success_rate*100).toFixed(1)+'%'),'ok'],
  ['失败率',(k.failure_rate==null?'-':(k.failure_rate*100).toFixed(1)+'%'),'bad'],
  ['活跃',k.active,'warn'],['平均耗时',(k.avg_duration_ms??'-')+'ms',''],
  ['最长',(k.max_duration_ms??'-')+'ms',''],['问题',(d.issues||[]).length,'bad'],
  ['经验',(d.lessons||[]).length,'']].map(x=>'<div class=card><div class="v '+x[2]+'">'+
  x[1]+'</div><div class=l>'+x[0]+'</div></div>').join('');
 // 八态分布条 + 排队卡口 + 重复浪费点
 const sr=d.states&&d.states.rollup&&d.states.rollup.by_status||{};
 const SC={queued:'#6e7681',running:'#58a6ff',awaiting_human:'#d29922',
  success:'#3fb950',failed:'#f85149',interrupted:'#da3633',timeout:'#b87a16',quota_limited:'#8b5cf6'};
 const SL={queued:'排队中',running:'运行中',awaiting_human:'等待人工',
  success:'成功',failed:'失败',interrupted:'中断',timeout:'超时',quota_limited:'配额受限'};
 const tot=Object.values(sr).reduce((a,b)=>a+b,0)||1;
 let sh='<div class=sbar>'+Object.entries(SC).map(([s,c])=>{
  const n=sr[s]||0;return n?`<span style="width:${(100*n/tot).toFixed(1)}%;background:${c}" title="${SL[s]}: ${n}">${n}</span>`:'';}).join('')+'</div>';
 sh+='<div class=slegend>'+Object.entries(SC).map(([s,c])=>
  `<span><i style="background:${c}"></i>${SL[s]} ${sr[s]||0}</span>`).join('')+'</div>';
 const stall=(d.states&&d.states.stalled_queue||[]).slice(0,8);
 if(stall.length) sh+=tbl(['CLI','项目','标题','入队时间','原因'],
  stall.map(x=>[x.cli,(x.project||'').split('/').pop(),x.title||x.instruction_head||'',x.queued_at||'',x.status_reason||'']));
 const waste=(d.states&&d.states.repeat_waste||[]).slice(0,6);
 if(waste.length) sh+='<p style="color:var(--dim);margin:8px 0 4px">重复调用浪费点</p>'+tbl(['CLI','工具','重复次数','含错误','入参摘要'],
  waste.map(x=>[x.cli,x.tool_name,x.times,x.errors,x.sample||'']));
 const rec=(d.states&&d.states.recurring_failures||[]).slice(0,6);
 if(rec.length) sh+='<p style="color:var(--dim);margin:8px 0 4px">同类复发（教训该沉淀的地方）</p>'+tbl(['状态','工作项','失败次数','错误类型'],
  rec.map(x=>[x.resolved?'已自愈':'仍未解决',x.sample||'',x.fails,x.error_types||'']));
 $('#states').innerHTML=sh;
 $('#trend').innerHTML=trendSvg(d.trend||[]);
 $('#issues').innerHTML=tbl(['类别','优先级','问题','次数','建议'],
  (d.issues||[]).map(x=>[x.category,x.priority,x.title,x.occurrences,x.suggestion]));
 $('#lessons').innerHTML=tbl(['类型','模式','CLI','模型','置信'],
  (d.lessons||[]).map(x=>[x.kind,x.pattern,x.recommended_cli||'',x.recommended_model||'',x.confidence]));
 $('#sessions').innerHTML=tbl(['key','CLI','项目','模型','开始','消息','工具','状态'],
  (d.sessions_recent||[]).map(x=>[x.session_key.slice(0,28),x.cli,
   (x.project||'').split('/').pop(),x.model||'',x.started_at,x.message_count,x.tool_call_count,x.status||'']));
 const ts=await jget('/api/tasks?limit=60&cli='+encodeURIComponent($('#fCli').value)+
  '&status='+encodeURIComponent($('#fStatus').value)+'&since='+encodeURIComponent($('#fSince').value));
 $('#tasks').innerHTML=tbl(['会话','CLI','#','指令','状态','耗时ms','err'],
  ts.map(x=>[x.session_key.slice(0,24),x.cli,x.seq,x.instruction_head,x.status,
   x.duration_ms??'',x.error_type||'']));
 const sel=$('#fCli');if(sel.options.length<2){const u=await jget('/api/cli_usage');
  u.forEach(x=>{const o=document.createElement('option');o.value=o.textContent=x.cli;sel.appendChild(o);});}
}
$('#fCli').onchange=refresh;$('#fStatus').onchange=refresh;$('#fSince').onchange=refresh;
refresh();setInterval(refresh,30000);
</script></body></html>"""


def _json(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")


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

        def do_GET(self):  # noqa: N802 - http.server 约定
            parsed = urlparse(self.path)
            qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            try:
                conn = connect(db_path)
            except sqlite3.Error as exc:
                self._send(500, _json({"error": str(exc)}), "application/json")
                return
            try:
                self._route(conn, parsed.path, qs)
            except Exception as exc:  # noqa: BLE001
                self._send(500, _json({"error": type(exc).__name__}), "application/json")
            finally:
                conn.close()

        def _route(self, conn, path: str, qs: dict):
            if path == "/":
                self._send(200, INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path == "/api/summary":
                filters = {k: qs.get(k, "") for k in ("cli", "status", "since")}
                from .report import build_summary as bs
                summary = bs(conn)
                summary["kpi"] = kpi(conn, filters)
                self._send(200, _json(summary), "application/json")
                return
            if path == "/api/tasks":
                sql, params = "SELECT * FROM tasks WHERE 1=1", []
                for key, col in (("cli", "cli"), ("status", "status")):
                    if qs.get(key):
                        sql += f" AND {col}=?"
                        params.append(qs[key])
                if qs.get("since"):
                    sql += " AND started_at >= ?"
                    params.append(qs["since"])
                sql += " ORDER BY started_at DESC LIMIT ?"
                params.append(min(int(qs.get("limit", 100)), 500))
                self._send(200, _json(fetch_all(conn, sql, params)), "application/json")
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
                self._send(200, _json(kpi(conn)["cli_usage"]), "application/json")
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
                self._send(200, _json(daily_trend(conn, int(qs.get("days", 14)))),
                           "application/json")
                return
            self._send(404, _json({"error": "not found"}), "application/json")

    return Handler


def serve(db_path: Path | str | None = None, host: str = "127.0.0.1", port: int = 8788) -> None:
    from .store import DEFAULT_DB
    path = Path(db_path) if db_path else DEFAULT_DB
    conn = connect(path)
    init_db(conn)
    conn.close()
    httpd = ThreadingHTTPServer((host, port), make_handler(path))
    print(f"hermes board serving http://{host}:{port}  (只读看板，Ctrl+C 退出)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.shutdown()
