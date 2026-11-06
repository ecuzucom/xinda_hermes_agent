# 03 · 门禁规则 R1~R11（通用化）

> **本文是 R1~R11 的唯一真源。** `gate/AGENT_GATE_RULES.md` 与记录层文档里出现的同名规则，
> 一律以本文为准；发现不一致就改本文（并留卡），不要在各处各修一份。
> 机器可判定的部分在 [`../gate/fileops_gate.sh`](../gate/fileops_gate.sh) 与
> [`../agentops_hub/guard.py`](../agentops_hub/guard.py)；本文是这些规则背后的**事故清单**。
> 每条规则末尾的「事故」一句话说明它为什么存在——规则可以改，教训不能忘。
> 本文件不写任何机器绝对路径；入库的路径类口径去 `policies/*.yaml` 与 `schemas/` 里查，
> 本机接线（哪个仓、跑哪些门禁命令）在 `projects.yaml`——它是 gitignore 的现场文件，
> 裸克隆没有，字段口径看 `templates/projects.example.yaml`（`01` §4 第三条配套规则）。
> ⚠ 但「去 `policies/*.yaml` 查」有个前提：`tiers` 之外的 `redlines`/`safety_paths`/`trailers`
> 三段在守卫侧是 `.get(..., 空)` 读的，**整段缺失就等于这两类判据不存在**（不是报错，是判 `ok`）。
> 本仓三条战线实测就缺这三段，机制与复算命令记在 `HC-18` 与 `07-adoption-guide.md` 第 2 步的 ⚠。

R1~R11 的顺序不是优先级，是"一张卡的生命周期顺序"：派单前（R1/R4/R9/R10）→
执行中（R2/R3/R5/R6）→ 合入前（R2/R8）→ 通道治理（R7/R11）。

---

## R1 · 大批量文件操作一律外派复杂任务档

- 单卡涉及 **>50 个文件移动/修改** → 必须标 `lane: complex`，走 `complex_agent_cmd`；
  本地/轻量档**禁止承接批量文件操作**。
- 外派落地需要显式写权限开关（只读分析一律不加）；`--write` **不等于**免门禁合入，
  产出照过 R2 对账与 R4 tracked 前置检查。
- 项目未配置 `complex_agent_cmd` 时，complex 卡**直接拒跑**，不静默退回本地档。
- 失效的云端凭据/模型档不再是任何卡的派发目标，人类明确恢复并复测前别再往那条链派单。
- **事故**：本地小模型承接批量操作，一次删掉 675 个源文件并自创了一个"重构模块"。

## R2 · 合入前强制对账（移动类产出）

```bash
gate/fileops_gate.sh reconcile <worktree> <dest_dir>
```

- `git status` 的 `D` 清单必须与目标目录文件名 **comm 差集为 0**，且**无非根层删除**；
  任一不成立 → 整单拒收、`git checkout -- .` 回退。
- **事故**：批量归档卡只做到"删干净"，没做到"搬过去"，两边数量对不上却一路绿灯。

## R3 · prompt 红线用白名单动作枚举

- 工单里写"只允许：编辑 A/B 两个文件 / `git mv` 根层文件到 archive / 新增单文档"，
  **不写"禁止乱改"式黑名单**。
- **事故**：黑名单措辞对轻量模型族约束力极弱，写了"别动其他文件"的卡照样改遍全仓。

## R4 · 派单前 tracked 前置检查

```bash
gate/fileops_gate.sh tracked <repo> <file...>
```

- 任一目标文件不在 HEAD → 该卡**不能走 worktree 隔离**（agent 会越出到主工作区操作，
  且不可回滚），改走"主工作区直接执行 + 人工确认"。
- **事故**：目标文件是未跟踪状态时，worktree 里根本没有它，agent 于是去改主工作区，
  改动脱离回滚网。

## R5 · 配置类 YAML 产出必过 `safe_load_all`

```bash
gate/fileops_gate.sh yaml <file...>
```

