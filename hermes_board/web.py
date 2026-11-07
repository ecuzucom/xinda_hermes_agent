"""hermes_board 展示层：Web 看板的单文件前端（零依赖 · 无构建 · 无 CDN · 无框架）。

为什么把 HTML 从 server.py 挪到这儿
    server.py 的职责是 HTTP 只读契约（绑 127.0.0.1、写方法一律 405、每请求 mode=ro），
    和「界面长什么样」是两件事混在一个 22KB 文件里：改一次配色要重读一遍路由代码，
    改一次路由要在同一串 HTML 里数引号。这里把展示层（HTML + 展示用标签字典）收成一个
    模块，server.py 只保留 `from .web import INDEX_HTML` 这一条接线——对外契约不变，
    tests/test_board_readonly.py 仍从 `hermes_board.server` 导入 `INDEX_HTML`。

三条不许破的口径（都对应真实裁定，不是审美偏好）
  1. **展示字符串不新立真源**：九态/归因细类/问题域的中文名一律来自
     `errors.STATUS_LABEL` / `errors.KIND_LABEL`（见 `LABELS`，经 `/api/filters` 下发），
     前端不硬编码第二份映射——否则 CLI 与 Web 对同一个 error_type 说出两种话。
     `hermes` 看板那套六态（todo/ready/running/blocked/done/archived）是**另一套状态机**，
     与九态互不并入（`docs/04` FC-35 口径），所以它在这里单独一组标签。
  2. **失败率永远带着「其中几条说不清」一起读**（FC-31 裁定 B）：KPI 区把
     `failures_without_basis` 与失败率同屏钉住，谁都不能只截走 0.384 那个数。
  3. **两张时钟不并列**（FC-36）：统筹卡的预算条只画 attempt 时钟，总龄另起一行弱层级。
     运行时 `enforce_max_runtime` 比的是 attempt；把总龄和预算并排写就是邀请读表人
     误 kill 一张还在预算内的健康卡。

借鉴的开源范式（2026-11-06 调研，逐条落在这里）
    Langfuse / Arize Phoenix 的「列表 + 详情抽屉 + 可分享 URL」；Sentry Discover 的
    「URL 承载筛选与排序、列可点排序」；GitHub Primer 的「primitive→semantic→component
    三层令牌 + 暗亮双主题只覆盖 semantic 层」；GitHub Actions / Datadog SLO 的
    「分段进度条 + 预算刻度线」；WCAG 1.4.1 的「状态不只靠颜色：图标 + 文字 + 纹理三通道」。
"""
from __future__ import annotations

# 展示用标签：与 errors.py 同源的直接转发，加上看板状态机（六态）的本地标签。
LABELS = {
    "board_status": {
        "todo": "待领取", "ready": "就绪", "running": "执行中",
        "blocked": "受阻", "done": "已完成", "archived": "已归档",
    },
    "category": {
        "model": "模型", "tool": "工具", "session": "会话/编排",
        "orchestration": "统筹", "environment": "环境", "security": "安全/权限",
        "resource": "资源",
    },
    # hermes 看板 task_runs.outcome 的字面值。这一层是「运行事实」，与
    # board_status（卡的声明）分开设：archived 配上 timed_out 才是真相，
    # 只看 status 会把没跑成的卡数进产出里。
    "run_outcome": {
        "completed": "跑完", "blocked": "受阻", "crashed": "崩溃",
        "timed_out": "超时", "spawn_failed": "起进程失败", "gave_up": "放弃",
        "reclaimed": "被回收", "failed": "失败",
    },
    # hermes 看板 tasks.workspace_kind 的字面值：这张卡的写入面在哪（FR-W1/FR-W2）。
    # unknown 不等于 scratch——老库没这一列时也要能被读成「读不到」，不许凭空归类。
    "workspace_kind": {
        "scratch": "临时工作树", "worktree": "git 工作树", "dir": "既有目录",
        "unknown": "无该读数",
    },
}