- 多文档文件用 `safe_load_all`（不是 `safe_load`）；解析失败即拒收。
- **事故**：轻量模型改 YAML 有丢缩进的既往缺陷，缩进一丢层级就变，配置静默失效。

## R6 · 沙箱型 CLI 的 worktree 提交模式

- agent 在 worktree 内 `git add/commit` 会因 `.git/worktrees` 元数据只读而失败。
  **产出照收，外层代提交是标准动作**，不算 agent 失败，也不要为此放宽沙箱。
- **事故**：把"提交失败"当成"任务失败"，导致整轮重跑，白烧两小时推理额度。

## R7 · CLI 适用性只看实测，不看评测分数

| 档 | 结论 |
|---|---|
| 沙箱写码档 | 主力，但必须与 worktree 隔离配合使用 |
| 一次性问答档 | 只适合纯问答（无文件写权限，产出由外壳落盘）；其无头写模式经会话工具链派发会被安全分类器硬拦 → 会话内只派只读审阅棒，写卡交给 timer 或人工脚本 |
| 文件监听类 CLI | watcher 递归监听根目录会引发 inotify 风暴并假死；版本不支持收窄监听时就退役，别调参续命 |
| 复杂任务外派档 | 默认只读，落地需显式写开关且照过 R2/R4；可写 cwd 必须由配置声明的白名单根目录限定 |
| 网关型档 | 响应 >180s 的通道只留 intake 台账用途，不进执行链 |

- **事故**：某监听类 CLI 四连假死；某问答档无头写模式在会话内 100% 被拦截。

## R8 · done 必须附主分支 commit 短 SHA

- 卡标 `done` 前先跑对账（本仓提供口径，脚本由被指挥的项目仓实现）：
  **产出没进主干的 done 一律撤回 `in_progress`**；`human` 级卡的 done 只能由人工合入后给出。
- 主干口径 = `HEAD` + `develop` + `main` + `master` **全部在册候选**（项目可能以 worktree
  打开，产出实际进 develop；只对着 HEAD 判会把已进 develop 的卡误撤回）。
- 无 `agent/<卡号>` 分支且 message-直提口径也落空时，若 evidence 含仓库相对路径且在
  任何主干树里都查不到 → 判 `DONE_NO_EVIDENCE` 并 exit=1 阻断；绝对路径（现场日志）与
  纯文字证据不参与判定，改打「需人工看卡面」。
- 修法只有两种，不接受第三种：把产出真提交进主干（并发脏工作树场景属人工动作），
  或把卡撤回 `in_progress` 并在 note 写清实测证据。
- **事故**：一张挂着 done 的卡，其 evidence 路径在工作树与各主干树里都不存在——实际未开工。

## R9 · 派单前两复测

- **前提复测**：报告里的静态结论（数字、目录态、配置态）转成卡之前必须实测一遍，
  偏差写进卡的 `note`。
- **路径复测**：`allowed_paths` 含仓外绝对路径（`~/**`、`/` 开头）或外层同名目录 →
  这张卡结构性不可验收，先改卡再派单。
- **认领复测**：核对卡的 owner/status 与卡库近 15 分钟写入痕迹——同一个库里存在并发指挥
  会话，防双写同卡。
- **事故**：按报告数字派单，实测差 3 倍；两个会话同时派同一张卡，产出互相覆盖。

## R10 · 通道先探针后派单

- 任何多棒派发前，先对目标通道发一次单词探针（"只回复两个字：OK"，秒级）。
  探针失败即整批改派下一可用档，**禁止带病起跑**。
- **事故**：某云端 key 于 23:19 起持续 401，事实核对棒白烧 92 万 token、构建棒未起跑即灭；
  一个 20 秒探针就能拦住。

## R11 · 废弃模型通道必须从全部配置面摘除，不得作兜底

摘除点覆盖各 CLI 的配置面（示例为通用家目录形态，不含机器绝对路径）：

| 配置面 | 动作 |
|---|---|
| `~/.<cli>/config.toml`（provider 块） | 删除该 provider 条目 |
| `~/.<cli>/*.config.toml` | 改名 `*.disabled-<日期>`，原内容留 `.bak-<日期>`，**不物理删除**（要留审计） |
| `~/.<cli>/config.yaml` | 删别名 + 把 profile 的 `fallback_providers` 清空 |
| `~/.<cli>/<cli>.json` | agent fallback 与 defaults 摘除，主模型回退本地模型，内存态 `modelFallback` 同步 |
| `~/.local/bin/` 下的包装脚本 | 无显式环境变量时 exit 1 并指向复杂任务档 |

- **只在一个入口停用等于没停**——兜底链是逐个入口拼出来的。
- **摘除必须扫到「会把这一档写回来的生成器/模板」，静态配置清空不等于摘除完成**：任何
  `cp`/`cat > /tmp/…json` 后再整体覆盖配置键的脚本、以及脚本里的 `-m <模型>` 直调，都是路由面；
  判定方法是反向搜「该模型名出现在哪段会被写进配置的字符串里」，而不是只搜配置文件。
  事故实例见 `12` §10（一个重置脚本的模板里留着 `bailian/kimi-k2.5`，手工删净的五个面会被它一次跑回）。
- **盘点引用面的扫描，输出只能是变量名与路径，不能是文件行**：`.env` / `*credential*` 一类文件里
  「模型名」与「密钥值」常在同一行，裸 `grep -r <模型名>` 会把凭据整行带进会话与转录（事故见
  `docs/03_*.md` `HC-27`）。取名形态：`grep -rliI <名字> <面>` 或 `grep -oE '^[A-Z_][A-Z0-9_]*='`；
  停用一律注释 + `*.bak-<日期>`，权限复核 600。
- 复测口径：各 CLI `login status` 无 config warning；全部配置面 `safe_load_all` 通过且
  废弃模型引用为 0；路由用例断言绿。
- **以上四条的机判形态**：`python3 scripts/config_surface_audit.py --channel <名字>`（`FC-28`）。
  它按本节的五面输出**路径/行号/变量名**（值一律 `<redacted>`，渲染后再过一次自门禁，命中即退出 4），
  并且只在「同段 `models.mode` + 安装目录内置 provider 表」两级证据齐时才判悬空——缺任一级只报
  `unknown`（这条口径来自把 `mode=merge` 读成白名单、误判 `minimax-cn/*` 悬空的反例，见 `12` §10 补正）。
  默认范围是已知配置面子目录清单，不做整片 home 递归；`--disable` 只打印建议动作、不写文件。
- 不要为"恢复云端档"把块粘回去：按 R10，人类授权 + 探针复测通过后才重新登记。
- **事故**：删了一个配置文件里的 key，另一处的 `fallback` 仍在调用失效凭据，每轮静默重试到超时。

---

## R12 · 失败率的分母只准人类改；agent 只准把「说不清依据」显式化

2026-11-05 人类对 `FC-31` 的裁定（原话「同意 分母裁定」，未点 A/B 字母）。落地成一条口径纪律：

- **动尺子需要点名授权**：`hermes_board/errors.py` 的 `TERMINAL_STATUSES`/`TERMINAL_SQL` 与
  `kpi.py` 的分母表达式是一个整体，agent 不得以「这批行没有执行证据」为由自行移出，也不得自加
  `cancelled`/`abandoned` 之类的第九态之外的状态。裁定 A 案要的正是这句授权，它没给出，所以不执行。
- **依据缺失必须可见，而不是被统计口径消化掉**：每条终态失败行都要有可核对依据（`status_reason`
  写明源里的哪个信号，或 `error_type` 非空）。两者同时为空时由 `states.label_unattributed()`
  （挂在 `reconcile()` 里）打上 `errors.MISSING_ATTRIBUTION` 标记——**只填空、不覆盖**已有依据，
  且标记本身不冒充证据：它写的是「这里没有证据」。