INDEX_HTML = r"""<!doctype html>
<html lang="zh" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark light">
<title>hermes board · agent CLI 执行看板</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='7' fill='%23161b22'/%3E%3Crect x='6' y='17' width='4' height='9' fill='%2358a6ff'/%3E%3Crect x='13' y='11' width='4' height='15' fill='%233fb950'/%3E%3Crect x='20' y='6' width='4' height='20' fill='%23d29922'/%3E%3C/svg%3E">
<style>
/* ── 令牌层 1：primitive（只有值，不带语义）──────────────────────── */
:root{
  --sp-1:4px; --sp-2:8px; --sp-3:12px; --sp-4:16px; --sp-5:24px; --sp-6:32px;
  --r-1:4px; --r-2:8px; --r-3:14px; --r-pill:999px;
  --fs-xs:11px; --fs-sm:12px; --fs-md:13px; --fs-lg:15px; --fs-xl:20px; --fs-2xl:26px;
  --mono:ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace;
  --g-0:#010409; --g-1:#0d1117; --g-2:#161b22; --g-3:#1c2128; --g-4:#21262d;
  --g-5:#30363d; --g-6:#484f58; --g-7:#6e7681; --g-8:#8b949e; --g-9:#c9d1d9; --g-10:#f0f6fc;
  --blue:#58a6ff; --green:#3fb950; --red:#f85149; --yellow:#d29922; --orange:#f0883e;
  --purple:#8b5cf6; --deep-red:#da3633; --brown:#b87a16;
  --row-h:34px;
}
/* ── 令牌层 2：semantic（组件只认这一层；换主题=换这一层）───────── */
:root,[data-theme=dark]{
  --canvas-inset:var(--g-0); --canvas:var(--g-1); --surface:var(--g-2);
  --surface-2:var(--g-3); --surface-hover:var(--g-4);
  --border:var(--g-5); --border-muted:var(--g-4);
  --fg:var(--g-9); --fg-muted:var(--g-8); --fg-subtle:var(--g-7); --fg-on-accent:var(--g-0);
  --accent:var(--blue); --accent-emphasis:#1f6feb;
  --status-ok:var(--green); --status-danger:var(--red); --status-warn:var(--yellow);
  --status-info:var(--blue); --status-neutral:var(--g-7);
  --shadow:0 8px 24px rgba(1,4,9,.6); --shadow-sm:0 1px 0 rgba(1,4,9,.4);
  --sc-queued:var(--g-7); --sc-running:var(--blue); --sc-awaiting:var(--yellow);
  --sc-success:var(--green); --sc-failed:var(--red); --sc-interrupted:var(--deep-red);
  --sc-timeout:var(--brown); --sc-quota:var(--purple); --sc-denied:var(--orange);
  --grid-line:var(--g-5); --hatch:rgba(139,148,158,.55);
}
[data-theme=light]{
  --canvas-inset:#f6f8fa; --canvas:#ffffff; --surface:#f6f8fa;
  --surface-2:#eaeef2; --surface-hover:#eaeef2;
  --border:#d0d7de; --border-muted:#d8dee4;
  --fg:#1f2328; --fg-muted:#59636e; --fg-subtle:#59636e; --fg-on-accent:#ffffff;
  --accent:#0969da; --accent-emphasis:#0550ae;
  --status-ok:#1a7f37; --status-danger:#cf222e; --status-warn:#9a6700;
  --status-info:#0969da; --status-neutral:#59636e;
  --shadow:0 8px 24px rgba(31,35,40,.12); --shadow-sm:0 1px 0 rgba(31,35,40,.08);
  --sc-queued:#59636e; --sc-running:#0969da; --sc-awaiting:#9a6700;
  --sc-success:#1a7f37; --sc-failed:#cf222e; --sc-interrupted:#a40e26;
  --sc-timeout:#7d4e00; --sc-quota:#6639ba; --sc-denied:#bc4c00;
  --grid-line:#d0d7de; --hatch:rgba(89,99,110,.5);
}
/* ── 令牌层 3：component ───────────────────────────────────────── */
:root,[data-theme=dark]{
  --chip-ok-bg:#12261e; --chip-danger-bg:#2d1214; --chip-warn-bg:#27200e;
  --chip-info-bg:#0c2138; --chip-neutral-bg:var(--g-4);
}
[data-theme=light]{
  --chip-ok-bg:#dafbe1; --chip-danger-bg:#ffebe9; --chip-warn-bg:#fff8c5;
  --chip-info-bg:#ddf4ff; --chip-neutral-bg:#eaeef2;
}

*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;background:var(--canvas);color:var(--fg);
  font:var(--fs-md)/1.55 var(--mono);-webkit-font-smoothing:antialiased}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:var(--r-1)}
button{font:inherit;color:inherit;background:none;border:none;cursor:pointer}
a{color:var(--accent);text-decoration:none}
h1,h2,h3,h4{margin:0;font-weight:600}
.sr{position:absolute;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;
  clip:rect(0 0 0 0);white-space:nowrap;border:0}

/* ── 顶栏 ─────────────────────────────────────────────────────── */
.topbar{position:sticky;top:0;z-index:20;background:var(--canvas);
  border-bottom:1px solid var(--border);backdrop-filter:blur(6px)}
.brandbar{display:flex;align-items:center;gap:var(--sp-4);
  padding:var(--sp-3) var(--sp-5);border-bottom:1px solid var(--border-muted);flex-wrap:wrap}
.brand{display:flex;align-items:baseline;gap:var(--sp-2)}
.brand h1{font-size:var(--fs-lg);letter-spacing:-.01em}
.brand h1 b{color:var(--accent);font-weight:700}
.tag{font-size:var(--fs-xs);color:var(--fg-muted);border:1px solid var(--border);
  border-radius:var(--r-pill);padding:1px 7px}
.spacer{flex:1 1 auto}
.iconbtn{display:inline-flex;align-items:center;gap:6px;padding:5px 10px;
  border:1px solid var(--border);border-radius:var(--r-2);background:var(--surface);
  color:var(--fg-muted);font-size:var(--fs-sm)}
.iconbtn:hover{background:var(--surface-hover);color:var(--fg)}
.iconbtn[aria-pressed=true]{border-color:var(--status-warn);color:var(--status-warn)}
.stamp{font-size:var(--fs-xs);color:var(--fg-subtle)}
.stamp b{color:var(--fg-muted);font-weight:400}

/* ── 分页签 ───────────────────────────────────────────────────── */
.tabs{display:flex;gap:var(--sp-1);padding:0 var(--sp-5);overflow-x:auto;
  border-bottom:1px solid var(--border-muted)}
.tab{padding:9px 14px;font-size:var(--fs-md);color:var(--fg-muted);white-space:nowrap;
  border-bottom:2px solid transparent;margin-bottom:-1px}
.tab:hover{color:var(--fg)}
.tab[aria-selected=true]{color:var(--fg);border-bottom-color:var(--accent);font-weight:600}
.tab .n{font-size:var(--fs-xs);color:var(--fg-subtle);margin-left:5px}

/* ── 筛选栏 ───────────────────────────────────────────────────── */
.filterbar{display:flex;flex-wrap:wrap;gap:var(--sp-2);align-items:center;
  padding:var(--sp-3) var(--sp-5);background:var(--canvas-inset);
  border-bottom:1px solid var(--border-muted)}
.filterbar label{font-size:var(--fs-xs);color:var(--fg-subtle);margin-right:-4px}
select,input[type=search],input[type=text]{background:var(--surface);color:var(--fg);
  border:1px solid var(--border);border-radius:var(--r-2);padding:5px 8px;
  font:var(--fs-sm) var(--mono);max-width:200px}
select:hover,input:hover{border-color:var(--g-6)}
.chipset{display:flex;gap:var(--sp-1);align-items:center}
.chipset .lbl{font-size:var(--fs-xs);color:var(--fs-xs);color:var(--fg-subtle)}
.chip{padding:4px 10px;border:1px solid var(--border);border-radius:var(--r-pill);
  background:var(--surface);color:var(--fg-muted);font-size:var(--fs-sm)}
.chip:hover{background:var(--surface-hover);color:var(--fg)}
.chip[aria-pressed=true]{background:var(--accent-emphasis);border-color:var(--accent-emphasis);
  color:var(--fg-on-accent);font-weight:600}
.applied{display:flex;flex-wrap:wrap;gap:var(--sp-1)}
.applied .f{display:inline-flex;align-items:center;gap:5px;font-size:var(--fs-xs);
  background:var(--chip-info-bg);border:1px solid var(--border);border-radius:var(--r-pill);
  padding:2px 4px 2px 9px;color:var(--fg)}
.applied .f button{color:var(--fg-muted);padding:0 4px;border-radius:var(--r-pill);font-size:var(--fs-sm);line-height:1}
.applied .f button:hover{color:var(--status-danger);background:var(--surface-hover)}
.clearall{font-size:var(--fs-xs);color:var(--accent);padding:2px 6px}

/* ── 主体 ─────────────────────────────────────────────────────── */
main{padding:var(--sp-5);max-width:1400px;margin:0 auto}
section{margin-bottom:var(--sp-6)}
.sec-head{display:flex;align-items:baseline;gap:var(--sp-3);margin-bottom:var(--sp-3)}
.sec-head h2{font-size:var(--fs-sm);letter-spacing:.08em;text-transform:uppercase;
  color:var(--fg-muted)}
.sec-head .hint{font-size:var(--fs-xs);color:var(--fg-subtle)}
.grid{display:grid;gap:var(--sp-3)}
.kpi-grid{grid-template-columns:repeat(auto-fit,minmax(168px,1fr))}
.two-col{grid-template-columns:repeat(auto-fit,minmax(340px,1fr))}

.card{background:var(--surface);border:1px solid var(--border);border-radius:var(--r-3);
  padding:var(--sp-4);box-shadow:var(--shadow-sm)}
.kpi .v{font-size:var(--fs-2xl);font-weight:700;letter-spacing:-.02em;line-height:1.1}
.kpi .l{font-size:var(--fs-sm);color:var(--fg-muted);margin-top:2px}
.kpi .s{font-size:var(--fs-xs);color:var(--fg-subtle);margin-top:var(--sp-1)}
.kpi.ok .v{color:var(--status-ok)} .kpi.bad .v{color:var(--status-danger)}
.kpi.warn .v{color:var(--status-warn)} .kpi.info .v{color:var(--accent)}

/* 可信度条：FC-31 裁定 B 的界面形态——失败率不许单独被读走 */
.basis{display:flex;flex-wrap:wrap;gap:var(--sp-3);align-items:center;
  border:1px solid var(--border);border-left:3px solid var(--status-warn);
  background:var(--surface);border-radius:var(--r-2);padding:var(--sp-3) var(--sp-4);
  font-size:var(--fs-sm);margin-bottom:var(--sp-4)}
.basis.clean{border-left-color:var(--status-ok)}
.basis b{font-weight:700}
.basis .danger{color:var(--status-danger)}
.basis .muted{color:var(--fg-muted)}

/* ── 九态分布 ─────────────────────────────────────────────────── */
.sbar{display:flex;height:30px;border-radius:var(--r-2);overflow:hidden;
  border:1px solid var(--border);background:var(--surface-2)}
.sbar>a{display:flex;align-items:center;justify-content:center;gap:4px;
  font-size:var(--fs-xs);font-weight:700;color:var(--fg-on-accent);min-width:0;
  overflow:hidden;text-decoration:none}
[data-theme=dark] .sbar>a{color:#0d1117}
.sbar .txt{color:var(--fg);font-weight:400}
.sbar a[data-st=quota_limited]{background-image:repeating-linear-gradient(45deg,
  transparent 0 5px,var(--hatch) 5px 7px)}
.sbar a[data-st=queued]{background-image:repeating-linear-gradient(90deg,
  transparent 0 3px,var(--hatch) 3px 5px)}
.sbar a[data-st=running]{position:relative}
.legend{display:flex;flex-wrap:wrap;gap:var(--sp-2) var(--sp-4);margin-top:var(--sp-3);
  font-size:var(--fs-sm)}
.legend button{display:inline-flex;align-items:center;gap:6px;color:var(--fg-muted);
  padding:2px 6px;border-radius:var(--r-pill)}
.legend button:hover{background:var(--surface-hover);color:var(--fg)}
.legend i{width:10px;height:10px;border-radius:2px;flex:none}
.legend i.quota_limited,.legend i.queued{border:1px solid var(--border)}

/* ── 状态 chip：图标 + 文字 + 底色三通道（WCAG 1.4.1）──────────── */
.st{display:inline-flex;align-items:center;gap:5px;padding:1px 8px 1px 6px;
  border-radius:var(--r-pill);font-size:var(--fs-sm);border:1px solid var(--border);
  white-space:nowrap}
.st .ic{font-size:var(--fs-xs);width:1em;text-align:center;flex:none}
.st-success{background:var(--chip-ok-bg);color:var(--status-ok);border-color:transparent}
.st-failed,.st-denied{background:var(--chip-danger-bg);color:var(--status-danger);border-color:transparent}
.st-timeout,.st-quota_limited{background:var(--chip-warn-bg);color:var(--status-warn);border-color:transparent}
.st-interrupted{background:var(--chip-danger-bg);color:var(--status-danger);border-color:transparent}
.st-running{background:var(--chip-info-bg);color:var(--accent);border-color:transparent}
.st-awaiting_human{background:var(--chip-warn-bg);color:var(--status-warn);border-color:transparent}
.st-queued{background:var(--chip-neutral-bg);color:var(--fg-muted)}
.pill{display:inline-block;padding:1px 8px;border-radius:var(--r-pill);font-size:var(--fs-xs);
  border:1px solid var(--border);background:var(--surface-2);color:var(--fg-muted)}
.pill.hi{color:var(--status-danger);border-color:transparent;background:var(--chip-danger-bg)}
.pill.md{color:var(--status-warn);border-color:transparent;background:var(--chip-warn-bg)}
.pill.done{color:var(--status-ok);border-color:transparent;background:var(--chip-ok-bg)}

/* ── 表格 ─────────────────────────────────────────────────────── */
.tablewrap{border:1px solid var(--border);border-radius:var(--r-3);overflow:auto;
  background:var(--surface);max-height:560px}
.tablewrap.short{max-height:320px}
table{width:100%;border-collapse:separate;border-spacing:0;font-size:var(--fs-md)}
thead th{position:sticky;top:0;z-index:2;background:var(--surface-2);color:var(--fg-muted);
  font-weight:600;font-size:var(--fs-sm);text-align:left;white-space:nowrap;
  padding:0;border-bottom:1px solid var(--border)}
thead th button{display:block;width:100%;text-align:left;padding:7px 10px;color:inherit}
thead th button:hover{color:var(--fg)}
thead th .arrow{opacity:.35;margin-left:4px;font-size:var(--fs-xs)}
thead th[aria-sort] .arrow{opacity:1;color:var(--accent)}
tbody td{padding:0 10px;height:var(--row-h);border-bottom:1px solid var(--border-muted);
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:360px;vertical-align:middle}
tbody tr:last-child td{border-bottom:none}
tbody tr[data-task-id],tbody tr[data-sess-key],tbody tr[data-board-card]{cursor:pointer}
tbody tr:hover td{background:var(--surface-hover)}
tbody tr.is-open td{background:var(--surface-2)}
td.num{text-align:right;font-variant-numeric:tabular-nums}
.clamp2{white-space:normal;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;
  max-width:420px;line-height:1.35;height:auto}
.copy{display:inline-flex;align-items:center;gap:4px;color:var(--accent);
  border-radius:var(--r-1);padding:1px 4px;font-size:var(--fs-sm);max-width:100%;overflow:hidden}
.copy:hover{background:var(--surface-2)}
.copy.copied{color:var(--status-ok)}
.dim{color:var(--fg-muted)} .bad{color:var(--status-danger)} .ok{color:var(--status-ok)}
.warn{color:var(--status-warn)} .acc{color:var(--accent)}
.pager{display:flex;flex-wrap:wrap;gap:var(--sp-3);align-items:center;justify-content:
  flex-end;padding:var(--sp-2) var(--sp-3);font-size:var(--fs-sm);color:var(--fg-muted)}
.pager button{padding:3px 9px;border:1px solid var(--border);border-radius:var(--r-2);
  background:var(--surface);color:var(--fg-muted)}
.pager button:disabled{opacity:.4;cursor:not-allowed}
.pager button:not(:disabled):hover{background:var(--surface-hover);color:var(--fg)}

/* ── 图 ───────────────────────────────────────────────────────── */
.chart{background:var(--surface);border:1px solid var(--border);border-radius:var(--r-3);
  padding:var(--sp-3);overflow:hidden}
.chart svg{display:block;width:100%;height:auto;overflow:visible}
.axis{stroke:var(--grid-line);stroke-width:1}
.grid{stroke:var(--grid-line);stroke-width:1;stroke-dasharray:2 3;opacity:.7}
.ticklbl{fill:var(--fg-subtle);font:var(--fs-xs) var(--mono)}
.hit{fill:transparent}
.hit:hover+.barhl,.barhl{opacity:0}
.hit:hover~.barhl{opacity:1}
.barhl{stroke:var(--fg);stroke-width:1;fill:none;opacity:0;pointer-events:none}
.spark{width:70px;height:22px;vertical-align:middle}

/* ── 统筹卡 ───────────────────────────────────────────────────── */
.board{border:1px solid var(--border);border-radius:var(--r-3);background:var(--surface);
  margin-bottom:var(--sp-4);overflow:hidden}
.board>header{display:flex;flex-wrap:wrap;gap:var(--sp-3);align-items:baseline;
  padding:var(--sp-3) var(--sp-4);border-bottom:1px solid var(--border-muted);
  background:var(--surface-2)}
.board>header h3{font-size:var(--fs-md)}
.board>header .path{font-size:var(--fs-xs);color:var(--fg-subtle)}
.orch{padding:var(--sp-3) var(--sp-4);border-bottom:1px solid var(--border-muted)}
.orch .ttl{display:flex;flex-wrap:wrap;gap:var(--sp-2);align-items:center;font-size:var(--fs-sm)}
.cards{display:grid;gap:var(--sp-2);padding:var(--sp-3) var(--sp-4)}
.kcard{border:1px solid var(--border-muted);border-radius:var(--r-2);padding:var(--sp-2) var(--sp-3);
  background:var(--canvas);display:grid;
  grid-template-columns:minmax(0,1fr) 180px;gap:var(--sp-3);align-items:center}
.kcard:hover{border-color:var(--g-6)}
.kcard .who{display:flex;flex-wrap:wrap;gap:var(--sp-2);align-items:center;
  font-size:var(--fs-sm);min-width:0}
.kcard .t{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--fg)}
.kcard .meta{font-size:var(--fs-xs);color:var(--fg-subtle);white-space:nowrap}
/* 预算条只画 attempt；总龄在下面弱一层——两张时钟永不并列（FC-36） */
.budget{display:grid;gap:3px;min-width:0}
.budget .bar{position:relative;height:8px;border-radius:var(--r-pill);
  background:var(--surface-2);border:1px solid var(--border);overflow:hidden}
.budget .fill{position:absolute;left:0;top:0;bottom:0;background:var(--accent)}
.budget .fill.near{background:var(--status-warn)}
.budget .fill.over{background:var(--status-danger)}
.budget .mark{position:absolute;top:-1px;bottom:-1px;width:2px;background:var(--fg-on-accent);opacity:.5}
.budget .cap{display:flex;justify-content:space-between;font-size:var(--fs-xs);color:var(--fg-muted)}
.budget .total{font-size:var(--fs-xs);color:var(--fg-subtle)}
.flags{display:flex;gap:var(--sp-1);flex-wrap:wrap}

/* ── 抽屉 ─────────────────────────────────────────────────────── */
.scrim{position:fixed;inset:0;background:rgba(1,4,9,.55);opacity:0;pointer-events:none;
  transition:opacity .18s;z-index:30}
.scrim.on{opacity:1;pointer-events:auto}
.drawer{position:fixed;top:0;right:0;width:min(680px,100%);height:100%;z-index:31;
  background:var(--canvas);border-left:1px solid var(--border);box-shadow:var(--shadow);
  transform:translateX(101%);transition:transform .2s;display:flex;flex-direction:column}
.drawer.open{transform:none}
.drawer>header{padding:var(--sp-4);border-bottom:1px solid var(--border)}
.drawer>header .row{display:flex;gap:var(--sp-3);align-items:center}
.drawer h3{font-size:var(--fs-lg);word-break:break-all}
.drawer .body{padding:var(--sp-4);overflow:auto;flex:1}
.dtabs{display:flex;gap:var(--sp-1);padding:0 var(--sp-4);border-bottom:1px solid var(--border)}
.dtabs .tab{padding:7px 12px}
dl.facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));
  gap:var(--sp-2) var(--sp-4);margin:0 0 var(--sp-4)}
dl.facts>div{border-bottom:1px solid var(--border-muted);padding-bottom:var(--sp-1)}
dl.facts dt{font-size:var(--fs-xs);color:var(--fg-subtle)}
dl.facts dd{margin:1px 0 0;font-size:var(--fs-md)}
.tl{display:flex;flex-wrap:wrap;gap:2px;margin-bottom:var(--sp-4)}
.tl i{width:9px;height:18px;border-radius:2px;background:var(--surface-2)}
.tl i.e{background:var(--status-danger)} .tl i.m{background:var(--accent)}
.empty{border:1px dashed var(--border);border-radius:var(--r-3);padding:var(--sp-5);
  text-align:center;color:var(--fg-muted);font-size:var(--fs-sm);background:var(--surface)}
.empty h4{font-size:var(--fs-md);color:var(--fg);margin-bottom:var(--sp-2)}
.err{border:1px solid var(--status-danger);border-left-width:3px;border-radius:var(--r-2);
  background:var(--chip-danger-bg);color:var(--fg);padding:var(--sp-3) var(--sp-4);
  margin-bottom:var(--sp-4);font-size:var(--fs-sm)}
.skel{height:10px;border-radius:var(--r-2);background:var(--surface-2);margin:9px 0}
.tip{position:fixed;z-index:40;pointer-events:none;opacity:0;transition:opacity .12s;
  background:var(--g-0);color:var(--g-10);border:1px solid var(--border);
  border-radius:var(--r-2);padding:6px 9px;font-size:var(--fs-sm);max-width:340px;
  white-space:pre-wrap;box-shadow:var(--shadow)}
[data-theme=light] .tip{background:#1f2328;color:#fff}
.tip.on{opacity:1}
.toast{position:fixed;bottom:var(--sp-5);left:50%;transform:translateX(-50%);z-index:50;
  background:var(--surface);border:1px solid var(--border);border-radius:var(--r-pill);
  padding:6px 14px;font-size:var(--fs-sm);box-shadow:var(--shadow);opacity:0;
  transition:opacity .2s;pointer-events:none}
.toast.on{opacity:1}

@media (prefers-reduced-motion:no-preference){
  .sbar a[data-st=running]{background-image:repeating-linear-gradient(115deg,
    transparent 0 8px,rgba(255,255,255,.16) 8px 16px);animation:slide 1.2s linear infinite}
  @keyframes slide{from{background-position:0 0}to{background-position:32px 0}}
  .tab,.chip,.st,tbody tr td{transition:background .12s,color .12s,border-color .12s}
}
@media (max-width:960px){
  .kcard{grid-template-columns:minmax(0,1fr)}
  main{padding:var(--sp-4)} .topbar .brandbar,.tabs,.filterbar{padding-left:var(--sp-4);padding-right:var(--sp-4)}
  .drawer{width:100%}
}
</style>
</head>
<body>
<div class="topbar">
  <div class="brandbar">
    <div class="brand">
      <h1><b>hermes</b> board</h1>
      <span class="tag">agent CLI 会话与任务执行看板</span>
      <span class="tag">只读</span>
    </div>
    <div class="spacer"></div>
    <span class="stamp" id="stamp">载入中…</span>
    <button class="iconbtn" id="btnPause" aria-pressed="false"
      title="暂停/恢复 30s 自动刷新">⏸ 暂停</button>
    <button class="iconbtn" id="btnTheme" title="切换暗/亮主题">◐ 主题</button>
    <button class="iconbtn" id="btnReload" title="立即重新取数">⟳ 刷新</button>
  </div>
  <nav class="tabs" role="tablist" id="tabs" aria-label="看板分区">
    <button class="tab" role="tab" data-tab="overview">概览</button>
    <button class="tab" role="tab" data-tab="kanban">统筹卡<span class="n" id="nKanban"></span></button>
    <button class="tab" role="tab" data-tab="tasks">任务<span class="n" id="nTasks"></span></button>
    <button class="tab" role="tab" data-tab="sessions">会话</button>
    <button class="tab" role="tab" data-tab="anomalies">异常</button>
    <button class="tab" role="tab" data-tab="insights">归因与经验</button>
  </nav>
  <div class="filterbar">
    <div class="chipset" role="group" aria-label="时间窗快捷预设">
      <span class="lbl">时间窗</span>
      <button class="chip" data-range="24h">24h</button>
      <button class="chip" data-range="7d">7d</button>
      <button class="chip" data-range="14d">14d</button>
      <button class="chip" data-range="30d">30d</button>
      <button class="chip" data-range="">全部</button>
    </div>
    <select id="fCli" title="按 CLI 筛选"><option value="">全部 CLI</option></select>
    <select id="fStatus" title="按九态筛选"><option value="">全部状态</option></select>
    <select id="fModel" title="按模型筛选"><option value="">全部模型</option></select>
    <select id="fTool" title="按工具筛选"><option value="">全部工具</option></select>
    <select id="fTaskType" title="按任务类型筛选"><option value="">全部类型</option></select>
    <select id="fPromptProfile" title="按 prompt profile 筛选"><option value="">全部 profile</option></select>
    <input id="fProject" type="search" placeholder="项目 含…" aria-label="项目关键字">
    <input id="fSince" type="text" placeholder="since 2026-11-01" aria-label="起始时间">
    <input id="fUntil" type="text" placeholder="until 2026-11-30" aria-label="结束时间">
    <div class="applied" id="applied"></div>
    <button class="clearall" id="btnClear">清除全部</button>
  </div>
  <div class="sr" role="status" aria-live="polite" id="live"></div>
</div>

<main id="main">
  <div id="banner"></div>

  <div data-panel="overview">
    <section><div class="kpi grid kpi-grid" id="kpis"></div></section>
    <div id="basis"></div>
    <section>
      <div class="sec-head"><h2>九态分布</h2>
        <span class="hint">点色段即按该状态筛选；条纹/斜纹段是纹理通道，不靠颜色也能分辨</span></div>
      <div id="states"></div>
    </section>
    <section>
      <div class="sec-head"><h2>每日趋势</h2>
        <span class="hint">与 KPI 同一套筛选口径；虚线网格 + hover 取值</span></div>
      <div class="chart" id="trend"></div>
    </section>
    <section>
      <div class="sec-head"><h2>失败分类趋势</h2>
        <span class="hint">error_type × 天，按七类问题域着色</span></div>
      <div class="chart" id="ftrend"></div>
    </section>
    <section>
      <div class="sec-head"><h2>需要先看的东西</h2>
        <span class="hint">结论→风险→明细：这里只放最高优先级的 3 条</span></div>
      <div id="headlines"></div>
    </section>
  </div>

  <div data-panel="kanban" hidden>
    <section>
      <div class="sec-head"><h2>统筹卡分派与执行进度</h2>
        <span class="hint">读 hermes 看板库（todo/ready/running/blocked/done/archived），
          与上面九态互不并入</span></div>
      <div class="filterbar" style="background:none;border:none;padding:0 0 var(--sp-3)">
        <select id="kBoard" aria-label="选择看板"><option value="">全部看板</option></select>
        <select id="kHours" aria-label="时间窗">
          <option value="0">全部时间</option><option value="6">近 6 小时</option>
          <option value="24">近 24 小时</option><option value="72">近 72 小时</option>
        </select>
        <span class="stamp" id="kNote"></span>
      </div>
      <div id="kanban"></div>
    </section>
  </div>

  <div data-panel="tasks" hidden>
    <section>
      <div class="sec-head"><h2>任务</h2>
        <span class="hint">表头可点排序 · 点行看四链证据（工具/模型/事件/事实）· 链接可直接分享</span></div>
      <div id="tasks"></div>
    </section>
  </div>

  <div data-panel="sessions" hidden>
    <section>
      <div class="sec-head"><h2>会话</h2><span class="hint">点行看该会话的任务序列</span></div>
      <div id="sessions"></div>
    </section>
  </div>

  <div data-panel="anomalies" hidden>
    <section>
      <div class="sec-head"><h2>异常模式（七类）</h2>
        <span class="hint">每类都跟着筛选口径走；空类不占位</span></div>
      <div id="anomalies"></div>
    </section>
  </div>

  <div data-panel="insights" hidden>
    <section>
      <div class="sec-head"><h2>问题归因（七类问题域）</h2>
        <span class="hint">细类回答「什么坏了」，域回答「该找谁修」</span></div>
      <div id="issues"></div>
    </section>
    <section>
      <div class="sec-head"><h2>经验沉淀</h2></div>
      <div id="lessons"></div>
    </section>
    <section>
      <div class="sec-head"><h2>策略效果对照</h2>
        <span class="hint">按 (任务类型 × 模型 × profile) 的终态成功率；样本不足的组已被丢掉</span></div>
      <div id="strategy"></div>
    </section>
    <section>
      <div class="sec-head"><h2>失败 TopN / 工具画像</h2></div>
      <div class="grid two-col" id="usage"></div>
    </section>
  </div>
</main>

<div class="scrim" id="scrim"></div>
<aside class="drawer" id="drawer" role="dialog" aria-modal="true" aria-labelledby="drawerTitle"
  aria-hidden="true">
  <header>
    <div class="row">
      <h3 id="drawerTitle">任务证据</h3>
      <div class="spacer"></div>
      <button class="iconbtn" id="drawerShare" title="复制这条证据的分享链接">⌁ 复制链接</button>
      <button class="iconbtn" id="drawerClose" title="关闭（Esc）">✕ 关闭</button>
    </div>
    <div id="drawerHead"></div>
  </header>
  <div class="dtabs" role="tablist" id="dtabs">
    <button class="tab" role="tab" data-dtab="facts">事实</button>
    <button class="tab" role="tab" data-dtab="tools">工具链路</button>
    <button class="tab" role="tab" data-dtab="models">模型调用</button>
    <button class="tab" role="tab" data-dtab="events">事件证据链</button>
  </div>
  <div class="body" id="drawerBody"></div>
</aside>
<div class="tip" id="tip"></div>
<div class="toast" id="toast"></div>

<script>
"use strict";
const $=s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)];
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));

/* ── 口径注释：九态标签/颜色来自后端下发的 LABELS（errors.py 单一真源），
      这里只补「图标 + 纹理」两条非颜色通道，不复制第二份中文映射。 ── */
const ST_ICON={queued:'◌',running:'▶',awaiting_human:'✋',success:'✓',failed:'✕',
  interrupted:'⊘',timeout:'⏱',quota_limited:'▨',denied:'⛔'};
const ST_VAR={queued:'--sc-queued',running:'--sc-running',awaiting_human:'--sc-awaiting',
  success:'--sc-success',failed:'--sc-failed',interrupted:'--sc-interrupted',
  timeout:'--sc-timeout',quota_limited:'--sc-quota',denied:'--sc-denied'};
const ST_ORDER=['queued','running','awaiting_human','success','failed','interrupted',
  'timeout','quota_limited','denied'];
const TERMINAL=new Set(['success','failed','interrupted','timeout','quota_limited','denied']);
const CAT_VAR={model:'--sc-quota',tool:'--sc-running',session:'--sc-awaiting',
  orchestration:'--sc-denied',environment:'--sc-queued',security:'--sc-failed',resource:'--sc-timeout'};
let L={status:{},kind:{},board_status:{},category:{}};

/* ── 全局状态：筛选进 URL query，分区/详情进 hash（可分享、可前进后退） ── */
const FMAP=[['fCli','cli'],['fStatus','status'],['fModel','model'],['fTool','tool'],
  ['fTaskType','task_type'],['fPromptProfile','prompt_profile'],['fProject','project'],
  ['fSince','since'],['fUntil','until']];
const FLABEL={cli:'CLI',status:'状态',model:'模型',tool:'工具',task_type:'类型',
  prompt_profile:'profile',project:'项目',since:'起',until:'止'};
const S={tab:'overview',paused:false,loading:false,summary:null,tasks:[],kanban:null,
  sort:{},page:{},pageSize:50,err:null,drawerTab:'facts',lastTask:null,seq:0};
const PAGES=[25,50,100,200,500];

/* ── 取值/格式化 ─────────────────────────────────────────────── */
function filters(){const o={};for(const [id,k] of FMAP){const v=$('#'+id).value.trim();
  if(v)o[k]=v;}return o;}
function writeURL(){const p=new URLSearchParams();
  const f=filters();for(const k in f)p.set(k,f[k]);
  if(S.tab!=='overview')p.set('tab',S.tab);
  const q=p.toString();
  const hash=location.hash.startsWith('#/task/')?location.hash:'';
  history.replaceState(null,'', (q?'?'+q:'')+hash+(q||hash?'':''));}
function readURL(){const p=new URLSearchParams(location.search);
  for(const [id,k] of FMAP)if(p.has(k))$('#'+id).value=p.get(k);
  if(p.get('tab'))S.tab=p.get('tab');}
function iso(d){const p=n=>String(n).padStart(2,'0');
  return d.getFullYear()+'-'+p(d.getMonth()+1)+'-'+p(d.getDate())+
    'T'+p(d.getHours())+':'+p(d.getMinutes())+':'+p(d.getSeconds());}
function setRange(key){
  if(!key){$('#fSince').value='';$('#fUntil').value='';}
  else{const days={'24h':1,'7d':7,'14d':14,'30d':30}[key];
    const to=new Date(), from=new Date(to.getTime()-days*864e5);
    $('#fSince').value=iso(from).slice(0,10);$('#fUntil').value='';}
  syncRangeChips();}
function syncRangeChips(){
  $$('.chipset .chip').forEach(b=>b.setAttribute('aria-pressed',
    String(b.dataset.range===''+($('#fSince').value?b.dataset.range:'')&&
      (!$('#fSince').value)===(b.dataset.range===''))));}
function num(n){if(n==null||n==='')return '';return Number(n).toLocaleString('en-US');}
function pct(x){return x==null?'-':(100*x).toFixed(1)+'%';}
function ms(t){if(t==null||t==='')return '';const n=Number(t);
  if(n<1000)return n+'ms';if(n<6e4)return (n/1000).toFixed(1)+'s';
  if(n<36e5)return (n/6e4).toFixed(1)+'min';return (n/36e5).toFixed(1)+'h';}
function secs(s){if(s==null)return '-';
  return (s>=3600?(s/3600).toFixed(1)+'h':s>=60?(s/60).toFixed(0)+'min':s+'s');}
function dayTs(s){if(!s)return '';const t=String(s);
  return t.length>=16?t.slice(5,16).replace('T',' '):t.slice(5);}
function epochTs(n){if(!n)return '';const d=new Date(Number(n)*1000),p=x=>String(x).padStart(2,'0');
  return (d.getMonth()+1)+'-'+p(d.getDate())+' '+p(d.getHours())+':'+p(d.getMinutes());}
function label(kind,v){return (L[kind]&&L[kind][v])||v||'';}
function lastSeg(p){const s=String(p||'');return s?s.split('/').filter(Boolean).pop()||s:s;}

/* ── 小控件 ──────────────────────────────────────────────────── */
function stChip(s){if(!s)return '';const v=`var(${ST_VAR[s]||'--status-neutral'})`;
  return `<span class="st st-${esc(s)}"><span class="ic" style="color:${v}" aria-hidden="true">${ST_ICON[s]||'●'}</span>${esc(label('status',s))}</span>`;}
function boardChip(s){const k=L.board_status[s]?'bs-'+s:'bs-x';
  return `<span class="pill ${s==='done'?'done':(s==='blocked'?'hi':'')}">${esc(label('board_status',s)||s)}</span>`;}
function copyBtn(text,short){return `<button class="copy" data-copy="${esc(text)}" title="复制完整值 ${esc(text)}">${esc(short||String(text).slice(0,8)+'…')}</button>`;}
function toast(msg){const t=$('#toast');t.textContent=msg;t.classList.add('on');
  clearTimeout(toast._t);toast._t=setTimeout(()=>t.classList.remove('on'),1400);}

/* ── 通用表格：排序 + 分页 + 粘性表头 ─────────────────────────── */
const T={
  tasks:{rows:()=>S.tasks,pageSize:S.pageSize,
    cols:[
      {k:'cli',l:'CLI',v:r=>r.cli},
      {k:'started_at',l:'开始',v:r=>dayTs(r.started_at)},
      {k:'seq',l:'#',cls:'num',v:r=>r.seq},
      {k:'instruction_head',l:'指令',cls:'clamp2',v:r=>r.instruction_head||''},
      {k:'task_type',l:'类型',v:r=>r.task_type||''},
      {k:'model',l:'模型',v:r=>r.model||''},
      {k:'status',l:'状态',v:r=>stChip(r.status),s:r=>r.status},
      {k:'error_type',l:'失败归因',v:r=>r.error_type?
        `<span title="${esc(r.error_type)}">${esc(label('kind',r.error_type))}</span>`:''},
      {k:'status_reason',l:'依据',v:r=>basisCell(r)},
      {k:'duration_ms',l:'耗时',cls:'num',v:r=>ms(r.duration_ms),s:r=>+r.duration_ms||0},
      {k:'tool_count',l:'工具',cls:'num',v:r=>r.tool_count||0},
      {k:'model_count',l:'模型调用',cls:'num',v:r=>r.model_count||0}],
    row:r=>`data-task-id="${esc(r.task_id)}"`,
    key:r=>r.task_id},
  sessions:{rows:()=>(S.summary&&S.summary.sessions_recent)||[],pageSize:25,
    cols:[
      {k:'session_key',l:'会话',v:r=>copyBtn(r.session_key,lastSeg(r.session_key)||String(r.session_key).slice(0,14)+'…')},
      {k:'cli',l:'CLI',v:r=>r.cli},
      {k:'project',l:'项目',v:r=>lastSeg(r.project)},
      {k:'model',l:'模型',v:r=>r.model||''},
      {k:'started_at',l:'开始',v:r=>dayTs(r.started_at)},
      {k:'ended_at',l:'结束',v:r=>dayTs(r.ended_at)},
      {k:'message_count',l:'消息',cls:'num',v:r=>num(r.message_count)},
      {k:'tool_call_count',l:'工具',cls:'num',v:r=>num(r.tool_call_count)},
      {k:'status',l:'状态',v:r=>stChip(r.status)}],
    row:r=>`data-sess-key="${esc(r.session_key)}"`,key:r=>r.session_key},
  issues:{rows:()=>(S.summary&&S.summary.issues)||[],pageSize:25,
    cols:[
      {k:'category',l:'问题域',v:r=>`<span class="pill">${esc(label('category',r.category)||r.category)}</span>`},
      {k:'priority',l:'优先级',v:r=>`<span class="pill ${r.priority==='high'?'hi':(r.priority==='medium'?'md':'')}">${esc(r.priority)}</span>`},
      {k:'title',l:'问题',cls:'clamp2',v:r=>r.title},
      {k:'occurrences',l:'次数',cls:'num',v:r=>num(r.occurrences)},
      {k:'suggestion',l:'建议',cls:'clamp2',v:r=>r.suggestion||''}],
    key:r=>r.title},
  lessons:{rows:()=>mergeLessens(),pageSize:25,
    cols:[
      {k:'kind',l:'类型',v:r=>r.kind},
      {k:'pattern',l:'模式',cls:'clamp2',v:r=>r.pattern},
      {k:'recommended_cli',l:'推荐 CLI',v:r=>r.recommended_cli||''},
      {k:'recommended_model',l:'推荐模型',v:r=>r.recommended_model||''},
      {k:'confidence',l:'置信',cls:'num',v:r=>r.confidence==null?'':Number(r.confidence).toFixed(2),s:r=>+r.confidence||0},
      {k:'status',l:'状态',v:r=>r.status||''}],
    key:r=>r.kind+'|'+r.pattern},
  strategy:{rows:()=>(S.summary&&S.summary.strategy)||[],pageSize:25,
    cols:[
      {k:'task_type',l:'类型',v:r=>r.task_type||''},
      {k:'model',l:'模型',v:r=>r.model||''},
      {k:'prompt_profile',l:'profile',v:r=>r.prompt_profile||''},
      {k:'terminal',l:'终态样本',cls:'num',v:r=>num(r.terminal)},
      {k:'success_rate',l:'成功率',cls:'num',v:r=>pctBar(r.success_rate,r.terminal)},
      {k:'failure',l:'失败',cls:'num',v:r=>`<span class="${r.failure?'bad':'dim'}">${num(r.failure)}</span>`},
      {k:'avg_duration_ms',l:'均耗时',cls:'num',v:r=>ms(r.avg_duration_ms)},
      {k:'tool_calls',l:'工具',cls:'num',v:r=>num(r.tool_calls)},
      {k:'model_calls',l:'模型调用',cls:'num',v:r=>num(r.model_calls)}],
    key:r=>[r.task_type,r.model,r.prompt_profile].join('|')},
  failtop:{rows:()=>(S.summary&&S.summary.kpi&&S.summary.kpi.failure_top)||[],pageSize:10,
    cols:[{k:'error_type',l:'归因',v:r=>label('kind',r.error_type)||r.error_type||'(未归类)'},
          {k:'n',l:'次数',cls:'num',v:r=>num(r.n)}],key:r=>r.error_type},
  tooltop:{rows:()=>(S.summary&&S.summary.kpi&&S.summary.kpi.tool_fail_rate)||[],pageSize:10,
    cols:[{k:'tool_name',l:'工具',v:r=>r.tool_name},
          {k:'n',l:'调用',cls:'num',v:r=>num(r.n)},
          {k:'errs',l:'出错',cls:'num',v:r=>`<span class="${r.errs?'bad':'dim'}">${num(r.errs)}</span>`},
          {k:'fail_rate',l:'失败率',cls:'num',v:r=>pct(r.fail_rate)}],key:r=>r.tool_name},
};
function mergeLessens(){const s=S.summary;if(!s)return [];const out=[],seen=new Set();
  for(const x of [...(s.lessons_recent||[]),...(s.lessons||[])]){
    const k=x.kind+'|'+x.pattern;if(!seen.has(k)){seen.add(k);out.push(x);}}return out;}
function basisCell(r){if(!TERMINAL.has(r.status)||r.status==='success')return '';
  const reason=String(r.status_reason||'').trim(), err=String(r.error_type||'').trim();
  if(reason||err)return `<span class="dim" title="${esc(reason||err)}">${esc((reason||err).slice(0,40))}</span>`;
  return '<span class="pill hi">无依据</span>';}
function pctBar(x,n){if(x==null||!n)return '<span class="dim">-</span>';
  const w=Math.max(0,Math.min(100,x*100)),c=x>=.9?'ok':(x>=.7?'warn':'bad');
  return `<span style="display:inline-flex;gap:6px;align-items:center;justify-content:flex-end">
    <span class="spark" style="width:56px;height:8px;background:var(--surface-2);border-radius:9px;overflow:hidden;display:inline-block">
      <span style="display:block;height:100%;width:${w}%;background:var(--status-${x>=.9?'ok':(x>=.7?'warn':'danger')})"></span></span>
    <span class="${c}">${pct(x)}</span></span>`;}
function sortVal(col,r){return col.s?col.s(r):(r[col.k]==null?'':r[col.k]);}
function cmp(a,b){if(typeof a==='number'&&typeof b==='number')return a-b;
  return String(a).localeCompare(String(b),'zh-CN',{numeric:true});}
function table(id,title){
  const cfg=T[id],st=S.sort[id]||{k:null,dir:1},pg=S.page[id]||1;
  let rows=[...(cfg.rows()||[])];
  const col=cfg.cols.find(c=>c.k===st.k);
  if(col&&st.k)rows.sort((a,b)=>st.dir*cmp(sortVal(col,a),sortVal(col,b)));
  const size=cfg.pageSize||S.pageSize, pages=Math.max(1,Math.ceil(rows.length/size));
  const cur=Math.min(pg,pages);
  const slice=rows.slice((cur-1)*size,cur*size);
  const head=cfg.cols.map(c=>{const on=st.k===c.k;
    return `<th ${on?`aria-sort="${st.dir>0?'ascending':'descending'}"`:''}>
      <button data-sort="${c.k}" data-tid="${id}" title="按${c.l}排序">${esc(c.l)}
      <span class="arrow">${on?(st.dir>0?'▲':'▼'):'⇅'}</span></button></th>`;}).join('');
  const body=slice.length?slice.map(r=>`<tr ${cfg.row?cfg.row(r):''}>${
      cfg.cols.map(c=>`<td class="${c.cls||''}">${c.v(r)}</td>`).join('')}</tr>`).join('')
    :`<tr><td colspan="${cfg.cols.length}"><div class="empty" style="border:none;background:none">
        ${esc(title||'该窗口没有数据')}<div class="dim" style="margin-top:6px">
        放宽时间窗或清除筛选试试</div></div></td></tr>`;
  const pager=rows.length>size?`<div class="pager">
      <span>${(cur-1)*size+1}–${Math.min(cur*size,rows.length)} / 共 ${num(rows.length)}</span>
      <select data-psize="${id}" aria-label="每页条数">${PAGES.map(n=>
        `<option ${n===size?'selected':''}>${n}</option>`).join('')}</select>
      <button data-pg="${cur-1}" data-tid2="${id}" ${cur<=1?'disabled':''}>← 上一页</button>
      <span>${cur} / ${pages}</span>
      <button data-pg="${cur+1}" data-tid2="${id}" ${cur>=pages?'disabled':''}>下一页 →</button>
    </div>`:`<div class="pager"><span>共 ${num(rows.length)} 行</span></div>`;
  return `<div class="tablewrap${cfg.pageSize&&cfg.pageSize<=10?' short':''}">
    <table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>${pager}`;}

/* ── 图：纯 SVG，无依赖，带网格线/hover 取值 ─────────────────── */
let tipT;
function showTip(el){const txt=el.getAttribute('data-tip');if(!txt)return;
  const t=$('#tip');t.textContent=txt;t.classList.add('on');
  const r=el.getBoundingClientRect(),th=t.offsetHeight;
  t.style.left=Math.min(window.innerWidth-t.offsetWidth-8,Math.max(8,r.left))+'px';
  t.style.top=(r.top-th-8<8?r.bottom+8:r.top-th-8)+'px';}
function hideTip(){$('#tip').classList.remove('on');}
function barChart(series){
  if(!series||!series.length)
    return `<div class="empty"><h4>该窗口没有任务</h4>换个时间窗，或先跑一次采集</div>`;
  const W=900,H=150,PL=44,PB=26,PT=10,n=series.length;
  const max=Math.max(...series.map(x=>x.tasks),1);
  const step=(W-PL-10)/n, bw=Math.max(2,step*.62);
  const y=v=>H-PB-(H-PB-PT)*v/max;
  let s=`<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="每日任务与失败趋势">`;
  [0,.5,1].forEach(f=>{const v=Math.round(max*f),yy=y(v);
    s+=`<line class="grid" x1="${PL}" y1="${yy}" x2="${W-6}" y2="${yy}"/>
        <text class="ticklbl" x="${PL-6}" y="${yy+3}" text-anchor="end">${v}</text>`;});
  s+=`<line class="axis" x1="${PL}" y1="${H-PB}" x2="${W-6}" y2="${H-PB}"/>`;
  series.forEach((x,i)=>{const bx=PL+i*step+(step-bw)/2;
    const th=Math.max(0,y(x.tasks)), fh=Math.max(0,y(x.fail));
    s+=`<rect x="${bx}" y="${th}" width="${bw}" height="${H-PB-th}" rx="2" fill="var(--accent)" opacity=".55"/>
        <rect class="barhl" x="${bx-1}" y="${th-1}" width="${bw+2}" height="${H-PB-th+2}" rx="3"/>
        ${x.fail?`<rect x="${bx}" y="${fh}" width="${bw}" height="${H-PB-fh}" rx="2" fill="var(--status-danger)"/>`:''}
        <rect class="hit" x="${PL+i*step}" y="${PT}" width="${step}" height="${H-PB-PT}"
          data-tip="${esc(x.d)}&#10;任务 ${x.tasks} · 成功 ${x.ok} · 失败 ${x.fail}&#10;失败率 ${x.tasks?pct(x.fail/x.tasks):'-'}"/>`;
    if(n<=16||i%Math.ceil(n/14)===0)
      s+=`<text class="ticklbl" x="${bx+bw/2}" y="${H-8}" text-anchor="middle">${esc(String(x.d).slice(5))}</text>`;});
  s+=`<g transform="translate(${PL+4},${PT+2})" font-size="11">
        <rect width="9" height="9" rx="2" fill="var(--accent)" opacity=".55"/>
        <text class="ticklbl" x="13" y="8">任务</text>
        <rect x="52" width="9" height="9" rx="2" fill="var(--status-danger)"/>
        <text class="ticklbl" x="65" y="8">失败</text></g>`;
  return s+'</svg>';}
function stackedChart(ft){
  const days=(ft&&ft.days)||[], by=(ft&&ft.by_error_type)||{};
  if(!days.length||!Object.keys(by).length)
    return `<div class="empty">该窗口没有失败可归类</div>`;
  const keys=Object.entries(by).map(([k,v])=>[k,Object.values(v).reduce((a,b)=>a+b,0)])
    .sort((a,b)=>b[1]-a[1]).slice(0,8).map(x=>x[0]);
  const W=900,H=170,PL=44,PB=34,PT=12,step=(W-PL-10)/days.length,bw=Math.max(2,step*.6);
  const tot=days.map(d=>keys.reduce((a,k)=>a+(by[k][d]||0),0));
  const max=Math.max(...tot,1), y=v=>H-PB-(H-PB-PT)*v/max;
  let s=`<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="失败按归因分类的每日堆叠趋势">`;
  [0,.5,1].forEach(f=>{const yy=y(Math.round(max*f));
    s+=`<line class="grid" x1="${PL}" y1="${yy}" x2="${W-6}" y2="${yy}"/>
        <text class="ticklbl" x="${PL-6}" y="${yy+3}" text-anchor="end">${Math.round(max*f)}</text>`;});
  s+=`<line class="axis" x1="${PL}" y1="${H-PB}" x2="${W-6}" y2="${H-PB}"/>`;
  days.forEach((d,i)=>{let acc=0;const bx=PL+i*step+(step-bw)/2;
    keys.forEach(k=>{const v=by[k][d]||0;if(!v)return;
      const yy=y(acc+v), hh=y(acc)-y(acc+v);acc+=v;
      s+=`<rect x="${bx}" y="${yy}" width="${bw}" height="${hh}" fill="${colorOf(k)}" opacity=".9"/>`;});
    s+=`<rect class="hit" x="${PL+i*step}" y="${PT}" width="${step}" height="${H-PB-PT}"
        data-tip="${esc(d)}&#10;失败合计 ${acc}${keys.filter(k=>by[k][d]).map(k=>`&#10;${esc(label('kind',k)||k)}: ${by[k][d]}`).join('')}"/>
        <rect class="barhl" x="${bx-1}" y="${y(acc)-1}" width="${bw+2}" height="${H-PB-y(acc)+2}" rx="3"/>`;
    if(days.length<=16||i%Math.ceil(days.length/14)===0)
      s+=`<text class="ticklbl" x="${bx+bw/2}" y="${H-16}" text-anchor="middle">${esc(String(d).slice(5))}</text>`;});
  s+='</svg><div class="legend">'+keys.map(k=>
    `<span style="display:inline-flex;align-items:center;gap:6px"><i style="width:10px;height:10px;border-radius:2px;background:${colorOf(k)}"></i>${esc(label('kind',k)||k)}</span>`).join('')+'</div>';
  return s;}
function colorOf(kind){const c=(L.kind_category&&L.kind_category[kind])||'';
  return `var(${CAT_VAR[c]||'--status-neutral'})`;}

/* ── 概览渲染 ────────────────────────────────────────────────── */
function renderKpis(){
  const s=S.summary;if(!s)return;const k=s.kpi||{};
  const fwb=k.failures_without_basis||{};
  const cards=[
    {l:'任务总数',v:num(k.tasks),s:`终态 ${num(k.terminal)} · 在制 ${num(k.active)}`,c:'info'},
    {l:'成功率',v:pct(k.success_rate),s:`成功 ${num(k.success)} / 终态 ${num(k.terminal)}`,c:'ok'},
    {l:'失败率',v:pct(k.failure_rate),s:`失败 ${num(k.failed)}`,c:'bad'},
    {l:'在制',v:num(k.active),s:'运行中 / 排队 / 等待人工'},
    {l:'平均耗时',v:ms(k.avg_duration_ms)||'-',s:`最长 ${ms(k.max_duration_ms)||'-'}`},
    {l:'待核对依据',v:num(fwb.marked||0),s:`无依据 ${num(fwb.unlabelled||0)} 条连标记都还没有`,
      c:(fwb.unlabelled||0)>0?'bad':((fwb.marked||0)>0?'warn':'ok')}];
  $('#kpis').innerHTML=cards.map(c=>`<div class="card kpi ${c.c||''}">
    <div class="v">${esc(c.v)}</div><div class="l">${esc(c.l)}</div>
    <div class="s">${esc(c.s)}</div></div>`).join('');
  const clean=!(fwb.marked||0)&&!(fwb.unlabelled||0);
  $('#basis').innerHTML=`<div class="basis${clean?' clean':''}">
    <span class="${clean?'ok':'warn'}">${clean?'✓':'⚠'}</span>
    <span>失败率 <b>${pct(k.failure_rate)}</b> 的分母是<b>全部终态失败</b>——这是 2026-11-05 人类裁定 B 的口径，尺子没动。</span>
    <span class="muted">同屏必须读：<b>${num(fwb.marked||0)}</b> 条已被显式承认「无核对依据」（标记原话：<code>${esc(fwb.basis||'')}</code>）；
      <b class="${(fwb.unlabelled||0)>0?'danger':''}">${num(fwb.unlabelled||0)}</b> 条连标记都没有＝状态收口还没跑过。</span>
    <span class="muted">补依据只能靠重采（<code>--replace</code>）或换存储，不许代填。</span></div>`;}
function renderStates(){
  const s=S.summary;if(!s)return;
  const sr=(s.states&&s.states.rollup&&s.states.rollup.by_status)||{};
  const tot=Object.values(sr).reduce((a,b)=>a+b,0);
  if(!tot){$('#states').innerHTML='<div class="empty"><h4>库里还没有任务</h4>先跑 <code>hermes_board ingest</code></div>';return;}
  $('#states').innerHTML=
    `<div class="sbar" role="img" aria-label="九态分布">${ST_ORDER.map(st=>{const n=sr[st]||0;
      if(!n)return '';const w=(100*n/tot);
      return `<a href="#" data-fst="${st}" style="width:${Math.max(w,.5)}%;background:var(${ST_VAR[st]})"
        data-tip="${esc(label('status',st))}（${st}）&#10;${n} 条 · ${pct(n/tot)}&#10;点击按该状态筛选"
        title="${esc(label('status',st))} ${n}">${w>7?n:''}</a>`;}).join('')}
      ${Object.entries(sr).filter(([k])=>!ST_ORDER.includes(k)).map(([k,v])=>
        `<a href="#" data-fst="${esc(k)}" style="width:${100*v/tot}%;background:var(--status-neutral)"
          title="${esc(k)} ${v}">${v}</a>`).join('')}</div>
    <div class="legend">${ST_ORDER.map(st=>`<button data-fst="${st}">
      <i data-st="${st}" style="background:var(${ST_VAR[st]})${['queued','quota_limited'].includes(st)?';opacity:.85':''}"></i>
      <span aria-hidden="true">${ST_ICON[st]}</span>${esc(label('status',st))}
      <b>${num(sr[st]||0)}</b></button>`).join('')}</div>`;}
function renderHeadlines(){
  const s=S.summary;if(!s)return;
  const items=[];
  for(const i of (s.issues||[]).slice(0,3))
    items.push({t:`${label('category',i.category)||i.category} · ${i.title}`,
      n:i.occurrences,p:i.priority,s:i.suggestion});
  const a=(s.anomalies||{});
  const ov=((a.model_retry||[]).concat(a.nonconvergence||[]));
  for(const o of ov.slice(0,2))
    items.push({t:`${o.cli}：${o.max_attempt?`重试至 ${o.max_attempt} 次`:'循环不收敛'}`,
      n:o.loop_count||o.max_attempt||1,p:'medium',s:o.error_types||o.error_type||''});
  if(!items.length){$('#headlines').innerHTML='<div class="empty">当前窗口没有值得优先看的问题。</div>';return;}
  $('#headlines').innerHTML=`<div class="grid two-col">`+items.map(x=>
    `<div class="card" style="padding:var(--sp-3)">
      <div style="display:flex;gap:var(--sp-2);align-items:baseline">
        <span class="pill ${x.p==='high'?'hi':(x.p==='medium'?'md':'')}">${esc(x.p||'')}</span>
        <b style="font-size:var(--fs-md)">${esc(x.t)}</b>
        <div class="spacer"></div><span class="dim">×${num(x.n)}</span></div>
      ${x.s?`<div class="dim" style="margin-top:6px;font-size:var(--fs-sm)">${esc(x.s)}</div>`:''}</div>`).join('')+`</div>`;}

/* ── 异常七类 ────────────────────────────────────────────────── */
const ANOM=[
  ['recurring_failures','同类复发',['工作项','失败次数','错误类型'],r=>[
    r.sample||'',num(r.fails),label('kind',r.error_type)||r.error_type||'']],
  ['repeat_waste','重复浪费',['CLI','工具','次数','带错'],r=>[
    r.cli,r.tool_name,num(r.times),r.errors]],
  ['stalled_queue','排队卡口',['CLI','项目','标题'],r=>[
    r.cli,lastSeg(r.project),r.title||r.instruction_head||'']],
  ['stale_active','陈旧活动',['CLI','状态','最后事件','进程'],r=>[
    r.cli,label('status',r.status)||r.status,dayTs(r.last_at),r.alive?'存活':'已退']],
  ['model_retry','高重试',['CLI','最大重试','带错','错误类型'],r=>[
    r.cli,r.max_attempt,r.errors,label('kind',r.error_type)||r.error_type||'']],
  ['nonconvergence','不收敛',['CLI','loop','续跑','归因'],r=>[
    r.cli,r.loop_count,r.continuation_count,label('kind',r.error_type)||r.error_type||'']],
  ['slow_outliers','慢离群',['CLI','类型','耗时','阈值'],r=>[
    r.cli,r.task_type,ms(r.duration_ms),ms(r.threshold_ms)]]];
function renderAnomalies(){
  const a=(S.summary&&S.summary.anomalies)||{};const out=[];
  for(const [key,label_,cols,mk] of ANOM){const rows=(a[key]||[]).slice(0,8);
    if(!rows.length)continue;
    out.push(`<section><div class="sec-head"><h2>${esc(label_)}</h2>
      <span class="hint">${rows.length} 条</span></div>
      <div class="tablewrap short"><table><thead><tr>${
        cols.map(c=>`<th>${esc(c)}</th>`).join('')}</tr></thead><tbody>${
        rows.map(r=>`<tr ${r.task_id?`data-task-id="${esc(r.task_id)}"`:
          (r.instruction_digest?`data-task-id="${esc(r.instruction_digest)}"`:'')}>${
          mk(r).map(c=>`<td>${esc(c)}</td>`).join('')}</tr>`).join('')
      }</tbody></table></div></section>`);}
  $('#anomalies').innerHTML=out.length?out.join(''):
    '<div class="empty"><h4>没有命中任何异常模式</h4>这通常说明当前筛选窗口内样本很少，或异常确实不存在——清掉筛选换全时间窗再确认一次。</div>';}

/* ── 统筹卡（两张时钟不并列，FC-36）──────────────────────────── */
function budget(c){
  if(c.status!=='running')return '';
  const at=c.attempt_elapsed_seconds, lim=c.max_runtime_seconds;
  if(at==null)return `<div class="budget"><div class="cap"><span class="warn">⚠ 本次尝试时长读不到</span>
    <span class="dim">时钟源：${esc(c.attempt_clock||'missing')}</span></div></div>`;
  if(lim==null)return `<div class="budget"><div class="cap"><span>本次已跑 ${secs(at)}</span><span class="dim">未设预算</span></div></div>`;
  const f=Math.min(at/lim,1.3), near=at/lim>.85, over=at>=lim;
  return `<div class="budget" data-tip="attempt 时钟：本次尝试已跑 ${at}s / 预算 ${lim}s&#10;
    运行时 enforce_max_runtime 就是拿这个数比预算&#10;时钟源：${esc(c.attempt_clock||'')}">
    <div class="bar"><div class="fill ${over?'over':(near?'near':'')}" style="width:${(f*100).toFixed(1)}%"></div>
      <span class="mark" style="left:25%"></span><span class="mark" style="left:50%"></span>
      <span class="mark" style="left:75%"></span></div>
    <div class="cap"><span class="${over?'bad':(near?'warn':'')}">${secs(at)} / ${secs(lim)}（本次）</span>
      <span>${over?'⚠ 超预算':pct(Math.min(at/lim,1))}</span></div>
    <div class="total">总龄 ${secs(c.total_elapsed_seconds)}${
      c.heartbeat_age_seconds!=null?` · 心跳 ${secs(c.heartbeat_age_seconds)}前`:''}</div></div>`;}
function runOutcome(code){if(!code)return '读不到';
  const zh=L.run_outcome&&L.run_outcome[code];
  return zh?`${zh}（${esc(code)}）`:esc(code);}
function wsKind(code){const k=code||'unknown';
  const zh=L.workspace_kind&&L.workspace_kind[k];
  return zh?zh:esc(k);}
function wsCounts(b){return (b&&b.workspace_counts)||{};}
function wsPills(b){
  // FR-W2：与文本面 render() 读同一个 workspace_counts，两处不许各算一份
  const c=wsCounts(b), ks=Object.keys(c);
  const pills=ks.map(k=>`<span class="pill" data-tip="workspace_kind=${esc(k)}">`
    +`${esc(wsKind(k))} ${num(c[k])}</span>`).join('');
  const miss=(b.workspace_columns_missing||[]);
  return pills+(miss.length?`<span class="pill hi" data-tip="看板库缺这些列，读数留空而非判 0">`
    +`工作树读数不全 ${miss.length} 列</span>`:'');}
function wsChip(c){
  // FR-W1/W5：写入面在哪要说出来，但默认不外带本机绝对前缀——path 只有末段，
  // workspace_path_trimmed 为真时如实标注「前缀已裁」，要全路径走 CLI 的 --full-paths。
  if(!c.workspace_kind)return '';
  let t=wsKind(c.workspace_kind);
  const bits=[];
  if(c.workspace_path)bits.push('…/'+esc(c.workspace_path));
  if(c.branch_name)bits.push('分支 '+esc(c.branch_name));
  if(c.project_id)bits.push('项目 '+esc(c.project_id));
  return `<span class="pill" data-tip="workspace_kind=${esc(c.workspace_kind)}&#10;`
    +`路径只出末段（前缀已裁）· 全路径需 CLI --full-paths">工作树 ${esc(t)}`
    +(bits.length?` · ${bits.join(' · ')}`:'')+`</span>`;}
function kflag(c){const f=[];
  if(c.stalled)f.push('<span class="pill hi">⚠ 停滞</span>');
  if(c.overrun)f.push('<span class="pill hi">⚠ 超预算</span>');
  if(c.unmeasured)f.push('<span class="pill md">时钟不可读</span>');
  if(!c.has_result&&c.status==='done')f.push('<span class="pill">无结果摘要</span>');
  // 归档/完成 ≠ 跑成：末次 run 的 outcome 才是事实，两个口径必须同时可见
  if(c.closed_unfinished)f.push(`<span class="pill hi" data-tip="tasks.status=${esc(c.status)} 是声明&#10;最后一次 task_runs.outcome=${runOutcome(c.last_run_outcome)} 是事实&#10;这批卡不许计入产出">⚠ 未跑成 · 末次 ${runOutcome(c.last_run_outcome)}</span>`);
  return f.length?`<div class="flags">${f.join('')}</div>`:'';}
function krow(c,attr){const bs=L.board_status[c.status]?'':'hi';
  return `<div class="kcard" ${attr||''}>
    <div class="who">${boardChip(c.status)}
      <button class="copy" data-copy="${esc(c.id)}" title="复制卡 ID ${esc(c.id)}">${esc(String(c.id).slice(0,10))}…</button>
      <span class="pill">${esc(c.assignee||'')}</span>
      <span class="t" title="${esc(c.title)}">${esc(c.title||'')}</span>
      <span class="meta">${c.last_event?`最近 ${esc(c.last_event)} ${esc(epochTs(c.last_event_at))}`:''}</span>
      ${wsChip(c)}
      ${c.status==='running'&&c.worker_pid!=null?`<span class="pill" data-tip="worker 事实只做展示：停滞/超预算仍按 attempt 时钟与心跳算，不依赖 pid（pid 号在重启后可能被别的进程复用）">pid ${esc(String(c.worker_pid))}</span>`:''}
      ${kflag(c)}</div>${budget(c)}
    ${c.block_reason?`<div class="meta" style="grid-column:1/-1;color:var(--status-warn)">${esc(c.block_reason.slice(0,160))}</div>`:''}</div>`;}
function renderKanban(){
  const el=$('#kanban');
  if(S.err==='kanban'){el.innerHTML=errBox('统筹卡读取失败');return;}
  if(!S.kanban){el.innerHTML=skeleton(4);return;}
  const boards=S.kanban;
  if(!boards.length){el.innerHTML=`<div class="empty"><h4>没有可读的看板库</h4>
    检查 <code>HERMES_HOME</code> 下 <code>kanban/boards/&lt;slug&gt;/kanban.db</code> 是否存在。</div>`;return;}
  const sel=$('#kBoard');
  if(sel.options.length<2)sel.innerHTML='<option value="">全部看板</option>'+
    boards.map(b=>`<option value="${esc(b.slug)}">${esc(b.name||b.slug)}</option>`).join('');
  $('#nKanban').textContent=boards.reduce((a,b)=>a+((b.running||[]).length),0)||'';
  let total=0,run=0,stall=0,unfinished=0,wt=0,scr=0,dirn=0;
  el.innerHTML=boards.map(b=>{
    if(b.error)return `<div class="board"><header><h3>${esc(b.slug)}</h3></header>
      <div class="err" style="margin:var(--sp-3)">看板库读不到：${esc(b.error)}</div></div>`;
    total+=b.cards_total||0;run+=(b.running||[]).length;
    stall+=(b.stalled||[]).length;
    const wc=wsCounts(b);
    wt+=wc.worktree||0;scr+=wc.scratch||0;dirn+=wc.dir||0;
    const unfin=(b.closed_unfinished||[]);
    unfinished+=unfin.length;
    const disp=(b.dispatches||[]).map(d=>{
      const o=d.orchestrator;
      return `<div class="orch"><div class="ttl">
        <span class="pill">统筹卡</span>${boardChip(o.status)}
        <button class="copy" data-copy="${esc(o.id)}">${esc(String(o.id).slice(0,10))}…</button>
        <b>${esc((o.title||'').slice(0,60))}</b>
        <span class="dim">分派归属=${esc(d.attribution)} · ${d.cards.length} 张</span></div>
        <div class="cards">${d.cards.length?d.cards.map(c=>krow(c,
          `data-board-card="${esc(c.id)}"`)).join(''):
          '<div class="meta dim">该统筹卡在本板内没有可核对的子卡</div>'}</div></div>`;}).join('');
    const orphan=(b.running||[]).filter(c=>!(b.dispatches||[])
      .some(d=>d.cards.some(x=>x.id===c.id)));
    return `<div class="board"><header>
      <h3>${esc(b.name||b.slug)}</h3><span class="path">${esc(b.slug)}</span>
      <span class="pill">卡 ${num(b.cards_total)}</span>
      <span class="pill ${(b.running||[]).length?'md':''}">执行中 ${(b.running||[]).length}</span>
      <span class="pill">就绪 ${(b.queued||[]).length}</span>
      <span class="pill ${((b.blocked||[]).length)?'hi':''}">受阻 ${(b.blocked||[]).length}</span>
      <span class="pill ${(b.stalled||[]).length?'hi':''}">需盯 ${(b.stalled||[]).length}</span>
      <span class="pill ${unfin.length?'hi':''}" data-tip="状态是 done/archived，但最后一次 task_runs.outcome 不是 completed">闭环未跑成 ${unfin.length}</span>
      ${wsPills(b)}
      <span class="path" data-tip="结构链实测：creator_task_id ${b.link_evidence?b.link_evidence.created_with_creator_task_id:0} 条 · task_links ${b.link_evidence?b.link_evidence.task_links:0} 行；其余按开卡时间窗推断并如实标注">归属证据 ${b.link_evidence?b.link_evidence.created_with_creator_task_id:0}+${b.link_evidence?b.link_evidence.task_links:0}</span>
      </header>
      ${(b.stalled||[]).length?`<div class="basis" style="margin:var(--sp-3);border-left-color:var(--status-danger)">
        <span class="danger">⚠</span><span>需盯的卡：${(b.stalled||[]).map(c=>esc(c.id)).join('、')}</span>
        <span class="muted">「超预算」按<b>本次尝试</b>算，不是总龄——先核 attempt 再决定要不要 kill。</span></div>`:''}
      ${unfin.length?`<div class="basis" style="margin:var(--sp-3);border-left-color:var(--status-warn)">
        <span class="danger">⚠</span><span><b>闭环未跑成 ${unfin.length} 张</b>：
        ${unfin.map(c=>esc(c.id)).join('、')}</span>
        <span class="muted">这些卡 <code>tasks.status</code> 已是 done/archived，可最后一次
        <code>task_runs.outcome</code> 分别是 ${[...new Set(unfin.map(c=>runOutcome(c.last_run_outcome)))].join(' / ')}——
        <b>归档≠完成，别把它们数进产出</b>。逐张核对：<code>python3 scripts/verify_card_execution.py --board ${esc(b.slug)}</code></span></div>`:''}
      ${(b.worktree_cards||[]).length?`<div class="basis" style="margin:var(--sp-3)">
        <span class="dim">⌥</span><span><b>git 工作树卡 ${b.worktree_cards.length} 张</b>：
        ${b.worktree_cards.map(c=>esc(c.id)+(c.branch_name?' @'+esc(c.branch_name):'')).join('、')}</span>
        <span class="muted">分支名就是这张卡的写入面；判产出前先核对它是否已合回主分支。</span></div>`:''}
      ${disp}
      ${orphan.length?`<div class="orch"><div class="ttl"><b class="dim">无归属链的执行中卡片</b>
        <span class="dim">（不冒充分派，只如实列出）</span></div>
        <div class="cards">${orphan.map(c=>krow(c,`data-board-card="${esc(c.id)}"`)).join('')}</div></div>`:''}
      ${(b.terminal_recent||[]).length?`<div class="orch"><div class="ttl"><b class="dim">最近闭环的卡（done/archived）</b>
        <span class="dim">带「未跑成」标记的那几张只是收档，不是产出</span></div>
        <div class="cards">${b.terminal_recent.slice(-6).reverse().map(c=>krow(c,`data-board-card="${esc(c.id)}"`)).join('')}</div></div>`:''}
      </div>`;}).join('');
  $('#kNote').textContent=`共 ${total} 张卡 · 执行中 ${run} · 需盯 ${stall} · 闭环未跑成 ${unfinished}`
    +` · 工作树 临时${scr}/git${wt}/目录${dirn}`
    +` · 数据源为 hermes 看板库（mode=ro，与九态口径互不并入）`;
  $('#nKanban').textContent=run?` ${run}`:'';}

/* ── 抽屉：四链证据 + hash 深链 ──────────────────────────────── */
function openTask(id,sess){
  if(!id&&!sess)return;
  S.lastTask=id||null;
  $('#drawer').classList.add('open');$('#drawer').setAttribute('aria-hidden','false');
  $('#scrim').classList.add('on');
  $('#drawerBody').innerHTML=skeleton(6);
  const url=sess?('/api/session?key='+encodeURIComponent(sess)):('/api/task?id='+encodeURIComponent(id));
  fetch(url).then(r=>{if(!r.ok)throw new Error(r.status);return r.json();})
    .then(d=>{
      if(sess)renderSessDrawer(d);
      else renderTaskDrawer(id,d);
      switchDrawerTab(S.drawerTab);})
    .catch(()=>{$('#drawerBody').innerHTML=
      '<div class="err">证据加载失败：该任务在库里没有记录，或库当前不可读。</div>';});}
function fact(dt,dd){return `<div><dt>${esc(dt)}</dt><dd>${dd||'<span class="dim">-</span>'}</dd></div>`;}
function renderTaskDrawer(id,d){
  const t=d.task||{};
  $('#drawerTitle').textContent='任务证据';
  $('#drawerHead').innerHTML=`<div style="display:flex;gap:var(--sp-2);align-items:center;flex-wrap:wrap;margin-top:8px">
    ${stChip(t.status)} ${copyBtn(id,id.slice(0,14)+'…')}
    <span class="pill">${esc(t.cli||'')}</span>
    ${t.error_type?`<span class="pill hi">${esc(label('kind',t.error_type))}</span>`:''}
    ${t.needs_human?'<span class="pill md">等待人工</span>':''}</div>`;
  const tl=[...(d.tool_calls||[])].slice(0,120).map(x=>`<i class="${x.is_error?'e':'m'}"
    title="${esc(x.tool_name)}${x.is_error?' · 出错':''}"></i>`).join('');
  const facts=`<dl class="facts">
    ${fact('任务类型',esc(t.task_type||''))}
    ${fact('模型',esc(t.model||''))}
    ${fact('profile',esc(t.prompt_profile||''))}
    ${fact('项目',lastSeg(t.project))}
    ${fact('开始',dayTs(t.started_at))}
    ${fact('结束',dayTs(t.ended_at))}
    ${fact('耗时',ms(t.duration_ms))}
    ${fact('工具/模型调用',`${num(t.tool_count)}/${num(t.model_count)}`)}
    ${fact('依据 status_reason',t.status_reason?
      `<span data-tip="${esc(t.status_reason)}">${esc(String(t.status_reason).slice(0,60))}…</span>`
      :((TERMINAL.has(t.status)&&t.status!=='success')?'<span class="bad">无依据（见概览「待核对依据」）</span>':''))}
    </dl>
    ${tl?`<div class="sec-head"><h2>工具链路时序</h2><span class="hint">每个方块一次调用，红=出错</span></div>
      <div class="tl">${tl}</div>`:''}
    <div class="sec-head"><h2>怎么读</h2></div>
    <div class="dim" style="font-size:var(--fs-sm)">这条链接可直接分享（地址栏 hash 就是它）。
      四个分区依次是事实、工具链路、模型调用、事件证据链——四链都空意味着采集面没读到信号，
      补它要靠重采而不是代填。</div>`;
  T._tools={rows:()=>(d.tool_calls||[]).map(x=>({...x,_in:x.input_head||'',
    _err:x.is_error?'✗':''})),pageSize:100,
    cols:[{k:'ts',l:'时间',v:r=>dayTs(r.ts)},{k:'tool_name',l:'工具',v:r=>esc(r.tool_name)},
      {k:'tool_kind',l:'类别',v:r=>esc(r.tool_kind||'')},
      {k:'input_head',l:'输入摘要',cls:'clamp2',v:r=>`<span class="dim">${esc(r.input_head||'')}</span>`},
      {k:'is_error',l:'出错',v:r=>r.is_error?'<span class="bad">✗ 出错</span>':''},
      {k:'duration_ms',l:'耗时',cls:'num',v:r=>ms(r.duration_ms)}],key:r=>String(r.ts)+r.tool_name};
  T._models={rows:()=>(d.model_calls||[]),pageSize:100,
    cols:[{k:'ts',l:'时间',v:r=>dayTs(r.ts)},{k:'model',l:'模型',v:r=>esc(r.model||'')},
      {k:'endpoint_kind',l:'通道',v:r=>esc(r.endpoint_kind||'')},
      {k:'attempt',l:'重试',cls:'num',v:r=>num(r.attempt)},
      {k:'input_tokens',l:'入 tok',cls:'num',v:r=>num(r.input_tokens)},
      {k:'output_tokens',l:'出 tok',cls:'num',v:r=>num(r.output_tokens)},
      {k:'error_type',l:'错误',v:r=>r.error_type?`<span class="bad">${esc(label('kind',r.error_type))}</span>`:''}],
    key:r=>String(r.ts)+r.model};
  T._events={rows:()=>(d.events||[]),pageSize:100,
    cols:[{k:'ts',l:'时间',v:r=>dayTs(r.ts)},{k:'type',l:'类型',v:r=>esc(r.type||'')},
      {k:'level',l:'级别',v:r=>r.level==='error'?'<span class="bad">error</span>':esc(r.level||'')},
      {k:'text',l:'摘要',cls:'clamp2',v:r=>`<span class="dim">${esc(r.text||'')}</span>`}],
    key:r=>String(r.ts)+r.type};
  S.drawerBody={facts,tools:'_tools',models:'_models',events:'_events'};
  $('#dtabs').hidden=false;}
function renderSessDrawer(d){
  const s=d.session||{};
  $('#drawerTitle').textContent='会话';
  $('#drawerHead').innerHTML=`<div style="margin-top:8px;display:flex;gap:var(--sp-2);flex-wrap:wrap;align-items:center">
    ${copyBtn(s.session_key||'',(s.session_key||'').slice(0,18)+'…')}
    <span class="pill">${esc(s.cli||'')}</span>${stChip(s.status)}
    <span class="dim">${esc(lastSeg(s.project))} · ${esc(s.model||'')}</span></div>`;
  const rows=(d.tasks||[]);
  // 会话视图只有「任务序列」一张表：四链分区是单任务级的，这里不挂 tabs
  S.drawerBody={facts:null};$('#dtabs').hidden=true;
  T.sessTasks={rows:()=>rows,pageSize:50,
    cols:[{k:'seq',l:'#',cls:'num',v:r=>r.seq},
      {k:'instruction_head',l:'指令',cls:'clamp2',v:r=>esc(r.instruction_head||'')},
      {k:'status',l:'状态',v:r=>stChip(r.status)},
      {k:'error_type',l:'归因',v:r=>esc(label('kind',r.error_type)||'')},
      {k:'duration_ms',l:'耗时',cls:'num',v:r=>ms(r.duration_ms)}],
    row:r=>`data-task-id="${esc(r.task_id)}"`,key:r=>r.task_id};
  $('#drawerBody').innerHTML=`<dl class="facts">
    ${fact('开始',dayTs(s.started_at))}${fact('结束',dayTs(s.ended_at))}
    ${fact('消息',num(s.message_count))}${fact('工具调用',num(s.tool_call_count))}
    ${fact('任务数',num(rows.length))}</dl>
    <div class="sec-head"><h2>任务序列</h2><span class="hint">点行看单任务四链证据</span></div>
    ${table('sessTasks')}`;}
function switchDrawerTab(t){S.drawerTab=t;
  $$('#dtabs .tab').forEach(b=>b.setAttribute('aria-selected',String(b.dataset.dtab===t)));
  const el=$('#drawerBody');
  if(t==='facts'){if(S.drawerBody&&S.drawerBody.facts)el.innerHTML=S.drawerBody.facts;}
  else{const id=S.drawerBody&&S.drawerBody[t];if(id&&T[id])el.innerHTML=table(id);}}
function closeDrawer(){
  $('#drawer').classList.remove('open');$('#drawer').setAttribute('aria-hidden','true');
  $('#scrim').classList.remove('on');
  if(location.hash.startsWith('#/task/'))history.replaceState(null,'',
    location.hash.replace(/^#\/task\/[^&]*/,'').replace(/^#/,'')||location.search||'');}

/* ── 通用状态块 ──────────────────────────────────────────────── */
function skeleton(n){return `<div class="card">${Array(n).fill('<div class="skel"></div>').join('')}</div>`;}
function errBox(what){return `<div class="err"><b>${esc(what)}</b>
  <div class="dim" style="margin-top:4px">后端只读打开 SQLite；若库不存在或正被写锁挡住会走到这里。
  可先跑 <code>hermes_board ingest</code> / <code>analyze</code>，再点右上角 ⟳ 重试。</div>
  <button class="iconbtn" style="margin-top:8px" data-retry>⟳ 重试</button></div>`;}

/* ── 主渲染 ──────────────────────────────────────────────────── */
function render(){
  const s=S.summary;
  if(s){const k=s.kpi||{};
    $('#nTasks').textContent=k.tasks?' '+num(k.tasks):'';
    $('#stamp').innerHTML=`<b>取数</b> ${esc(String(s.generated_at||'').slice(5,19).replace('T',' '))}
      ${S.paused?' · <span class="warn">已暂停自动刷新</span>':' · 30s 自动'}`;
    $('#kpis')&&renderKpis();renderStates();renderHeadlines();
    $('#trend').innerHTML=barChart(s.trend||[]);
    $('#ftrend').innerHTML=stackedChart(s.failure_trend||{});
    $('#tasks').innerHTML=table('tasks');
    $('#sessions').innerHTML=table('sessions');
    $('#issues').innerHTML=table('issues');
    $('#lessons').innerHTML=table('lessons');
    $('#strategy').innerHTML=table('strategy');
    $('#usage').innerHTML=`<div><div class="sec-head"><h2>失败 TopN（按归因）</h2></div>${table('failtop')}</div>
      <div><div class="sec-head"><h2>高失败率工具</h2><span class="hint">样本 ≥5 次</span></div>${table('tooltop')}</div>`;
    renderAnomalies();}
  renderApplied();syncRangeChips();renderKanban();showTab();}
function renderApplied(){
  const f=filters(),keys=Object.keys(f);
  $('#applied').innerHTML=keys.length?keys.map(k=>
    `<span class="f">${esc(FLABEL[k]||k)}: ${esc(k==='status'?label('status',f[k]):f[k])}
     <button data-clear="${k}" aria-label="清除 ${esc(FLABEL[k]||k)} 筛选">✕</button></span>`).join('')
    +`<span class="dim" style="font-size:var(--fs-xs)">（口径与 CLI 报告一致）</span>`:'';
  $$('.clearall').forEach(b=>b.hidden=!keys.length);}
function showTab(){
  $$('[data-panel]').forEach(p=>p.hidden=p.dataset.panel!==S.tab);
  $$('#tabs .tab').forEach(b=>b.setAttribute('aria-selected',String(b.dataset.tab===S.tab)));
  writeURL();
  if(S.tab==='kanban'&&!S.kanban&&!S.err)loadKanban();}
function live(msg){$('#live').textContent=msg;}

/* ── 取数 ────────────────────────────────────────────────────── */
async function loadFiltersOnce(){
  const r=await fetch('/api/filters');const d=await r.json();
  L={status:d.labels.status,kind:d.labels.kind,board_status:d.labels.board_status,
     category:d.labels.category,kind_category:d.labels.kind_category,
     run_outcome:d.labels.run_outcome,workspace_kind:d.labels.workspace_kind};
  const fill=(id,vals,lab)=>{const sel=$('#'+id);const keep=sel.value;
    sel.innerHTML=`<option value="">${esc(sel.options[0].textContent)}</option>`+
      vals.map(v=>`<option value="${esc(v)}">${esc(lab?lab(v):v)}</option>`).join('');
    sel.value=keep;};
  fill('fCli',d.cli||[]);fill('fStatus',d.status||[],v=>label('status',v));
  fill('fModel',d.model||[]);fill('fTool',d.tool||[]);
  fill('fTaskType',d.task_type||[]);fill('fPromptProfile',d.prompt_profile||[]);}
async function load(){
  if(S.loading)return;S.loading=true;S.err=null;live('正在取数');
  const q=new URLSearchParams(filters());
  try{
    const [sum,ts]=await Promise.all([
      fetch('/api/summary?'+q).then(r=>{if(!r.ok)throw new Error('summary '+r.status);return r.json()}),
      fetch('/api/tasks?limit=500&'+q).then(r=>{if(!r.ok)throw new Error('tasks '+r.status);return r.json()})]);
    S.summary=sum;S.tasks=ts;S.loading=false;render();
    $('#banner').innerHTML='';live('已更新');}
  catch(e){S.loading=false;S.err='hub';
    $('#banner').innerHTML=errBox('看板库读取失败');live('取数失败');
    $$('#kpis,#states,#trend,#ftrend,#tasks,#sessions,#issues,#lessons,#strategy,#anomalies')
      .forEach(el=>{if(!el.innerHTML)el.innerHTML='';});}}
async function loadKanban(){
  const p=new URLSearchParams();
  if($('#kBoard').value)p.set('board',$('#kBoard').value);
  p.set('hours',$('#kHours').value||'0');
  try{const r=await fetch('/api/kanban?'+p);if(!r.ok)throw 0;
    S.kanban=await r.json();renderKanban();}
  catch(e){S.err='kanban';renderKanban();}}

/* ── 事件绑定（全用委托，不内联拼 ID）───────────────────────── */
document.addEventListener('DOMContentLoaded',async()=>{
  const saved=localStorage.getItem('hb-theme');if(saved)document.documentElement.dataset.theme=saved;
  readURL();await loadFiltersOnce();
  // 首屏必须当场取数：只挂 30s 定时器等于让第一次打开的人盯 30 秒空板
  // （2026-11-06 浏览器实测：kpi 区 33s 才有内容，而 /api/summary 本身 0.7s 就回）
  await load();
  if(S.tab==='kanban')await loadKanban();
  const h=location.hash.match(/^#\/task\/(.+)$/);
  if(h)openTask(decodeURIComponent(h[1]));
  setInterval(()=>{if(!S.paused&&!document.hidden)load();},30000);
  setInterval(()=>{if(!S.paused&&S.tab==='kanban'&&!document.hidden)loadKanban();},30000);});
document.addEventListener('click',async e=>{
  const t=e.target;
  const tab=t.closest('#tabs .tab');
  if(tab){S.tab=tab.dataset.tab;showTab();return;}
  const dtab=t.closest('#dtabs .tab');
  if(dtab){switchDrawerTab(dtab.dataset.dtab);return;}
  const fst=t.closest('[data-fst]');
  if(fst){e.preventDefault();$('#fStatus').value=fst.dataset.fst;load();return;}
  const cl=t.closest('[data-clear]');
  if(cl){const k=cl.dataset.clear;const id=(FMAP.find(x=>x[1]===k)||[])[0];
    if(id){$('#'+id).value='';load();}return;}
  if(t.closest('#btnClear')){FMAP.forEach(([id])=>$('#'+id).value='');load();return;}
  const rng=t.closest('.chipset .chip');
  if(rng){setRange(rng.dataset.range);load();return;}
  if(t.closest('#btnTheme')){const cur=document.documentElement.dataset.theme==='light'?'dark':'light';
    document.documentElement.dataset.theme=cur;localStorage.setItem('hb-theme',cur);
    toast(cur==='light'?'亮色主题':'暗色主题');return;}
  if(t.closest('#btnPause')){S.paused=!S.paused;const b=$('#btnPause');
    b.setAttribute('aria-pressed',String(S.paused));
    b.innerHTML=S.paused?'▶ 继续':'⏸ 暂停';render();return;}
  if(t.closest('#btnReload')||t.closest('[data-retry]')){
    if(S.tab==='kanban')await loadKanban();await load();return;}
  if(t.closest('#drawerClose')||t.closest('#scrim')){closeDrawer();return;}
  if(t.closest('#drawerShare')){const base=location.origin+location.pathname;
    const path=S.lastTask?('#/task/'+encodeURIComponent(S.lastTask)):location.pathname;
    await copy(base+location.search+path);toast('已复制当前视图链接');return;}
  const cp=t.closest('.copy');
  if(cp){await copy(cp.dataset.copy);cp.classList.add('copied');
    toast('已复制 '+cp.dataset.copy.slice(0,24));setTimeout(()=>cp.classList.remove('copied'),1200);return;}
  const sb=t.closest('th button[data-sort]');
  if(sb){const id=sb.dataset.tid,k=sb.dataset.sort,cur=S.sort[id]||{k:null,dir:1};
    S.sort[id]={k,dir:cur.k===k?-cur.dir:1};
    $('#'+id).innerHTML=table(id);return;}
  const pb=t.closest('button[data-pg]');
  if(pb&&!pb.disabled){S.page[pb.dataset.tid2]=+pb.dataset.pg;
    const box=$('#'+pb.dataset.tid2);if(box)box.innerHTML=table(pb.dataset.tid2);return;}
  if(t.closest('[data-psize]'))return;
  const bc=t.closest('[data-board-card]');
  if(bc){toast('统筹卡 '+bc.dataset.boardCard+' 的证据在 hermes 看板库，CLI：<code>hermes_board kanban</code>');return;}
  const tr=t.closest('tr[data-task-id]');
  if(tr){const id=tr.getAttribute('data-task-id');
    $$('#drawer tr.is-open').forEach(x=>x.classList.remove('is-open'));
    tr.classList.add('is-open');history.replaceState(null,'','#/task/'+encodeURIComponent(id));
    openTask(id);return;}
  const sr=t.closest('tr[data-sess-key]');
  if(sr){openTask(null,sr.getAttribute('data-sess-key'));return;}});
document.addEventListener('change',e=>{
  const ps=e.target.closest('select[data-psize]');
  if(ps){T[ps.dataset.psize].pageSize=+ps.value;S.page[ps.dataset.psize]=1;
    const box=$('#'+ps.dataset.psize);if(box)box.innerHTML=table(ps.dataset.psize);return;}
  if(e.target.closest('#kBoard,#kHours')){loadKanban();return;}
  if(FMAP.some(([id])=>e.target.id===id)){S.page.tasks=1;load();}});
document.addEventListener('input',e=>{
  if(e.target.id==='fProject'){clearTimeout(e.target._t);
    e.target._t=setTimeout(()=>load(),300);}});
document.addEventListener('keydown',e=>{
  if(e.key==='Escape')closeDrawer();
  if(e.key==='/'&&document.activeElement.tagName!=='INPUT'){e.preventDefault();$('#fProject').focus();}});
window.addEventListener('hashchange',()=>{
  const m=location.hash.match(/^#\/task\/(.+)$/);
  if(m)openTask(decodeURIComponent(m[1]));else if(!location.hash)closeDrawer();});
document.addEventListener('mouseover',e=>{const el=e.target.closest('[data-tip]');
  if(el)showTip(el);});
document.addEventListener('mouseout',e=>{if(e.target.closest('[data-tip]'))hideTip();});
async function copy(text){
  try{await navigator.clipboard.writeText(text);return true;}
  catch(e){const ta=document.createElement('textarea');ta.value=text;
    ta.style.position='fixed';ta.style.opacity='0';document.body.appendChild(ta);
    ta.select();try{document.execCommand('copy');}finally{ta.remove();}return true;}}
</script>
</body>
</html>"""