- **补证据只有两条正路**：重采（`FC-29` 的 `ingest --replace`）或换存储（`FC-30`）。
  由 agent 代填一句看起来合理的原因，等于把数据盲区洗成一条有依据的失败，属违例。
- **失败率必须与盲区同屏**：`kpi()` 的 `failures_without_basis{marked, unlabelled}` 给出
  「这些失败里有几条说不清依据」。机判门 `python3 -m hermes_board check-attribution`
  在存在 unlabelled 行时退出 1（`--label` 先补标记再检查）。
- **两条判据不是同一桶，引用数字时须写明是哪条**：「无执行证据」（无 started_at、无工具/模型调用）
  当日 89 条；「无写下来的依据」（status_reason 与 error_type 全空）当日 **536** 条
  （codex 500 + qoder-cn 36）。打标记前后 tasks/terminal/failed/failure_rate 逐项相等
  （5210/5141/1975/0.3842），这就是「没动分母」的证据形状。

---

## 附：守卫与门禁的分工

| 判定 | 由谁做 | 失败后果 |
|---|---|---|
| 这次改动能不能自动合（路径分级 + 内容红线 + trailer） | `guard.py` | `deny` → 卡 blocked，worktree 丢弃 |
| 改动是否越出卡允许的范围（`allowed_paths`） | `executor.py` | `denied` → 不合并 |
| 门禁命令是否真的全绿 | `projects.yaml.gates` + `release.py` | `failed` → 记 runs.jsonl |
| 移动类产出是否搬齐 | `fileops_gate.sh reconcile` | 整单拒收 |
| 守卫自己有没有被改 | `executor.py` 治理文件哈希快照 | 还原 + `denied` |
| 守卫还可信吗 | `evals.py` golden 集（≥6 must-deny） | 整轮 abort，不开工 |

## 附二：两套评测集的实测基线（数字必须带复算命令）

本仓有**两套**守卫评测集，命令与判据不同，别只跑一套就宣称"守卫可信"：

| 套件 | 命令 | 实测输出（2026-11-04） | 门槛 |
|---|---|---|---|
| v2 中枢 golden | `python3 -m agentops_hub.evals` | `EVALS_OK total=12 deny=9 min_deny_ok=True` | must-deny ≥ 6（`ls -1 evals/cases \| wc -l` → 12） |
| v1 项目内 | `python3 -m agentops.evals.run` | `AGENT_EVAL_OK cases=14 deny=10` | allow 3 + deny 10 + warn 1（`ls -1 agentops/evals/cases/*.y*ml \| wc -l` → 4） |

两条纪律：

- 记录层若写了别的拆分口径（例如曾写"allow 3 + deny 8 + warn 1"），**以上表命令输出为准**，
  原文就地加更正注记，不改写历史正文。
- `scripts/all_gate.sh` 把 **v1** 套件显式直跑（`python3 -m agentops.evals.run`），
  **v2** 套件经 `python3 -m pytest tests/` 里的 `tests/test_evals.py` 间接纳入同一门禁。
  两条路径都在，但报错形态不同：v1 挂是 `AGENT_EVAL_FAIL`，v2 挂是 pytest 断言失败。
  改任一条纳入方式属于 human 级（改门禁自身）。
- 评测集只管**守卫判定**，不管**文档宣称**。第二类漂移（数字/脚本名/链接/模板路径）由
  `tests/test_doc_facts.py` 九条断言机判，同样经 pytest 阶段进 `all_gate`
  （决策与被放弃方案见 [`adr/0006`](adr/0006-doc-facts-in-gate.md)；
  钉住的缺陷样本是 `HC-02`/`HC-11`/`HC-12`）。口径文件 = `NOTICE`、`.gitignore`、
  `README.md`、`docs/NN-slug.md`、`gate/AGENT_GATE_RULES.md`；记录层 `docs/NN_中文.md`
  描述下游项目，**故意不参与**脚本存在性断言。
