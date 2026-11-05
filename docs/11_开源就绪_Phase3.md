# 开源就绪 + 自我进化增强方案（hermes-agent / agentops-hub，2026-11）

> **层级**：本文件是**记录层时点快照**（某时刻实测 + 由此定的收口路径），不是规范层。
> 与规范层冲突时以 [`docs/03-gate-rules.md`](03-gate-rules.md)、
> [`docs/02-card-schema.md`](02-card-schema.md)、
> [`docs/07-adoption-guide.md`](07-adoption-guide.md) 为准（裁定口径见
> [`docs/adr/0005-doc-layering-single-source-for-rules.md`](adr/0005-doc-layering-single-source-for-rules.md)）。
> **本文所有数字旁边都跟复算命令**（[`docs/README.md`](README.md) §4 第 1 条铁律）；
> 数字变了先信命令输出，再回来就地加 ⚠ 注记，不改写历史正文。
>
> **位置说明**（2026-11-05 转正）：本文原落在根层 `doc/`（单数）当在制品草稿，现按记录层续号
> 搬进 `docs/11_开源就绪_Phase3.md` 并登记进 [`docs/README.md`](README.md) §2，自此受
> `test_every_doc_is_indexed_in_docs_readme` 与 `test_no_stray_markdown_is_tracked` 两条断言管辖
> （搬前若直接 `git add doc/…` 会被后者判红，转正两步见 §1 那句「要转正就两步」）。
> 隐私复算 `python3 scripts/check_privacy.py docs/11_开源就绪_Phase3.md` → 退出码 0
> （本机路径一律写成 `<ws>` 占位）。
>
> **实测时间**：2026-11-04 12:3x（本地时区），分支 `main`，`git rev-list --left-right --count origin/main...HEAD` → `0 2`（领先 2 个提交未推）。
>
> ⚠ **工作树在被并发写入（这不是免责声明，是本仓当下最大的发布风险）**：本文写作期间同一小时内测得
> `17 failed/221 passed/1 skipped` → `7 failed/231 passed/1 skipped` → `1 failed/239 passed/1 skipped` →
> **`bash scripts/all_gate.sh` → `ALL_GATE_OK`（`238 passed, 1 skipped`）** →
> **最后一次复算（定稿后追加）：`python3 -m pytest tests/ -q` 直接中断收集**——
> `agentops/loop/plan.py:252` 处于编辑中态，抛
> `IndentationError: expected an indented block after 'if' statement on line 251`，
> 连带 `tests/test_backlog_schema.py` / `test_example_fallback.py` / `test_preflight.py` 三个 `ERROR`
> （复算 `python3 -c "import agentops.loop.plan"`；`grep -n "waiting = waiting_cards" agentops/loop/plan.py`）。
> 期间落盘的改动：`agentops/loop/legion-backlog.yaml`、`agentops/registry.example.yaml`、
> `docs/adr/0007-runtime-state-example-fallback.md`、`docs/10_治本D_….md`（均 `??` 未提交），
> 隐私门那一行被改成 `<ws>` 占位，README/`docs/01`/`docs/02`/`docs/06`/`docs/07`/`lessons.example.yaml` 同步更新，
> 新增教训 `HC-13`/`HC-14`/`HC-15`。**截至本文定稿，这批改动全部未提交**
> （`git status --porcelain` → 24 个 `M` + 7 个 `??`（含本文所在 `doc/`），复算即此命令）。
> 因此三条纪律贯穿全文：① **BLOCKER 清单以"复算命令此刻的输出"为准，不以本文抄录的数字为准**；
> ② **发布对象是一个 commit SHA，不是工作树**（§5 步骤 1）；
> ③ **"绿"是有时限的**——同一份工作树在两分钟内可从 `ALL_GATE_OK` 变成"无法收集测试"，
> 所以 §5 的每一步都必须**就地重跑**，不许引用本文读数放行（这正是 §1 B0-2 选「完成并立刻提交」而不是「继续在工作树上叠改动」的原因）。
> 本文对已被并发修掉的项一律标注「已修（未提交）」并保留其修法与判据作为**回归哨兵**——
> 因为它们在提交前随时可能被回退，且开源发布要的是"钉在 SHA 上的绿"。

---

## 0. 一页结论（先看这七条）

| # | 结论 | 复算命令 | 落点章节 |
|---|---|---|---|
| 1 | 隐私门那一行**已在工作树内被并发修掉**（夹具改用 `<ws>`/`tmp_path` 占位），但**未提交**，且隐私门覆盖目录仍窄 | `python3 scripts/check_privacy.py tests` → `hits=0`；`python3 -m pytest tests/ -q` | §1 B0-1 |
| 2 | 半成品 diff 已自洽但**规模在涨**（定稿时点 `git status --porcelain` → 24 `M` + 7 `??`），最后一刻还出现"编辑中态导致 `pytest` 无法收集"；选「完成并**立刻一次提交**」而非「stash 分离」，**剩下的动作是提交，不是改代码** | `git status --porcelain`；`python3 -c "import agentops.loop.plan"`；`bash scripts/all_gate.sh` → `ALL_GATE_OK` | §1 B0-2 + 文首 ⚠ |
| 3 | 三项目全部 `enabled:false` 是**正确**状态；开启前有四类硬缺口（方言、双真源、policies 无红线、脏工作区） | `PYTHONPATH=. python3 -m agentops_hub.loop --check` → 4 条 FAIL 行 | §2 |
| 4 | 开源包目前**只有"克隆即用"这一条真路**：`pip install` 装出来的包按现有 README 命令跑不起来 | `python3 -c "import agentops_hub.util as u;print(u.hub_root())"` | §4.2 |
| 5 | 调度侧存在**容量超售**：两条互不知情的调度链名义日派发 9 卡，而编制配额是 ≤3 并行 + 单写者 | `sed -n '26,40p' docs/01_军团调度协议.md` + `grep max-cards bin/loop-runner` | §4.1 |
| 6 | 54/206 个入库文件仍写着内部战线真名（xinda/yiye/yudao/rosclaw/inspect_robot_ws/phpcode），而 `NOTICE` 宣称"business module names … deliberately excluded" —— **2026-11-05 人类裁定 `A+B，B 先行`，B 半边已落地**（`NOTICE` 反向宣称删除，README 加对外发布口径；判据「`NOTICE` 文案与实测自洽」成立），A 半边（登记面/策略面/记录面改名出仓）另卡执行，见 §1 B1-3 收口块 | `git grep -l -iE "xinda\|yiye\|yudao\|rosclaw\|inspect_robot_ws\|phpcode" \| wc -l` | §1 B1-3 |
| 7 | `priority` 的文档语义与代码排序**相反**，两种方言模板各写一头 → 开源前必须一处裁定 + 用例钉住 | `grep -n "priority" docs/02-card-schema.md templates/backlog.example.yaml agentops/loop/backlog.example.yaml` + `sed -n '92,94p' agentops_hub/plan.py` | §4.3 |
| 8 | **zip/tar 解包快照上门禁第 2 联必红**（`git archive` 不带 `.git` → 模板 5 条 `commit: HEAD` 全部不可解析），所以"新克隆即可复算"只对 `git clone` 成立 | `cd /tmp/snap && python3 -m pytest "tests/test_doc_facts.py::test_memory_check_is_green_on_the_example_template" -q` → `1 failed` | §1 B1-5 + §5 步骤 4 |
| 9 | `bin/oagent` 垫片无条件 `cd "$HERE"` + `--cwd` 缺省取 `os.getcwd()` → **经垫片启动的写根是本仓**，而 README 称 `oagent` 为"只读分析型 agent"（只有 `plan` 模式真只读） | `grep -n 'cd "\$HERE"' bin/oagent`；`grep -n "cwd = args.cwd or os.getcwd()" oagent/cli.py`；`grep -n "只读分析型" README.md` | §1 B1-6 + §4.2 |

---

## 1. 发布前 BLOCKER 清单

严重度：**B0**=门禁红，不修不可能绿；**B1**=发布后对外承诺即假承诺；**B2**=质量缺口，可与发布并行但要登记卡。

### B0-1 · 隐私门红：`tests/test_clone_bootstrap.py:119` 写死本机工作根 —— **状态：已修（未提交）**，本条留作回归哨兵

**当前复算**（2026-11-04 定稿时点）：

```bash
python3 scripts/check_privacy.py tests    # → hits=0（原命中行已改成占位）
python3 -m pytest tests/ -q               # → 该隐私门用例已绿
```

修法落在原建议的方向上（复算 `grep -n "demo_zy" tests/test_clone_bootstrap.py`）：
registry 侧夹具写 `<ws>/demo_zy`，projects 侧 `repo` 写成不带根的 `demo_zy`，
跨检函数收 `ws_root` 参数——**没有删任何用例**。

**修复前的逐字现象**（留档，一旦回退即按本节执行；`git log -p tests/test_clone_bootstrap.py` 可复算出该形态）：

```bash
python3 -m pytest tests/ -q                       # 唯一红：test_scanners.py::test_this_repo_passes_its_own_gates[tests]
python3 scripts/check_privacy.py tests            # → tests/test_clone_bootstrap.py:119  RULE=workspace-abs-path
```

**根因**：该行原先把 `repo` 写成绝对工作根路径。`scripts/check_privacy.py` 的
`workspace-abs-path` 规则命中 `/tools|/mnt|/opt/work|/workspace/<任意>/`（见该文件 `RULES` 与
`ALLOWED_ABS`——后者只放行 `/srv`、`/var`、`/opt/demo`、`/tmp/agentops-demo`），
而真实 `projects.yaml` 的 `repo` 又必须匹配 `schemas/projects.json` 的 `^/`，所以修法只能是
**"占位/临时根"而不是"相对化真配置"**。

**两种等价修法（落地形态按其中一种，不许删测试**——删测试就是把 `HC-09/HC-10` 的守卫原地拆掉）：

1. **已落地形态**：registry 侧夹具用 `<ws>/demo_zy` 占位，projects 侧夹具 `repo` 写不带根的 `demo_zy`，
   `cross_check()` 收 `ws_root` 参数（复算 `grep -n "demo_zy\|ws_root" tests/test_clone_bootstrap.py`）。
   ⚠ 该形态的成立前提：夹具只喂给 `cross_check`，**不经 `config.load_projects()` 的 schema 校验**——
   一旦有人把同一份夹具拿去 `Project(**item)`，`repo: "demo_zy"` 会被 `^/` 拒。
   这一条已由行内注释写明（复算 `grep -n "仓内相对形态" tests/test_clone_bootstrap.py`），
   后续若 `cross_check` 的比对字段变（现在只比 `id` + `backlog`/`ledger`），注释与用例要同步改；
2. **更稳形态（若将来夹具要过 schema）**：`repo` 用 `str(ws / "demo_zy")`，`ws` 就是各用例已有的
   `tmp_path`（`/tmp/pytest-of-*/…` 不命中任何隐私规则），既保持 `^/` 合法又不落本机根。

复算（两形态共用）：`python3 scripts/check_privacy.py tests` → `hits=0 rules=`；
`python3 -m pytest tests/test_clone_bootstrap.py tests/test_example_fallback.py -q` → 全绿。

**追加判据（防再犯，建议同时做）**：现有隐私门只扫 `OWN_DIRS`
（`tests/test_scanners.py` 的 `OWN_DIRS` 含 `tests`/`docs`/`policies`/… 不含 `agentops`、`registry.legion.yaml`）。
→ 把 `agentops`、`oagent`、`registry.legion.yaml`、`LICENSE`/`LICENSE-MIT` 加进 `OWN_DIRS + OWN_FILES`
（这是**放宽门禁覆盖**，不是放宽门禁本身，`-DskipTests` 一类不算）。复算：
`python3 -m pytest tests/test_scanners.py -q`。

### B0-2 · 工作树半成品的收口路径（二选一，不许悬着）—— **状态：代码/文档已自洽，缺"提交"这一步**

`git status --porcelain` 的项数**在本文写作期间一直在涨**（早期 14 `M` + 5 `??` → 定稿时点 26 `M` + 7 `??`；
复算 `git status --porcelain | grep -c '^ M'` 与 `… | grep -c '^??'`，别信下面这张表的行数）。
下表按**主题**归组（同一主题的多个文件合一行），覆盖到定稿时点为止的全部改动面；新出现的行按同法补：

| 变更 | 内容 | 是否自洽 |
|---|---|---|
| `M agentops/paths.py` | 新增 `example_path()` + `load_yaml_with_example()`；`load_yaml` 把裸 `ScannerError` 包成 `ValueError` | 是（`HC-09` 的修法本体） |
| `M agentops/loop/plan.py` / `M agentops/memory/check.py` / `M agentops/inventory.py` | 三个加载入口改用回退；`plan.main` 打 `BACKLOG_ERROR` 不甩 traceback；inventory 把「未接下游」从 drift 降为 notices；`plan.py` 正在加 `waiting_cards()`（`--next` 无卡时区分"等审批"与"真没活"） | ⚠ **定稿时点该文件处于编辑中态**：`agentops/loop/plan.py:252` `IndentationError`（`if task is None:` 块体还没缩进就位），连带 `pytest` 收集失败。**这是"完成路径"必须马上收网的直接证据** |
| `M agentops_hub/loop.py` | `check_all()` 捕获面加 `yaml.YAMLError`/`KeyError`，`projects.yaml` 自身读坏也出 FAIL 行 | 是（`HC-10` 本体，实测已把 §2 的 4 条缺口变成可读 FAIL 行） |
| `M agentops_hub/plan.py` | 加 `V1_ONLY_TOP_KEYS` + `_dialect_hint()`：文件级撞见 v1 已知字段时把裸 schema 报错升级为"方言冲突 + 改法" | 是（`HC-14` 的归因半段；裁定半段留给 `FC-07`） |
| `M scripts/legion_check.py` | 新增 `cross_check()`：registry.ledger ↔ projects.yaml.backlog 对账，启用位分叉=drift、停用位=warn | 是 |
| `M .gitignore` | 新增 `/data/` 与 `agentops/registry.yaml`（教训 `HC-13` 的反向判据：模板与入库真源不许被同一规则误伤） | 是 |
| `M README.md` | 「新克隆需手工 cp」段改成"加载器自带回退，只有 `projects.yaml` 要先铺"；passed 数 218 → 238 | 是（§4.1 的两行宣称已随之更新，**其余三行仍在**） |
| `M docs/02-card-schema.md` | §0 增第 4 条口径：v2 顶层 `additionalProperties:false` 使 v1 必填的 `scope` **文件级互斥**，实爆 = 中枢体检对项目台账覆盖 0/3（`HC-14`）；并把 `legion-backlog.yaml` 写进卡库位置表 | 是（但 `priority` 那句仍未修 → §4.3） |
| `M docs/07-adoption-guide.md` / `M docs/06-self-evolution.md` / `M docs/03_自我学习日志.md` / `M docs/04_军团台账.md` / `M agentops/memory/lessons.example.yaml` | 断口表 #1–#6 全部改"已修"并列钉住用例名、收 `HC-13`/`HC-14`/`HC-15`、台账视图与机器真源对齐、模板自指自洽复算 | 是（判据 `python3 -m pytest tests/test_doc_facts.py tests/test_clone_bootstrap.py -k "ledger or indexed or mirror" -q`） |
| `M docs/01-architecture.md` / `docs/01_军团调度协议.md` / `docs/03-gate-rules.md` / `docs/09-glossary.md` / `docs/README.md` / `docs/adr/README.md` / `docs/02_作战状态快照_Phase1.md` / `docs/05_待批卡方案简报.md` / `examples/robot-belt/README.md` | 规范层与索引随上面几刀同步（新增 `docs/10_治本D_….md` 要被 `docs/README.md` 索引，否则 `test_every_doc_is_indexed_in_docs_readme` 红） | 待复算：`python3 -m pytest tests/test_doc_facts.py -q` |
| `M tests/test_backlog_schema.py` / `M tests/test_plan.py` | 把双方言互斥、`_dialect_hint`、`waiting_cards` 口径钉成用例（含 `test_v1_scope_rejected_with_dialect_hint`） | 是（但当前因 `plan.py` 编辑中态而**收集失败**） |
| `?? agentops/registry.example.yaml` | 补 `HC-09` 第 2 条缺的 registry 模板 | 是 |
| `?? agentops/loop/legion-backlog.yaml` | FC-06 落地的框架卡库（v1 方言，现 `FC-01..07`；`FC-07` 是 `HC-14` 开出的**方言裁定卡**，`risk_level: human`、`status: backlog`、`approval` 记「无 signoff 不得开工」；`git check-ignore -v` 无输出 = 未被忽略规则命中） | 是 |
| `?? tests/test_clone_bootstrap.py` / `?? tests/test_example_fallback.py` | 把上述口径钉成用例（含 §3 的 ledger 镜像/不忽略两条） | 是（B0-1 已修） |
| `?? docs/adr/0007-runtime-state-example-fallback.md` | 把这批"运行现场不入库 + 加载器统一回退模板"收口成 ADR（引用 `HC-06/07/09/12/13/15`）| 是——**因此本文原先建议的"历史发布面 ADR"要改号 `0008`**（§5 步骤 6 已改） |
| `?? docs/10_治本D_真模型编辑真项目落地卡.md` | 治本 D 方案简报：三个硬阻塞（backlog 契约不兼容 / `oagent` 写根逃逸 / 门禁基线即红）——**本文 §1 B1-5/B1-6 与该文独立重合**，互为印证 | 是 |
| `?? doc/open-source-readiness-2026-11.md` | 本文（记录层快照，落在 `doc/`，不在 `docs/` 索引与 `OWN_DIRS` 扫描面内） | 是 |

**裁定：走「完成」路径，不走 stash 分离。** 理由三条，都可复算：

1. 这批改动把 `docs/07-adoption-guide.md` 断口表的 #1/#2/#3/#5 **全部关掉**（现状：
   `python3 -m agentops.loop.plan --check`、`python3 -m agentops.inventory`、
   `python3 -m agentops.memory.check` 在裸克隆上不再崩栈；`agentops_hub.loop --check`
   不再抛 `ScannerError`），而 README 与 `docs/README.md` §5 的承诺正是建立在"新克隆可跑"上；
2. 用例集与实现同一批落地，符合本仓 TDD 铁律（先 RED 后实现，`README.md` 「TDD 节奏铁律」段）；
   stash 分离会留下一条红的门禁和一个假 baseline；
3. 这批改动**不含任何本机绝对路径新增**（唯一违规是 B0-1 那一行，现已按占位形态修掉，复算
   `python3 scripts/check_privacy.py tests` → `hits=0`）。

**「完成」路径的动作序（顺序有依赖，不可并步；括号为定稿时点状态）**：

```bash
# 1) ✅ 已完成：B0-1 那一行改占位 → 隐私门绿
python3 scripts/check_privacy.py tests                    # → hits=0
# 2) ✅ 已完成：全量门禁在工作树上已绿（但"干净树"还不成立——见第 4 步）
bash scripts/all_gate.sh                                  # → ALL_GATE_OK（238 passed, 1 skipped）
# 3) ✅ 已完成：台账镜像一致（FC-06 引入的用例）
python3 -m agentops.loop.plan --file agentops/loop/legion-backlog.yaml --check
#    → 若报「台账视图缺少卡」，改 docs/04_军团台账.md 与 legion-backlog.yaml 对齐，不要改用例
# 4) ✅ 已完成（2026-11-05）：§4.1 表里那三行过期项同批修完并提交
#    - `scripts/all_gate.sh` 头注释「四联」→「五联」，并把五联清单写进注释本身
#    - README 的 `hermes_dispatch/`「cron 模板」宣称更正：该目录只有 profiles/ 三档，
#      排程真值表在 docs/01_军团调度协议.md、配置模板在 scripts/hermes_config.example.yaml
#    - README 的 `N passed` 禁用例面收口（本文件 §4.1 第 68 行，② 实施后实测否决 → 走 ①）：
#      `tests/test_doc_facts.py::test_readme_does_not_pass_off_a_stale_test_count`
#      断言 README 散文里不出现硬编码条数，且必须留下 `pytest -q --collect-only` 复算命令
#      （② 的当场对账把门禁拖到 459s，且对整树收集数会把并发在制品算进干净克隆的承诺里）
#    ⚠ 就地更正本文的一处口误：safe_commit.sh **不跑** secret_scan，它只做
#      「暂存区里有非本卡路径就警告」+ 强制显式 pathspec（HC-01）。
#      脱敏门是 all_gate 的第一联，提交前得自己跑（复算 `grep -n secret scripts/safe_commit.sh` → 无匹配）。
bash scripts/safe_commit.sh -m "<msg>" -- <显式路径>       # 禁止裸 commit / add -A
# 5) ✅ 复算 baseline 落在哪个 SHA：git rev-parse HEAD（后续发布只认这个 SHA）
git status --porcelain                                    # 必须为空才算"干净树上的绿"
```

**若人类司令否决「完成」路径**（例如认定 `legion-backlog.yaml` 的卡面还需评审），备选收口是
`git stash push -u -m "wip: HC-09/HC-10/HC-13/HC-14 收口（未完成）"` **整批**分离
（含 4 个未跟踪文件 + 本文所在 `doc/`；`-u` 必须带，否则新测试与两个新 YAML 留在树上门禁仍红），
然后发布只打 `HEAD` 的 tag——此时必须同时**回退**：`docs/07` 断口表 #1/#2/#3/#5 改回未修状态、
`README.md` 的"加载器自带回退"段改回"需手工 cp"、`docs/02` §0 第 4 条口径与 `HC-13`/`HC-14` 两条教训
标注为"未收编"，否则 §4 的事实校验会变成新的 `HC-02`（宣称跑在实现前面）。

### B1-3 · `NOTICE` 的脱敏宣称与入库现实相反（需人类裁定，不可由 agent 单方改）

```bash
sed -n '58,89p' NOTICE                              # Provenance 段（2026-11-05 收口后：承认代号保留、只排除源码/凭据/可寻址主机信息）
git grep -l -iE "xinda|yiye|yudao|rosclaw|inspect_robot_ws|phpcode" | wc -l   # 实测 >0，且分布在三个层
```

命中面（复算命令分三层，逐层数一次）：

- **规范层也脏**：`docs/02-card-schema.md`、`docs/05-ddd-tdd-method.md`、`docs/07-adoption-guide.md`、
  `docs/adr/000{1,2,6}*.md`、`gate/AGENT_GATE_RULES.md`、`agentops/evals/cases/*.yaml`、
  `agentops/guard/paths.example.yaml`、`agentops/loop/backlog.example.yaml`、
  `agentops/memory/lessons.example.yaml`、`agentops/upstream/registry.example.yaml`、`evals/cases/*.yaml`；
- **登记面**：`registry.legion.yaml`（三战线真名 + `known_gaps` 里写着"132 项他人脏变更"、
  "53 个 .flattened-pom.xml"、"2.4 万条 phpcode→archive"）；
- **策略面**：`policies/inspect-robot-ws.yaml`（`src/rosclaw/**`、`src/insp_fire_exec/**`）、
  `policies/xinda-zy.yaml`（`xinda-framework/…archunit`）、`policies/yiye-main.yaml`（`yudao-module-*/**`）；
- **记录面**：`docs/00_…`、`01_…`、`02_…`、`03_…`、`04_…`、`05_…`、`08_…`、`09_治本C…`（8 份全部命中）。

**这不是隐私门的漏判，是隐私门的规则面本来就窄**（`check_privacy.py` 只查账号名/家目录/工作根/内网地址/连接串，
不查业务模块名——见其 `RULES` 元组）。所以**任何"扫描器绿 = 可发布"的推论都不成立**，必须人类裁定三档之一：

| 档 | 动作 | 代价（可复算的判据） |
|---|---|---|
| A（推荐） | **登记面/策略面/记录面脱敏改名**：`registry.legion.yaml` 三分句换成 `<division-a/b/c>`，`policies/*.yaml` 三份换成中性样例（保留 tiers 结构与红线语义，模块名改 `src/<safety-module>/**` 形态），8 份记录层文档移入**不发布的 `release/` 分支或 `docs-private/`（gitignore）** | 移走记录层会断 `test_every_doc_is_indexed_in_docs_readme` 与全部 markdown 相对链接 → 必须同步改 `docs/README.md` 索引；规范层引用记录层处（`README.md` 第 5 行指向 `docs/08`）要改成"逐项目勘察事实清单不随开源发布" |
| B | **只改宣称**：把 `NOTICE` 的 "business module names" 一句改成诚实口径（"内部模块名以治理示例形态保留，不含任何源码/凭据/可寻址主机信息"），并在 `README.md` 顶部加一行"本仓含真实战线的目录名与门禁命令" | 零技术代价，但对外暴露客户/项目名——需要战线主人书面同意 |
| C | 先 A 的最小集：只脱 `policies/*.yaml` + `registry.legion.yaml`（这两份是"可被当成客户交付物"的），记录层留 B 口径 | 中间态，需登记一张 `confirm` 卡 |

**发布前判据**（不管选哪档都要成立）：
`python3 -c "import yaml,glob;[print(f,sorted((yaml.safe_load(open(f)) or {}).get('tiers',{}))) for f in glob.glob('policies/*.yaml')]"`
输出的路径模式里不再出现任何第三方/内部项目真名，或 `NOTICE` 文案与之自洽。

**收口（2026-11-05，人类裁定 `A+B，B 先行`）**：本门是 `human` 档，agent 不得单方选档；
上表 A/B/C 由战线主人在当日裁定，选择是**两档都要做、B 先落地**——理由与当日实况一致：
B 只让宣称与现实重新一致（1 个文件 + README 一行），而 A 是产品定位决策（做完开源仓就没有可复算的四战线实例），
不该在远端 CI 尚未落地（`FC-16`）、`registry`/`policies` 有并发写者的时候一次改完。

- **B 已落地**：`NOTICE` Provenance 段（第 58–89 行）删掉「business module names … deliberately excluded」这句反向宣称，
  改为「代号以治理示例形态保留；不含源码/配置/SQL/凭据/可寻址主机信息」，并写明 `check_privacy.py` 的 `RULES`
  **不查业务模块名**，所以「扫描器绿 ≠ 发布许可」这句话进了 `NOTICE` 本体而不再只存在于本文档；
  `README.md` 首段加「对外发布口径」引用块。当日复算：`git grep -l -iE "xinda|yiye|yudao|rosclaw|inspect_robot_ws|phpcode" | wc -l`
  → **64**（入库文件总数 236；本文件 §1 第 6 行的 54/206 是定稿时点快照，同一形状、数字已涨，按记录层口径不抹平）。
  判据「`NOTICE` 文案与实测自洽」成立 ⇒ §6 执行顺序第 9 行的 B 分支满足（该段行号会随本文增长，引用一律用「§6 第 9 行」而非行号）。
- **A 未落地，且明确不许顺手做**：改名面按当日分工只有 **5 个机器读物**
  （`registry.legion.yaml`、`policies/xinda-zy.yaml`、`policies/yiye-main.yaml`、`agentops/loop/legion-backlog.yaml`、
  零星 2 处）+ **16 份记录层散文**；真名换占位符要同时补 `*.example`、改 `docs/README.md` 索引、
  改 `README.md:5` 对 `docs/08` 的指向，并让 `legion_check`/`legion_preflight` 的 registry↔projects 比对继续成立。
  A 落卡时须带上这三条硬约束：① 不得在 `legion-backlog.yaml`/`docs/04` 有并发写者时改（`FC-11` 单写者）；
  ② 占位符化后 `bash scripts/all_gate.sh` 必须仍 `ALL_GATE_OK`，不许为过门放宽 `policies` 的红线语义；
  ③ 移走记录层属对外发布面的删除，须人类逐份点名，不由 agent 推断哪些「大概可以不出仓」。
- **两档都改不了的事实**：已发布历史里的名字永久在远端 `main`（`HC-24`），
  本收口只修将来提交，不宣称消除既有暴露。

### B1-4 · `state/` 会话转录与本机产物的"入包"风险（不是入库风险）

```bash
git check-ignore -v state/board.db            # → .gitignore:18:/state/（入库侧已安全）
du -sh state/board.db                         # 83M（`ls -l` 显示 86597632 字节），内含各 agent 会话转录
git ls-files state data | wc -l               # 0
```

**风险只在打包动作**：`zip -r hermes-agent.zip .` 或 `tar czf … --exclude` 忘记排除，
会把 86MB 会话转录（含真实项目路径、prompt 原文、可能的凭据尾部）一次性公开。→ 见 §5 的
**「只用 `git archive`，不许用文件系统打包」**硬性约束。
`/data/` 本轮已被 `.gitignore` 收下（`git check-ignore -v data/logs/team/agent_inventory.json` 有输出），
`state/reports/*.md` 同样落在 `/state/` 下。

### B1-5 · `git archive` 快照（zip/tar 解包，无 `.git`）里门禁第 2 联必红 —— 快照与 clone 是两个口径

```bash
rm -rf /tmp/snap && mkdir -p /tmp/snap
tar --exclude=./.git --exclude=./state --exclude=./__pycache__ -cf - . | tar -xf - -C /tmp/snap
cd /tmp/snap && python3 -m agentops.memory.check --file agentops/memory/lessons.example.yaml
#   → 5× FAIL L-0x: commit=HEAD 但仓库没有提交历史 + LESSONS_FAILED count=5
cd /tmp/snap && python3 -m pytest "tests/test_doc_facts.py::test_memory_check_is_green_on_the_example_template" -q
#   → 1 failed（同一根因，经 pytest 撞进五联的第 2 联）
```

**根因**（教训 `HC-15`，本文定稿期间由并发会话沉淀进 `docs/03_自我学习日志.md:26`，上面两条命令是本文的独立复现）：
入库模板 5 条教训的 `commit:` 全填字面量 `HEAD`，而 `agentops/memory/check.py::_head_sha()` 靠
`git rev-parse HEAD` 取值；快照分发没有提交历史 → `head == ""` → 每条都判
`commit=HEAD 但仓库没有提交历史`（`check.py:52-54`）。
**"复算命令"的成立前提（一份有历史的 git 工作树）此前从未写进判据**——这正是 §5 必须区分
"`git clone` 验证" 与 "zip 解包验证" 的原因：前者绿、后者必红，而 README 的承诺是"新克隆即可复算"。

**三种收口（选一种，不许三处各写一半）**：

1. 模板里 `commit: HEAD` 换成**发布 tag 对应的短 sha**（发布时由人替换）。代价：把 `HC-02` 的数字漂移风险请回来，
   所以必须同时给 `tests/test_doc_facts.py` 加一条"sha 是 7–40 位十六进制且 `git cat-file -e <sha>^{commit}` 可解析"的断言；
2. `_head_sha()` 在无提交历史时接受字面量 `HEAD`（**改判据 = human 档**，且削弱"每条教训钉在一次真实提交上"的原意，
   要同文写明例外只限 `*.example.yaml`，不许波及现场 `lessons.yaml`）；
3. **发行口径写死为 `git clone`**：README/发布说明只给 clone 命令，zip/tar 只作离线归档并明写"解包态不承诺门禁可跑"，
   §5 步骤 4 的"解包后复跑 `all_gate.sh`"降级为只对 clone 生效（本文 §5 已按此口径加 ⚠）。
   不改任何判据、当天就能发布 → **推荐先走 3，把 1/2 开成卡**（建议编号 `FC-14`）。

### B1-6 · `bin/oagent` 垫片把默认写根指到本仓，而 README 称 `oagent` 为"只读分析型 agent"

```bash
grep -n 'cd "\$HERE"' bin/oagent                              # 第 7 行：无条件切到本仓根
grep -n "cwd = args.cwd or os.getcwd()" oagent/cli.py         # 第 105 行：--cwd 缺省 = 当前目录
grep -n 'if mode == "auto"' oagent/tools.py                   # decide()：auto 下非 dangerous 一律 allow
grep -n "只读分析型" README.md                                 # 第 45 行的对外宣称
```

**事实链**：`bin/oagent` 先算 `HERE=<仓根>` 再 `cd "$HERE"` + `export PYTHONPATH=$HERE`，
于是**经垫片启动的会话默认写根就是 hermes-agent 本体**；`oagent run` 的 `--cwd` 缺省取 `os.getcwd()`（`cli.py:105`，帮助文本同口径）；
`oagent/tools.py::classify()` 对 `write_file/edit_file` 的越界写入只判成 `mutating`（不是 dangerous），
而 `decide()` 在 `mode == "auto"`（`--yolo` 等价写法）下对非 dangerous 一律 `allow`
→ **"只读"只在 `plan` 模式成立**（`decide()` 的 plan 分支确实 deny 掉非只读工具）。
`agentops_hub/executor.py:129` 虽把 `cwd=worktree` 传给 `run_cmd`，**垫片会覆盖它**
（`docs/10_治本D_真模型编辑真项目落地卡.md` §0 第 2 条独立核实了同一结论，并把它列为"真模型直接编辑真项目"的三个硬阻塞之一）。

**为什么是发布问题而不只是实现问题**：开源后这条路径对外可见、可复制——外部用户照 README 跑
`bin/oagent run … --yolo` 最坏会改到发行仓自身（本仓既往红线：本地模型批量操作删过 675 个源文件，见 `policies/` 红线与 `HC` 序列），
而对外宣称写的是"只读"。**宣称与能力不符即假承诺**（同 `HC-02` 一族）。

**收口（二选一即可发布，第 2 条更稳）**：

1. 文案对齐能力：README/`docs/09` 把"只读分析型"改成"权限模式 `ask/auto/plan`，默认 `ask`；只有 `plan` 等价只读"，
   并写明 `--yolo`/`--mode auto` 的写根与越界判定口径；
2. `bin/oagent` 去掉无条件 `cd "$HERE"`（只设 `PYTHONPATH`），并在 `--cwd` 缺省时**拒绝启动**、要求显式给目录；
   改 `oagent` 行为属安全面 → 一张 **`human`** 卡（建议编号 `FC-13`），
   反向用例断言 `Session.create` 收到的 cwd 不等于仓根（`oagent/cli.py:40,75` 两处都要钉）。

### B2-7 · 社区文件缺失，且其中一个是门禁的"待办"

```bash
ls CONTRIBUTING.md SECURITY.md 2>&1           # 两者都不存在
python3 -m pytest tests/ -q -rs 2>&1 | grep SKIPPED
#   SKIPPED [1] tests/test_scanners.py:193: CONTRIBUTING.md 尚未落地
```

- `CONTRIBUTING.md`：被 `tests/test_scanners.py` 的 `OWN_FILES` 点名（**它一旦被创建，就会自动进入
  secret/privacy 两道闸的扫描范围**），并被 `NOTICE` 第 42 行引用为
  "none may be contributed to it (see CONTRIBUTING.md)" —— 目前是指向不存在文件的断链。→ **必须建**（建了那条 skip 就转 pass）。
- `SECURITY.md`：本框架的安全面是真实的（`fire_exec` 联锁、safety 阈值、profile ACL、guard 越界拦截、
  自动闭环的 human 档拒绝），且 `README.md` 「安全声明」段已经在讲纵深防御 → **必须建**（漏洞报告渠道 + 受支持版本 + "凭据不进 issue"口径）。

> ⚠ **2026-11-05 就地注记（不改写上面的历史正文）**：两文件已按 §4.4 要点建成入库，
> 上面那条 `ls` 与 `grep SKIPPED` 的读数自此失效——复算以命令此刻输出为准：
> `ls CONTRIBUTING.md SECURITY.md` → 两个文件都在；
> `python3 -m pytest tests/ -q -rs` → `SKIPPED` 那一行消失（§6 第 5 行判据达成）；
> `python3 scripts/check_privacy.py CONTRIBUTING.md`、`python3 scripts/secret_scan.py .` → 退出码 0 / `SECRET_SCAN_OK`。
> `SECURITY.md` 里刻意不写下游战线的联锁名（§6 第 9 行的脱敏裁定仍是 human 档，未批）。
- 二者内容见 §4.4 的骨架要点。

---

## 2. 三项目 `enabled:false → true` 开启检查单

`projects.yaml` 是**本机接线**（`.gitignore:27`，真源 `templates/projects.example.yaml`），
所以本节的修改**不进开源发布**，但每一判据的命令都在库里。

### 2.0 先看当下的真实读数（这就是为什么它们是 `false`）

```bash
PYTHONPATH=. python3 -m agentops_hub.loop --check
python3 scripts/legion_check.py
python3 scripts/legion_preflight.py
```

定稿时点实测（本文写作期间本机 `projects.yaml` 被并发修过一次：`xinda-zy.backlog`
已从 md 报告改指 `<ws>/xinda_zy/xinda-consume/agentops/backlog.yaml`，
所以下面第一条读数里 xinda 的失败原因从"md 不是 YAML"变成了"方言互斥"，
`legion_check.py` 也从带 1 条 `LEGION_WARN` 变成无 WARN——**这两项都是本机接线的修复，不入库**）：

```
FAIL inspect-robot-ws backlog: backlog 契约校验失败 @ <root>: Additional properties are not allowed ('scope' was unexpected)
FAIL xinda-zy backlog: backlog 契约校验失败 @ <root>: Additional properties are not allowed ('scope' was unexpected)
FAIL yiye-main backlog: backlog 契约校验失败 @ <root>: Additional properties are not allowed ('scope' was unexpected)
FAIL yiye-main lessons: [Errno 21] Is a directory: '<ws>/yiye-main/agentops/lessons'
CHECK_FAILED projects=3 evals=12 deny=9
LEGION_OK divisions=3 drift=0
  [inspect-robot-ws] BACKLOG_OK staged=1 / [xinda-zy] BACKLOG_OK staged=0 / [yiye-main] BACKLOG_OK staged=0
PREFLIGHT_OK divisions=3
```

⚠ **定稿前复算有增量**（并发 agent 同日把"报错归因"补上了）：三条 `FAIL … backlog:` 现在各自带一句
`—— 方言冲突：\`scope\` 是 v1 战役方言的文件级必填，v2 中枢卡库请把它换成 \`project: <id>\`（… risk=human，不要改 schemas/backlog.json）`，
实现是 `agentops_hub/plan.py` 的 `V1_ONLY_TOP_KEYS` + `_dialect_hint()`，钉住用例
`tests/test_plan.py::test_v1_scope_rejected_with_dialect_hint` / `test_check_all_surfaces_dialect_hint`
（复算 `PYTHONPATH=. python3 -m agentops_hub.loop --check | head -3`）。
**FAIL 条数与结论未变（仍是 3 条 + 1 条 directory），只是从"裸 schema 报错"升级成"带改法的报错"**——
这正是 §3.5 回流增强第 1 条想要的形态：失败信息里直接写清"下一步该做什么"。
裁定卡也已开：**`FC-07`（`risk_level: human`，`status: backlog`，`approval` 记「无 signoff 不得开工」，
`agentops/loop/legion-backlog.yaml:172`，复算 `grep -n "id: FC-07" agentops/loop/legion-backlog.yaml`）**。
所以 §2.1 Q1 现在不是"要不要选方言"的建议，而是**已有人类档卡承接、等 signoff**的状态。

**读数的含义**（这条比任何单点修复都重要）：v1 侧 `plan --check` 三条战线**全绿**，
v2 中枢侧三条**全红**，且失败原因相同——不是台账写坏了，是**文件级方言互斥**：
v2 `schemas/backlog.json` 顶层 `additionalProperties: false` 且只认 `version/updated/project/tasks`，
而 v1 必填 `scope`（复算：`python3 -c "import json;print(json.load(open('agentops/schemas/backlog.json'))['required'])"`）。
该口径已被写进规范层 `docs/02-card-schema.md` §0 第 4 条（教训 `HC-14`），
并给出裁定档：**"三份台账换文件头 vs 放宽 v2 顶层"属 `risk=human`，未裁定前不许动 `schemas/backlog.json`**。
所以 §2.1 的 Q1 不是"要不要选方言"的建议，而是**中枢对项目台账当前覆盖率为 0/3** 的事实（`HC-14` 原话）。

**双真源这一项（曾经实爆，本机已修，但机制必须记住）**：修 `projects.yaml` 之前，
`python3 scripts/legion_check.py` 输出过
`LEGION_WARN xinda-zy: 卡库双真源——registry=…/xinda-consume/agentops/backlog.yaml / projects.yaml=…/测试破冰_W0_尝试报告_20261103.md`。
关键口径：**warn 只因 `enabled:false`**；`cross_check()` 对启用位把同一分叉判成 **drift → 第 4 联门禁直接红**
（复算：`python3 -m pytest tests/test_clone_bootstrap.py -k cross_check -q`；
现况复算：`python3 scripts/legion_check.py` → `LEGION_OK divisions=3 drift=0` 且无 WARN 行）。
所以开启 `enabled:true` 之前，Q2 必须是**无 WARN**，不是"有 WARN 但先开着"。

### 2.1 通用七问（三项目逐条打勾，任一未过就不许置 `true`）

| # | 问题 | 复算命令 | 判据 |
|---|---|---|---|
| Q1 | **方言选对了吗**：`projects.yaml.backlog` 指向的卡库必须是 v2 中枢方言（`schemas/backlog.json`：ID `^T-[A-Za-z0-9_-]+$`、13 必填含 `priority`、`lane` 事实必填、**顶层只认 `version/updated/project/tasks`**） | `PYTHONPATH=. python3 -m agentops_hub.plan --file <backlog> --check`；根级键差异复算 `python3 -c "import json;print(json.load(open('schemas/backlog.json'))['properties'].keys(), json.load(open('agentops/schemas/backlog.json'))['required'])"` | 现网三条 ledger 全是 v1 方言（`AG-*`/`XD-*`/`YY-*` + 根级 `scope`，复算：`grep -m3 "^  - id:" <backlog>`）→ 中枢体检**三条全红且原因相同**（`'scope' was unexpected`，教训 `HC-14` / `docs/02-card-schema.md` §0 第 4 条）。**要么继续留 v1 tick 链、`enabled:false`（`docs/07` 第 -1 步第一条正路），要么补 `priority`+`lane`、把文件头换成 `project: <id>`、并换 `T-` 前缀 ID 迁 v2**。`docs/02` §0 已把"三份台账换文件头 vs 放宽 v2 顶层"定为 `risk=human` 裁定项，并已开 `FC-07` 承接（§2.0 末注）——**未裁定前不许动 `schemas/backlog.json`**；不存在"直接指过去"的第三条路 |
| Q2 | **卡库路径与 registry 一致吗**（单一真源） | `python3 scripts/legion_check.py`（需先有 `projects.yaml`） | 无 `LEGION_WARN`/`LEGION_DRIFT` |
| Q3 | **台账本身此刻契约合规吗**（tick 首跑不挂） | `python3 scripts/legion_preflight.py` | `[<id>] BACKLOG_OK`，且 `staged=` 读数在阈值内（`agentops/checks/staged_load.py` 阈值；复算 `python3 -c "import sys;sys.path.insert(0,'.');from agentops.checks import staged_load as s;print(s.staged_entries('<repo>'))"`） |
| Q4 | **gates 是"几秒必过"的接线证明吗** | `cd <repo> && <gate 命令>` 逐条手跑 | `docs/07` 第 1 步：第一条门禁的用途是证明接线，不是证明质量。含网络/交互的命令一律挪出 `gates` 走 `human` 卡（`docs/07` 踩坑表第 2 行） |
| Q5 | **超时与 lane 自洽吗** | `python3 -c "import yaml;d=yaml.safe_load(open('projects.yaml'));[print(p['id'],p.get('gate_timeout'),p.get('agent_timeout'),p.get('local_agent_timeout')) for p in d['projects']]"` + `sed -n '124,126p' agentops_hub/executor.py` | 现网**三条都没写 `local_agent_timeout`**（`schemas/projects.json` 有该字段；`config.Project` 默认 600，执行侧口径是 `lane: complex` 用 `agent_timeout`、local 用 `proj.local_agent_timeout or proj.agent_timeout`）。开启时必须显式写它并按单条 gate 实测最长耗时设值，且 `agent_timeout` ≥ 最长 gate ×2——否则 3600s 的复杂档上限与 `docs/04` §3「跨项目并行 ≤3」的配额一起构成 §4.1.1 的超售 |
| Q6 | **policy 完整吗**（三档 + 写法红线 + safety + trailer） | `python3 -c "import yaml,glob;[print(f,sorted(yaml.safe_load(open(f)).keys())) for f in glob.glob('policies/*.yaml')]"` | 对照 `templates/policies.example.yaml` / `policies/demo.yaml`：现网 `policies/inspect-robot-ws.yaml`、`xinda-zy.yaml`、`yiye-main.yaml` **只有 `tiers`，缺 `redlines`/`safety_paths`/`trailers`** → 违反 `docs/07` 自检清单「至少一条红线是写法级的」，且 `docs/06` §5 的"假绿灯"模式失去反制。开启前逐项目补 ≥3 条写法级红线（`-DskipTests`/`--no-verify`/阈值归零 至少一条能注入即红），并 `python3 -m agentops_hub.evals` 复跑 |
| Q7 | **主工作区干净吗 + 是独立 git 根吗** | `git -C <repo> status --porcelain \| wc -l`；`git -C <repo> rev-parse --show-toplevel` | `agentops_hub/executor.py:82`「主工作区有未提交改动，自动闭环拒绝开工」是**刻意设计，不许绕过**（`docs/07` 踩坑表第 1 行）。实测：inspect 12 项、xinda-consume 132 项（`HC-05`：HEAD 不可独立编译）、yiye-main **11,278 项**（`docs/08` §3 写的是 35,149 项，**数字已漂**，发布前按 `docs/README` §4 就地加 ⚠ 注记 + 复算命令，不改写原文）。人工分批提交并打 tag 是开启的前置动作，属人类司令权限（`docs/04` §1 第 7 行） |

补充两条**只有本项目会踩**的：

- `yiye-main.lessons` 现指目录 `agentops/lessons`（Q 判据里 `FAIL … Is a directory`）→ 改成该目录下真实
  `lessons.yaml`；顺带 `docs/06` §2.1 的「正式·v2 = `projects/<pid>/lessons.yaml`」口径要求它落在 hub 侧，注意别两边各留一份。
- `xinda-zy` 的 `repo` 是 `<ws>/xinda_zy/xinda-consume`，而 **cron workdir 是外壳目录 `<ws>/xinda_zy`**
  （`docs/01` 四条 cron 表第 2 行 ⚠）。开启中枢前必须让这两个根的 `git rev-parse --show-toplevel` 都指向 `xinda-consume`，
  否则 worktree 与回滚会殃及外层（`config.assert_repo`）。

### 2.2 逐项目开启检查单（勾选式，命令已填好真值）

**inspect-robot-ws**（基线最绿，`docs/08` 战法 1「原地手术」）

- [ ] Q1：决定方言。它已有 14 张 done 卡在 v1 tick 链上（`docs/01` 第 8 行）→ **推荐保持 v1，中枢位仍留 `enabled:false` 观察**；若要开中枢，先做一张 `confirm` 方言迁移卡（`docs/07` 第 -1 步）
- [ ] Q2/Q3：`python3 scripts/legion_preflight.py` → `[inspect-robot-ws] BACKLOG_OK`（实测已过）
- [ ] Q4：`cd <repo> && bash ci/static.sh`（当前 532 passed 口径，见该仓 commit `ef01fe6` 信息，**以实跑为准**）+ `python3 -m agentops.loop.plan --check`
- [ ] Q5：`gate_timeout: 900` / `agent_timeout: 1800` 已在 `projects.yaml`；补 `local_agent_timeout: 300`
- [ ] Q6：`policies/inspect-robot-ws.yaml` 补 `redlines`（至少 `--no-verify` + `safety_config.yaml` 阈值抬高两条）+ `safety_paths`（`src/rosclaw/src/safety_validator.cpp`、`src/insp_fire_exec/**`）+ `trailers`；复算 `python3 -m agentops_hub.guard --repo <repo> --policy policies/inspect-robot-ws.yaml --staged --json | head -40`
- [ ] Q7：12 项脏变更由人分批提交打 tag；**注意 `docs/08` 硬约束第 2 条**——`ci/static.sh`、`.gitignore`、`src/insp_evidence/package.xml`、`tests/static/test_safety_keys.py` 是他人 WIP，不得动、不得 stash；另注意 15 个兄弟 worktree 共用一个 `.git`（卡面必须写目标 worktree 与分支）
- [ ] 特有坑 `HC-06`：他人 staged 的 `.gitignore` 里 `test/` 规则会静默吞包内测试 → 开启前 `git -C <repo> check-ignore -v tests/<某包内测试>` 逐条确认
- [ ] 派单链唯一性：`docs/01` 缺口第 1 条——`scripts/agent_loop_tick.py` 的 `BOARD = "inspect-robot-ws"` 是硬编码常量、无 `--board`/环境变量入口。**参数化它是一张 `confirm` 卡**，不许临时改现场（复算 `grep -n "^BOARD" scripts/agent_loop_tick.py`）

**xinda-zy**（战法 2「试点先行 + 先补证据缺口」）

- [x] Q2：`projects.yaml.backlog` 已从 md 报告改指 `<ws>/xinda_zy/xinda-consume/agentops/backlog.yaml`（本机接线，与 registry 对齐）→ `python3 scripts/legion_check.py` 现无 WARN（复算即此命令）。**注意这是本机修好的，不入库**，换机器要重做
- [ ] Q1：该 ledger 现为 v1 `XD-01..04`（`grep -m4 "^  - id:"`）+ 根级 `scope:` → 迁 v2 需补 `priority`/`lane`、把文件头换成 `project: xinda-zy`，且 ID 换成 `T-XD-*`（`schemas/backlog.json` pattern；两种方言不许混在一份 YAML，`docs/02` §0 口径第 2 条；文件级互斥见 §0 第 4 条 / `HC-14`）
- [ ] Q3：`python3 scripts/legion_preflight.py` → `[xinda-zy] BACKLOG_OK staged=0`（实测已过）
- [ ] Q4：**第一条 gate 不能是 `mvn -o -q validate -N` 之外的那条**——`${revision}`+flatten 互锁使 `docs/08` 表"必须显式 `-Drevision` 否则 validate 都失败"。registry 记的实跑配方是 `mvn -o -s <settings> -Djacoco.skip=true -pl <module> surefire:test（-Xmx1g）`；**禁止正规 `mvn install`**（`HC-04`：会重写 53 个被跟踪的 flatten 产物污染他人工作区）
- [ ] Q5：`gate_timeout: 1800` / `agent_timeout: 3600` 已有；补 `local_agent_timeout`
- [ ] Q6：`policies/xinda-zy.yaml` 补 redlines（至少"在门禁脚本里跳测试"一条）；`agentops/guard/paths.yaml` **该战线完全缺失**（只有 example，`docs/01` v1 接入第 2 步 ⚠、`docs/08` 战法 4）→ 军团化派单前必须先按 `DDD_BLUEPRINT` C1–C14 落一份真实路径分级，否则 agent 写任何路径都不会被判越界
- [ ] Q7：132 项脏变更含**未跟踪的 `domain/aggregate/**`**，被已跟踪类引用 → HEAD 不可独立编译（`HC-05`），先由人落定；开启中枢前跑一次 `mvn -o -q validate -N` 与 `git -C <repo> rev-parse --show-toplevel` 确认根
- [ ] profile 缺口：`docs/04` §1.1 —— 该战线卡若含 `architect`/`coordinator`/`documenter` owner，`hermes_dispatch/profiles/` 只有 engineer/reviewer/readonly 三份，按"缺 profile 即失败"（`docs/01` 不变式 3）落地前必须补 profile 或显式改派

**yiye-main**（战法 3「先立门禁再动刀」）

- [ ] Q1：ledger 是 v1 `YY-00/01/01.5/02/03`（同上），子卡 `.N` 形态在 v2 pattern 下**不合法** → 迁移需重编号
- [ ] Q3：`legion_preflight` 已过（`BACKLOG_OK staged=0`）
- [ ] Q4：现 `gates` 只有 `python3 -c "import yaml; yaml.safe_load(open('agentops/loop/backlog.yaml'))"`（YAML 语法校验，不是构建门禁）→ 开启前补 `docs/agent/BUILD_BASELINE` 真值表所要求的第一条"几秒必过"命令（`docs/08`：HEAD compile RED、全套测试从未跑绿、**零可执行架构规则** ⇒ 第一阶段只允许 (a) 只读建档 auto 卡与 (b) 建门禁本身卡，重构卡一律 `blocked`）
- [ ] Q5：`gate_timeout: 1800`/`agent_timeout: 3600`；补 `local_agent_timeout`；注意 JDK21/Maven3.9.9 与工程声明 jdk8 不符（`registry.legion.yaml` known_gaps 第 2 条，诊断在途 `YY-01`）
- [ ] Q6：`policies/yiye-main.yaml` 补 redlines（`@Disabled` 175 处/80 文件 → 必须有一条写法级红线盯"新增 skip/Disabled"，判据见 `agentops_hub/guard.py::test_weakening`）
- [ ] Q7：**11,278 项脏工作区**，其中 2.4 万条 `archive/phpcode` 暂存重命名是他人的（`agentops/checks/staged_load` 实弹拦过 `STAGED_LOAD_BLOCKED staged=23931`，见 `docs/04_军团台账.md` FC-05 evidence）→ 清理已由人类主人落定部分（该仓 commit `b125e058`），剩余范围外项**留其主人，不代裁**
- [ ] `lessons` 路径修正（见 §2.1 补充第 1 条）

**开启动作本身（三条共同）**：`enabled` 由 `false` 改 `true` 是**人工提交**，
并且改完立刻复算 `bash scripts/all_gate.sh`（第 4/5 联会因 `legion_check.cross_check` 把 warn 升 drift 而可能变红——
这正是它该有的行为，别去删对账）。

---

## 3. 自我进化闭环增强：把「本次四项目重构方案文档」变成 loop.py 可消费的任务卡

这里的「方案文档」指记录层的三件套（复算：`ls docs/0[058]*.md docs/09_*.md`）：
`docs/08_四项目勘察事实清单_Phase2.md` §4（四条战法 + 四条硬约束）、
`docs/05_待批卡方案简报.md`、`docs/09_治本C_lane并发改造卡.md`，
外加本轮 DDD/TDD 裁定（`docs/05-ddd-tdd-method.md` 是方法真源，不是卡源）。
**它们今天已经是"半机器可读"的**——`docs/04_军团台账.md` 就内嵌了围栏块 YAML，
但 `plan --check` 校验不到它（这正是刚收口的 `FC-06`，机器真源现已落在
`agentops/loop/legion-backlog.yaml`——今天里面是 `FC-01..07`，其中 `FC-07` 是 `HC-14` 开的 `human` 档方言裁定卡；
复算 `python3 -m agentops.loop.plan --file agentops/loop/legion-backlog.yaml --check` → `BACKLOG_OK tasks=7 status={'done': 5, 'backlog': 1, 'in_progress': 1}`）。
所以增强方向不是"再写一篇更好的文档"，而是**把文档里每一条战法钉成一张可校验的卡，并让台账文档降级为它的生成视图**。

### 3.1 落点选择（先回答"这张卡进哪个卡库"）

| 内容性质 | 落点 | schema / 校验命令 |
|---|---|---|
| 跨战线/框架演进（战法 4「三项目共同第一张卡」、方言迁移、tick `BOARD` 参数化、cron 超售治理） | `agentops/loop/legion-backlog.yaml`（入库 v1 方言） | `agentops/schemas/backlog.json`；`python3 -m agentops.loop.plan --file … --check` |
| 单战线执行卡（战法 1/2/3 各自的第一个切片） | 各项目仓内 `agentops/loop/backlog.yaml`（v1，tick 链）或 `projects/<id>/backlog.yaml`（v2，中枢链） | v1/v2 按 §2.1 Q1 的方言裁定；复算 `python3 -m agentops_hub.plan --file … --check` |
| 从失败/驳回里长出来的教训 | `projects/<pid>/lessons.yaml`（v2 正式轨）+ `agentops/memory/lessons.yaml`（v1） | `schemas/lessons.json`；`python3 -m agentops_hub.loop --check` 的 lessons 段 |

### 3.2 字段映射规则（文档 → 卡；每条都可由 grep 得到，不靠手抄）

| 卡字段（13/12 必填，见 `docs/02-card-schema.md` §1） | 从文档哪里取 | 取法纪律 |
|---|---|---|
| `id` | 战线前缀 + 序号 | v1 用 `^[A-Z]{2,4}-[0-9]{2,3}(\.[0-9])?$`（`AG-/XD-/YY-/FC-`）；v2 用 `^T-[A-Za-z0-9_-]+$`；子卡 `.N` |
| `objective` | `docs/08` §4 第 N 条战法的祈使句首句 | ≥8 字符；写成"动词 + 单一边界"，一卡一边界（`NOTICE` 里 openrewrite 那条机制引用的落点） |
| `inputs` | 该战法段落引用的**真实存在**的文档/文件路径 | **只准填 grep 实测结果，禁止转录文档数字**（`HC-02` 铁律，`README.md` 任务卡法典表第一行）；复算：`python3 -c "import yaml,os;d=yaml.safe_load(open('<backlog>'));print([p for t in d['tasks'] for p in t['inputs'] if not os.path.exists(p.split('（')[0])])"` 必须 `[]` |
| `constraints` | `docs/08` §4「军团调度的硬约束」四条 + 战法段内的"禁止"句 | 白名单动作枚举（`docs/03-gate-rules.md` R3），不写"别乱改"；他人 WIP 清单逐条原文抄入（不得动/不得 stash/不得覆盖） |
| `acceptance` | 战法段的"第一张卡是什么"对应的**一条可机判命令** | `mvn -o -s <settings> -pl <module> surefire:test`、`bash ci/static.sh`、`plan --check` 这类无人值守命令；`-DskipTests`/`@Disabled` 不算证据（R 系列 + `docs/06` §5"假绿灯"） |
| `evidence` | 产物落盘路径 | 必须可复算，形如 `agentops/runs/<CARD>/gate-results.md`（`docs/06` §1 四件套；`README.md` TDD 铁律段） |
| `allowed_paths` | 战法的 `### 边界（观察）` 小节 + 该项目 `policies/<id>.yaml` tiers 的 confirm 档 | 越界即 `denied`；仓外绝对路径结构性不可验收（`docs/07` 踩坑表末行，R9） |
| `risk_level` / `owner` / `approval` | `docs/08` §4 每条战法末尾的风险陈述 + `docs/04` §1.1 映射表 | `RosclawNode`/`FireExec` 所在路径 ≥`confirm`；聚合搬迁属 DDD 口径 → `architect`；`human` 级 `approval` 非空否则校验失败（`plan.validate`） |
| `priority` | 战法的波次顺序（登记/止血 → 边界 → 聚合 → 沉淀） | ⚠ **代码按"数字大者先出队"**（`agentops_hub/plan.py:92-93`、`agentops/loop/plan.py:100-101` 都是 `-int(priority)`），而 `docs/02-card-schema.md:52` 与 `templates/backlog.example.yaml:8` 写的是"越小越急"。见 §4.3 —— **裁定前先按代码语义写数值，并把这条口径写进卡 `constraints`**，否则抽出来的卡会被静默反序执行 |
| `depends_on` | 战法 3 的"重构卡 `blocked` 直到建门禁卡完成"这类句 | id 必须存在于同一卡库、不得成环（`plan._assert_acyclic`）；依赖未 done 就不许开工（`docs/04` §3 第 3 条） |
| `lane`（v2） | `docs/03-gate-rules.md` R1：>50 文件批量 → `complex` | 缺省 `local`；复杂档未配 `complex_agent_cmd` 时**拒跑不降级**（`docs/adr/0003`） |
| `script`（v2 可选） | dry-run 假执行序列 | 让 `--dry-run` 只选中带 `script` 的卡（`docs/07` 第 3 步末段），首批卡至少一张要带它才能演练闭环 |

### 3.3 具体卡样例（可直接粘进 `agentops/loop/legion-backlog.yaml`，取法逐条可复算）

**编号纪律（本样例自身就踩过一次，正好当反面教材）**：卡号**不许凭印象起**。
本文初稿把这张卡编成 `FC-07`，而 `FC-07` 已被并发落盘的**方言裁定卡**占用
（`risk_level: human`、`status: backlog`、`approval: "待人类裁定（无 signoff 不得开工）"`；
复算 `grep -n "id: FC-07" agentops/loop/legion-backlog.yaml` + `grep -n "FC-07" docs/03_自我学习日志.md`）。
重复 id 在**同一卡库内**会被顶回来（`agentops/loop/plan.py:55-57`、`agentops_hub/plan.py:70-72`
都是 `raise ValueError(f"任务 id 重复: {dup}")`），但**跨文件不查**——所以 v1/v2 两个卡库撞号是静默的。
起号前先复算：`grep -rhn "id: FC-" agentops/loop/*.yaml docs/04_军团台账.md | sort -u`。

下例已改为未占用的 `FC-08`，并实测过三步（贴法本身不会把卡库写坏，三步都在 `/tmp` 里跑，不碰工作树）：

```bash
# ① 把下面围栏块（含卡片本体）存成 /tmp/fc08_draft.yaml，前面补三行文件头
printf 'version: "1.0"\nupdated: "2026-11-04"\nscope: test-draft\n\ntasks:\n' > /tmp/fc08_draft.yaml
#   ……再把围栏块里的 "  - id: FC-08 …" 整段追加进来（编辑器粘贴即可）
python3 -m agentops.loop.plan --file /tmp/fc08_draft.yaml --check
#   → BACKLOG_OK tasks=1 status={'backlog': 1}

# ② 追加进真实卡库（同一 tasks: 列表末尾）后整体校验
cp agentops/loop/legion-backlog.yaml /tmp/append_FC-08.yaml
sed -n '/^  - id: FC-08/,$p' /tmp/fc08_draft.yaml >> /tmp/append_FC-08.yaml
python3 -m agentops.loop.plan --file /tmp/append_FC-08.yaml --check
#   → BACKLOG_OK tasks=8 status={'backlog': 2, 'done': 5, 'in_progress': 1}

# ③ 反证：把 id 改回 FC-07（已被占用的号）→ 被顶回来，不是静默并存
sed -i 's/id: FC-08/id: FC-07/' /tmp/append_FC-08.yaml 2>/dev/null || true
python3 -m agentops.loop.plan --file /tmp/append_FC-08.yaml --check
#   → BACKLOG_ERROR: 任务 id 重复: ['FC-07']
```

```yaml
# 抽自 docs/08_四项目勘察事实清单_Phase2.md §4 战法 4（三项目共同第一张卡）
  - id: FC-08
    objective: 为 xinda_zy 与 yiye-main 各落一份真实 agentops/guard/paths.yaml，使 guard 越界判定在这两条战线生效
    inputs:
      - docs/08_四项目勘察事实清单_Phase2.md
      - agentops/guard/paths.example.yaml
      - policies/xinda-zy.yaml
      - policies/yiye-main.yaml
    constraints:
      - 只新增两份 paths.yaml，不动 example 模板，不动三项目业务源码
      - 路径模式按各项目 DDD_BLUEPRINT/MODULE_REGISTRY 真源逐目录重写，禁止复制他处 tiers
      - 未登记路径默认 confirm（宁可多一次评审）
    acceptance:
      # v2 中枢侧守卫显式吃 --policy；v1 战役侧不吃（POLICY_PATH 固定 agentops/guard/paths.yaml，
      # 复算：grep -n POLICY_PATH agentops/guard/guard.py + python3 -m agentops.guard --help）
      - "PYTHONPATH=. python3 -m agentops_hub.guard --repo <ws>/xinda_zy/xinda-consume --policy policies/xinda-zy.yaml --staged --json"
      - "PYTHONPATH=. python3 -m agentops_hub.guard --repo <ws>/yiye-main --policy policies/yiye-main.yaml --staged --json"
      # 目标项目侧（v1 装到项目仓的 agentops/guard/paths.yaml 真落上了，判据是不再打回退告警）：
      #   cd <项目仓> && python3 -m agentops.guard --repo . --staged --json 2>&1 | grep -c GUARD_POLICY_FALLBACK → 0
      - "python3 -m agentops_hub.evals"
    evidence:
      - agentops/runs/FC-08/gate-results.md
    risk_level: confirm
    owner: architect
    status: backlog
    approval: "待人类司令批准：本卡是 xinda/yiye 军团化派单的前置洞（docs/08 战法 4）"
    allowed_paths:
      - "agentops/**"
    depends_on: []
    priority: 95
```

（同法可再抽出：`FC-09` 方言迁移卡（§2.1 Q1，**前置是 `FC-07`**——那张 `risk_level: human` 的方言裁定卡
已由 `HC-14` 开在 `agentops/loop/legion-backlog.yaml:172`，本卡只在裁定落地后动手）、
`FC-10` tick `BOARD` 参数化卡（`docs/01` 缺口 1）、
`FC-11` cron 超售治理卡（§4.1）、`FC-12` priority 口径裁定卡（§4.3）。
每张卡的 `inputs` 必须指到**该文档里真实存在的小节**，用 §3.2 的 `inputs` 存在性复算脚本判空。）

### 3.4 抽取脚本（文档 → 卡骨架，落 `scripts/plan_to_cards.py` 前先在 tmp 里试）

不新增依赖（`README.md` 第 32 行"v1 核心闭环，Python，无第三方依赖"；中枢只 pyyaml+jsonschema）。
建议的最小实现口径：

```python
# 读 markdown 的 "### " 小节 → 产骨架 dict → 交给 agentops_hub.plan 的 schema 校验
# 关键约束（写死在脚本里，不留给运行时判断）：
#   1. 只产 status: backlog、risk_level: confirm 的骨架（抽取本身不是授权开工）
#   2. acceptance/evidence 一律填 "NOT_RUN"，脚本不臆造命令——臆造即假绿灯
#   3. 产出后必须立刻跑 plan.validate()（v1 或 v2 按 --dialect 选），不通过就不写文件
#   4. 输出文件路径必须在 allowed_paths 白名单内，且不得覆盖既有卡库
```

**为什么坚持"骨架 + 人补 acceptance"**：`docs/06` §5 的模式库第一条就是"文档宣称 vs 实测漂移"，
让 LLM 从散文里编门禁命令 = 把 `HC-02` 重新生产一遍。R9「派单前两复测」要求
`inputs`/`allowed_paths` 落单前现场复测，脚本做不到复测，人能做到。

### 3.5 让闭环真的消费这些卡（四步接线，每步一条命令）

```bash
# 1) 机器真源校验（新卡入库前）
python3 -m agentops.loop.plan --file agentops/loop/legion-backlog.yaml --check
# 2) 人读视图同步（否则 test_ledger_doc_mirrors_every_card_in_machine_truth 红）
#    —— 该用例判据：docs/04_军团台账.md 里必须能查到每张卡的 `id: FC-xx`
python3 -m pytest tests/test_clone_bootstrap.py -k ledger -q
# 3) 选卡与工单（确认闭环会按预期出队，尤其 priority 方向）
python3 -m agentops.loop.plan --file agentops/loop/legion-backlog.yaml --next
PYTHONPATH=. python3 -m agentops_hub.plan --file projects/<id>/backlog.yaml --next
# 4) 全链路演练（不合并、不派单）
PYTHONPATH=. python3 -m agentops_hub.loop --project <id> --dry-run --no-llm
```

**回流侧（闭环 → 文档 → 下一批卡）**：`docs/06` §2 的双轨今天只覆盖"运行失败"（`runs.jsonl`
的 failed/rolled_back/denied → `state/<pid>/lesson_candidates.jsonl` → 自动补 `T-LC-*` 用例卡 →
`lessons.promote()`）。增强建议两条，都不改安全边界：

1. **候选轨加一个"文档事实失败"来源**：`tests/test_doc_facts.py` 一旦红（链接断、脚本名漂移、
   模板自指失败），把失败断言名写成候选条目入 `lesson_candidates.jsonl`，走同一条晋升轨（
   `docs/06` §2.1 的"pinned 必须能查到真实存在**且已被 git 跟踪**的守卫文件或测试"，`HC-06`）。
   复算：`python3 -m pytest tests/test_doc_facts.py -q`。
2. **周报增加"未成卡的战法条目数"**：`agentops_hub/report.py` 现在从 `runs.jsonl` 聚合（
   `docs/06` §3 三条口径之一：KPI 只能由数据复算，不许手写）。加一个纯只读指标 =
   「记录层文档里祈使句小节数 − 卡库里已登记卡数」，用来暴露"方案越写越厚、卡却不动"这一类
   自我进化停滞。实现要求：只在 `report.py` 里数，不落新文件，不新增依赖。

**两条不许动的边界**（`docs/06` §2 原文，增强必须绕开它们）：候选不许自动晋升为策略/权限/安全阈值；
dry-run 记录不得回流为候选（自喂闭环会让系统越来越自信而事实未变）。

---

## 4. 开源包质量

### 4.1 README 事实校验（逐条，含 cron 模板超售专章）

| README 位置 | 宣称 | 实测 | 裁定动作 |
|---|---|---|---|
| 第 68 行 | `238 passed, 1 skipped`（原写 `218`，本文写作期间已被并发同步为 238；仍标"2026-11-04 快照，以 pytest 实跑为准"） | `python3 -m pytest tests/ -q` → `238 passed, 1 skipped`（skip=`CONTRIBUTING.md 尚未落地`）；**而 `tests/test_doc_facts.py` 的判据 token 里没有 passed 数**（复算：`grep -c "passed" tests/test_doc_facts.py` → `0`） | 数已对上一时点，但**无人守**：下一次加卡就漂。二选一：① 删掉具体数只留两条命令；②（推荐，符合 ADR-0006）把 `r"\d+ passed"` 纳入 `test_readme_baselines_match_recomputed_commands` 的断言面，与 `pytest --collect-only -q` 末行数对账。留数不进门禁 = 下一次 `HC-02`。**⚠ 2026-11-05 实施回执**：② 先按字面落地过，两条实测把它否掉——(a) 该断言嵌套跑一次 `pytest --collect-only`（全量 import `tests/`）把 `test_doc_facts.py` 从 ~30s 拖到 **459s**，慢到没人重跑的门禁等于没有门禁；(b) 对账口径必须是**入库文件**（定量：`git ls-files 'tests/*.py'` 收集 415，整树 425，差的 10 条来自并发 agent 尚未入库的在制品），否则 README 一碰就假红。故最终走 ①：README 只留 `--collect-only` 复算命令、不留具体数，判据改为可机判的 `tests/test_doc_facts.py::test_readme_does_not_pass_off_a_stale_test_count`（散文里出现硬编码 `N passed` 即红）。 |
| 第 63 行 | 「脚本头注释写四联是旧数」 | `head -3 scripts/all_gate.sh` 仍写「四联」，实际 5 步 | 改 `all_gate.sh` 头注释为「五联」（这是**注释与实现漂移**，不是判据漂移；`test_referenced_scripts_exist_in_this_repo` 管不到它） |
| 第 50 行 | `hermes_dispatch/  # cron 模板 + profile ACL（…三档）` | `git ls-files hermes_dispatch` 只有 `profiles/{engineer,reviewer,readonly}.yaml`——**没有任何 cron 模板**。真实模板在 `systemd/*.{service,timer}` + `bin/install-timers`，cron 提示词档在记录层 `docs/01_军团调度协议.md` §「v1 战役档的最小接入」 | 要么补 `hermes_dispatch/cron/` 模板（连同下面 §4.1.1 的超售修正），要么把该行改成「profile ACL + 指向 `systemd/` 与 `docs/01_军团调度协议.md`」。**当前状态 = 幽灵承诺**（`HC-11` 同族，只是 doc_facts 只查 `scripts/*` 存在性，查不到"目录里有什么"） |
| 第 12 行 | 「hermes cron 每工作日 tick 推进 **≤2 卡**」 | 提示词档/tick 脚本档是**每 tick ≤1 张**（`docs/01` 不变式 2；`scripts/agent_loop_tick.py` 顶部边界"每 tick 最多建一张卡"）；"≤2 卡"是中枢 `--max-cards 2` 的口径（`docs/04` §3 第 2 条） | 两条链的口径必须分开写。建议原文改为「tick 每工作日每战线 ≤1 卡；中枢 `--all --max-cards 2` 每项目每轮 ≤2 卡」 |
| 第 5、141 行 | 指向 `docs/08`；"发布脱敏由三门把关" | `docs/08` 存在 ✅；三门 `secret_scan.py`+`check_secrets.py`+`check_privacy.py` 存在 ✅，但 `all_gate.sh` 只直接跑 `secret_scan.py`，另两门是**经 `tests/test_scanners.py` 间接进门禁**（`OWN_DIRS/OWN_FILES` 参数化） | README 加一句「另两门经 pytest `test_scanners.py` 纳入 all_gate，覆盖目录以 `OWN_DIRS` 为准」，免得读者以为 `all_gate.sh` 里有三条扫描 |
| 第 87–108 行 | 新克隆需手工 `cp` 四个模板 → **已就地改为**"v1 三个加载器自带回退，只有 `projects.yaml` 要先铺" | 复算：`python3 -m agentops.loop.plan --check` 在裸克隆上 → `BACKLOG_FALLBACK` + `BACKLOG_OK`（不再 `FileNotFoundError`）；`python3 -m agentops.inventory` → `REGISTRY_FALLBACK` | ✅ 已同步（本轮并发修完）。**剩余动作**：`docs/07` 断口表 #1/#2/#3/#5 的状态列与这段是否逐条一致（复算 `grep -n "已修\|待修\|~~" docs/07-adoption-guide.md \| head`），以及 `docs/03_自我学习日志.md` 的 `HC-13`/`HC-14` 是否已标 `pinned` 且指向被 git 跟踪的用例（`docs/06` §2.1 的 `HC-06` 判据） |

#### 4.1.1 cron 模板的容量超售（本方案专列一节，因为它是发布即扩散的对外承诺）

**在册调度面**（复算：`sed -n '26,40p' docs/01_军团调度协议.md`、`cat systemd/*.timer`、`grep exec bin/loop-runner`、`grep -n "ExecStart" systemd/agentops-loop.service`）：

| 链 | 时点 | 名义吞吐 | 锁 |
|---|---|---|---|
| hermes cron ×3 战线 tick | `15 9 / 30 9 / 45 9 * * 1-5` | 每工作日 3 卡（每 tick ≤1） | 仅脚本档有 flock；**`xinda_zy`/`yiye-main` 无 `host/` → 只能跑提示词档 = 无 flock、无同名卡去重**（`docs/01` 缺口第 2 条） |
| hermes cron 周复盘 | `0 20 * * 0` | 1 份周报 | — |
| systemd `agentops-loop.timer` | `*-*-* 03:30` → `bin/loop-runner` → `agentops_hub.loop --all --max-cards 2` | 每轮 **3 项目 × 2 = 6 卡** | `state/loop.lock`（flock，抢不到 `LOOP_BUSY` 退出码 3） |
| systemd `agentops-selfupdate.timer` | `Sun 04:30` | 升级链 | 无 |

**超售结论（三条，逐条可复算）**：

1. **日名义派卡数 9（03:30 的 6 + 早 9 点的 3），而编制配额是「跨项目并行 ≤3 路、单写者」**
   （`docs/04` §3 第 1/2 条）。03:30 与 09:15–09:45 两条链**不共用同一把锁**
   （`state/loop.lock` 只管中枢；tick 的 flock 在项目 `data/logs/` 下且只有 inspect 一条战线装了脚本档），
   同一份 `backlog.yaml` 会被两条链同时读写 → 正是 `docs/04` §3 补充"卡库 15 分钟写入痕迹"要防的双写，
   也是 R9 的场景。
2. **间隔 15 分钟 < `agent_timeout` 1800–3600 秒**：三条 tick 之间名义错峰 15/30 分钟，
   但一张卡的 agent 上限是 30–60 分钟 ⇒ 第二条 tick 触发时第一条大概率仍在跑；
   `03:30` 那轮 6 卡 × 3600s 上限 = 最长跨到 `09:30`，把 `Sun 04:30` 的 selfupdate（其 timer 注释自称
   "避开 03:30 闭环"）**包进重叠窗口**——运行时升级与派卡并发，正是该注释声明要排除的情形。
3. **提示词档没有去重**：`agent_loop_tick.py` 的 `SKIP_EXISTING`（同名卡跳过）在 xinda/yiye 上不存在，
   所以"重复 tick 重复派同一张卡"没有代码兜底，只有 `backlog` 状态机（`planned` 不再被
   `select_next` 选中）承担——而 `select_next` 认 `backlog`/`planned` 两态，**`in_progress` 的卡才不会被重选**，
   因此提示词档必须显式把卡推到 `in_progress`，否则超售直接变成重复派单。

**修正建议（开源前落地为 `FC-11` 卡，模板改法即可对外发布）**：

- 把两条链的**分工写死并互斥**：cron（v1 战役链，tick 派单）与 systemd timer（v2 中枢链，闭环执行）
  **同一项目只允许启用一条**；`templates/` 里给两份可选模板 + 注释"二选一"，
  README/`docs/01` 的"两条命令不要都跑"（现已存在于 `docs/01` 第 100 行）升格为模板文件里的硬注释。
- tick 间隔 ≥ `agent_timeout`（或把 `agent_timeout` 拆成 `local_agent_timeout` 短档 + 复杂卡不进 tick 窗口）；
  战线 tick 时刻改为 `15 9 / 45 9 / 15 10`，把周日的 selfupdate 推到 `22:00`（远离 03:30 与 20:00 复盘）。
- 在 `systemd/agentops-loop.service` 与 `agent_loop_tick.py` 之间加**同一把跨链锁**：
  最小实现 = tick 启动前 `flock` 中枢 `state/loop.lock`（拿不到就 `LOOP_BUSY` 退出 0，不排队不报错），
  判据用例：`python3 -m pytest tests/test_loop.py -q` 新增一条"锁被占用时 tick 静默退出"。
- 提示词档必须显式声明"只选 `status: backlog` 且先把卡置 `in_progress`"，或在项目侧补齐 `host/` 脚本档
  （`docs/01` 缺口 1、2 的根治），并把 tick 的 `BOARD` 参数化（`--board`/环境变量）。

### 4.2 `pyproject.toml` 的 include 范围（真阻塞：装出来的包跑不了 README 的命令）

```bash
cat pyproject.toml            # [tool.setuptools.packages.find] include = ["agentops_hub*","hermes_board*"]
git ls-files '*.py' | sed 's#/.*##' | sort | uniq -c
```

现 include **只含 `agentops_hub*` 与 `hermes_board*`**。缺的四类，每一类都会让 README 的对外承诺在
pip 安装路径上落空：

| 缺口 | 后果（可复算） | 修法 |
|---|---|---|
| **`agentops`（v1 整包，8 个 `__init__.py`）** | `python3 -m agentops.evals.run` / `-m agentops.loop.plan --check` / `-m agentops.memory.check` / `python3 -m agentops.inventory` 全是 README 与 `all_gate.sh` 第 1/3 联的承诺入口 → 装完即 `No module named agentops` | include 加 `"agentops*"`；或在 README 明确「v1 不随 wheel 发布，只随源码克隆」 |
| **`oagent`（只读分析 agent）** | README 目录段列了它、`bin/oagent` 是 `python3 -m oagent` 的垫片，装完包后 `import oagent` 失败（`bin/oagent` 靠 PYTHONPATH 还能活，但 `[project.scripts]` 里没有它 → 装包用户拿不到入口） | include 加 `"oagent*"`，并补 `oagent = "oagent.cli:main"` 到 `[project.scripts]` |
| **数据文件（`schemas/`、`policies/`、`evals/cases/`、`templates/`、`gate/`、`scripts/`）** | `agentops_hub/util.py::hub_root()` 在无 `AGENTOPS_HUB` 时回退到 `dirname(agentops_hub)/..` = **site-packages**，于是 `util.p("schemas","backlog.json")`（`load_schema`）与 `util.p("evals","cases")`（`evals.py:25 CASES_DIR`）在装好的包里指向不存在的路径 → `agentops_hub.loop --check`、`python3 -m agentops_hub.evals` 直接 `FileNotFoundError` | 两条路选一条并写进 README：① `package-data`（把 `schemas/*.json`、`evals/cases/*.yaml`、`policies/*.yaml` 打进 `agentops_hub` 包内 + 改 `hub_root()` 优先探测包内数据）；② **明确"源码仓库发行，不提供 pip 安装可用态"**（更诚实，也更符合"中枢状态根由 `AGENTOPS_HUB` 决定"的现有设计）。推荐 ② + README 一句「`pip install -e .` 只用于拿到 CLI 垫片，判据命令请在克隆根目录跑」 |
| **元数据** | 无 `readme = "README.md"`（PyPI 长描述空）、无 `license` 字段（PEP 639）、无 `license-files`、无 `[project.urls]`、无 `keywords`/`classifiers`；`version = "0.1.0"` 而仓库已有 40+ 提交与 ADR 体系 | 补 `readme`、`license = "Apache-2.0 AND MIT"`、`license-files = ["LICENSE","LICENSE-MIT","NOTICE"]`、`[project.urls]`（Homepage/Repository/Issues）、`classifiers`（含 `Development Status :: 4 - Beta`，如实标注） |

另两条包质量建议（B2 级，登记卡即可）：

- **SPDX 头缺失**：`git grep -l -E "SPDX-License-Identifier" -- '*.py' | wc -l` → `0`（107 个 tracked py）。
  双许可 + `docs/adr/0001` 的按目录切分，**用 SPDX 头把切分变成机器可判**（`agentops/**` → `MIT`，
  `agentops_hub|hermes_board|oagent/**` → `Apache-2.0`），比 README 散文可靠。
- **`.gitignore` 与 `sdist`**：没有 `MANIFEST.in`，`python3 -m build` 的 sdist 内容 = setuptools 默认集，
  与"克隆即通"的判据集合不一致 → 若决定发 PyPI，加 `MANIFEST.in`（`include LICENSE LICENSE-MIT NOTICE README.md` +
  `recursive-include schemas templates policies evals gate scripts tests *.json *.yaml *.sh *.md *.py`）并以
  `bash scripts/all_gate.sh` 在解包后的 sdist 里复跑一次为判据。

### 4.3 `priority` 口径冲突（开源语义级缺陷，必须裁定 + 用例钉住）

```bash
sed -n '92,94p' agentops_hub/plan.py            # sort key 含 -int(t.get("priority",0)) → 数字大者先
sed -n '100,102p' agentops/loop/plan.py         # 同一方向
sed -n '52p;93,98p' docs/02-card-schema.md       # "数字越小越急"；§4 "priority(卡) > priority(dep)"（自身即矛盾）
sed -n '8p' templates/backlog.example.yaml       # "依赖更紧急、数值更小"
grep -n "priority:" agentops/loop/backlog.example.yaml | head -4   # 100/80/70/60 —— 按"大者先"排的
```

事实：**两种方言的 `select_next` 都按 priority 降序出队（大者先）**，而 v2 模板与规范层文档写的是
"越小越急"，v1 模板与现网 `legion-backlog.yaml`（90/95/85/70）按"大者先"排。
新读者按文档写卡 → 拿到与预期相反的执行顺序，且**没有任何用例能发现**（现有 priority 断言只测依赖合法性）。

裁定动作（一张 `confirm` 卡 `FC-12`，owner `coordinator`，因为它是契约不是实现）：

1. 定真源：`docs/02-card-schema.md` §1 该行改为
   「`priority` int，**选卡按数字降序（大者先出队）**；v1 值域 0..100、v2 值域 0..9（两份 schema 的 `maximum` 不同，复算 `grep maximum schemas/backlog.json agentops/schemas/backlog.json`）」；
2. 同步 `templates/backlog.example.yaml` 的注释与数值（否则 `docs/README.md` §4 第 3 条"改文档必须同步改模板"破防）；
3. 加用例钉住方向：`tests/test_plan.py`（v1）与 `tests/test_loop.py`（v2）各加一条
   「两张无依赖卡，priority 大者被 `select_next` 选中」——复算 `python3 -m pytest tests/test_plan.py tests/test_loop.py -q`；
4. 依赖与 priority 的相容约束（§4）按代码事实重写：`depends_on` 已由
   `select_next` 用 `dep not in done` 机器保证，**与 priority 无关**，文档别把两件不同的事写成一件。

### 4.4 `CONTRIBUTING.md` / `SECURITY.md`：需要，且要点已定（不要写成通用模板）

- **`CONTRIBUTING.md` 必需**（三重理由：`tests/test_scanners.py` 的 `OWN_FILES` 已点名它、
  `NOTICE` 第 42 行已引用它、本仓的贡献规则是**真门槛**不是客套）。要点（每条都能指回现有真源，不复述）：
  1. 贡献前必读 `docs/README.md`（两层文档 + 真源优先级）与 `docs/03-gate-rules.md`（R1~R11 唯一真源，
     `gate/AGENT_GATE_RULES.md` 只是指针，`docs/adr/0005` 裁定）；
  2. 一条硬门禁：`bash scripts/all_gate.sh` → `ALL_GATE_OK`，且**不得**用 `--no-verify`/`-DskipTests`/
     `skip` 换绿灯（`docs/06` §5"假绿灯"）；
  3. 不得提交：本机绝对路径 / 账号名 / 内网地址 / 凭据形态字符串 / **任何运行现场文件**
     （`projects.yaml`、`state/`、`data/`、`agentops/loop/backlog.yaml`、`agentops/memory/lessons.yaml`、
     `agentops/guard/paths.yaml`、`agentops/registry.yaml`）——判据 `git check-ignore -v <文件>`；
  4. **不得贡献任何第三方项目代码**（yudao/ruoyi-vue-pro 等只在 `NOTICE` 机制级引用，Apache-2.0 §4(d) 口径）；
  5. 改 `schemas/`、`policies/`、`evals/cases/`、`agentops/guard/**` = 改契约/改门禁 → 必须 human 档评审
     （`docs/07` 第 2 步"守卫自身的定义文件必须在 human 档"，本仓自己的 `policies/demo.yaml` 同理适用）；
  6. 卡库方言先选边（`docs/02` §0），新用例随卡一起提交（RED 先入库）；
  7. 文档里每个数字旁边必须跟复算命令（`docs/README.md` §4 第 1 条），否则 PR 评审直接打回。
- **`SECURITY.md` 必需**（本框架有真实安全语义：`fire_exec` 六级联锁、safety 阈值真源、profile ACL、
  guard 越界拦截、自动闭环对 human 档一律 denied）。要点：
  1. 报告渠道 + 响应窗口 + 「**凭据/密钥绝不进 issue、聊天或提交**，需要引用时只写变量名或文件路径」
     （与本机 `AGENTS.md` 凭据纪律同一口径，也让贡献者不会误把真值贴进报告）；
  2. 明确支持范围与不承诺项：**guard/evals 是纵深防御不是沙箱**（`README.md` 「安全声明」第 3 条已这么写），
     真正的能力收窄靠 `hermes_dispatch/profiles/`，且当前只覆盖 5 个 owner 值中的 3 个（`docs/04` §1.1）；
  3. 三条不可协商边界：未登记项目拒绝迭代（`config.py` docstring）、主工作区脏不开工
     （`executor.py:82`）、`human` 级 diff 在自动闭环一律 denied（`docs/07` 第 2 步末段）；
  4. 受支持版本表（当前只有 `0.1.0`，如实写"无 LTS、安全修复随 main 发布"，别承诺没有的东西）。

---

## 5. 发布流程（只写流程，不执行）

前置：B0-1、B0-2 已收口且 `bash scripts/all_gate.sh` → `ALL_GATE_OK`；B1-3 的脱敏裁定有人类书面批准。

> 该前置的 B1-3 半边已于 2026-11-05 签署（`A+B，B 先行`，取证见 §1 B1-3 收口块）：判据是「grep 为空 **或** `NOTICE` 自洽」的析取式，
> B 已让它成立，所以本前置不再等人。**但这不构成「可发布」的充分条件**——§6 的第 1–8 项与 §5 步骤 6 的历史发布面裁定（新 ADR `0008`）仍未收口；
> 更根本的是 `HC-24`：在这条门有远端执行点（`FC-16`）之前，它靠的是签署与自觉，不是拦截。

```bash
# ── 步骤 1：把工作钉死在一个 SHA（发布对象是 commit，不是工作树）──
git status --porcelain                      # 必须为空；非空就回到 §1 B0-2，绝不带脏发布
git log --oneline -1                        # 记下这个 SHA，后续每一步都对着它复算

# ── 步骤 2：tag（附注 tag，含基线快照读数）──
git tag -a v0.1.0 -m "agentops-hub v0.1.0: 门禁五联 + <ws> 占位 + FC-06 机器真源"
git show --stat v0.1.0                      # 复算：tag 指向的 SHA == 步骤 1 记下的 SHA

# ── 步骤 3：干净克隆验证（这是 README 唯一的对外承诺，必须在隔离环境跑）──
git clone file://"$(pwd)" /tmp/hermes-release-clone --branch v0.1.0 --depth 1
cd /tmp/hermes-release-clone
bash scripts/all_gate.sh                    # 判据：逐字 ALL_GATE_OK
#   五联各自的读数也要逐联留档（写进发布记录，不写进 README 散文）：
python3 scripts/secret_scan.py .            # SECRET_SCAN_OK
python3 -m pytest tests/ -q -rs             # 记录 N passed / M skipped（skipped 原因必须为空或已解释）
python3 -m agentops.evals.run               # AGENT_EVAL_OK cases=14 deny=10
PYTHONPATH=. python3 -m agentops_hub.evals  # EVALS_OK total=12 deny=9
python3 scripts/legion_check.py             # LEGION_OK divisions=3 drift=0
python3 scripts/legion_preflight.py         # PREFLIGHT_OK divisions=3
# 关键：干净克隆里 **不许存在** projects.yaml / state/ / data/（§2 的本机接线与 §1 B1-4 的转录都不该出现）
test ! -e projects.yaml && test ! -e state && test ! -e data   # 期望退出码 0

# ── 步骤 4：zip/tar 快照核验——只用 git archive，绝不用文件系统打包 ──
git archive --format=tar.gz --prefix=hermes-agent-0.1.0/ -o /tmp/hermes-agent-0.1.0.tar.gz v0.1.0
git archive --format=zip     --prefix=hermes-agent-0.1.0/ -o /tmp/hermes-agent-0.1.0.zip     v0.1.0
# 三条判据（逐条跑，任一非 0 即作废快照）：
tar tzf /tmp/hermes-agent-0.1.0.tar.gz | grep -E '(^|/)(state|data|\.demo|\.snapshot|projects\.yaml|board\.db|paths\.yaml|lessons\.yaml|backlog\.yaml|registry\.yaml)(/|$)' \
  && echo "FAIL: 运行现场进了包" || echo "OK: 无运行现场"      # 期望只匹配到 example/模板形态
tar tzf /tmp/hermes-agent-0.1.0.tar.gz | grep -c '\.py$'      # 与 git ls-files '*.py' | wc -l 同数（107 量级）
tar xzf /tmp/hermes-agent-0.1.0.tar.gz -C /tmp/ && cd /tmp/hermes-agent-0.1.0 && bash scripts/all_gate.sh
# 大文件守门：解包体积应与 git ls-files 的 tracked 内容同量级（复算 du -sh .git 之外的 tracked 树），
# 若远大于它，说明有 86MB 级转录混入 —— 立刻作废，不要"手动删掉再压一次"。
python3 scripts/secret_scan.py /tmp/hermes-agent-0.1.0
python3 scripts/check_privacy.py /tmp/hermes-agent-0.1.0 --exclude '/tmp/agentops-demo'

# ── 步骤 5：发布前最后两道人工闸（agent 无权自批）──
#   a) B1-3 脱敏裁定的签署人复核 `git show v0.1.0:policies` 与 `git show v0.1.0:registry.legion.yaml`
#   b) 双许可复核：docs/adr/0001 的切分与 LICENSE(Apache-2.0)/LICENSE-MIT(MIT)/NOTICE 三件齐在
#      复算：git show v0.1.0 --stat -- LICENSE LICENSE-MIT NOTICE | head

# ── 步骤 6：推送（本轮不执行；由人类司令在步骤 5 签署后跑）──
#   git push origin main && git push origin v0.1.0
#   注：当前 origin = gitee 私有远端；若开源发布到**新远端**，必须新建仓而非复用，
#       因为 40+ 条历史提交里含 §1 B1-3 的内核事实（含 §2 的本机路径的 commit message）。
#       先判历史：git log -p -S"<某内部名>" --oneline | wc -l；非零则考虑
#       以 squash 后的快照仓发布（`git checkout --orphan` 或全新 repo 导入 v0.1.0 树），
#       并在 README 写明"历史快照不公开"的原因——这是不可逆决定，属 human ADR（docs/adr/ 新增 0007）。

# ── 步骤 7：发布后自证（把承诺变回闭环输入）──
#   在干净克隆上重跑 §3，把五联读数写进发布记录（记录层，不写散文数字）；
#   若某联与 README 不符，按 §4.1 第一条把它变成 test_doc_facts 的断言，而不是改文案。
```

**流程三条硬性纪律**：

1. **不许 `zip -r` 工作树**（`state/board.db` 86MB、`data/logs/`、本机 `projects.yaml` 都在树未被忽略之外的位置，
   文件系统打包必然带走；`git archive` 只认 tracked 内容，是唯一安全动作）。
2. **不许把"发布"当成一个新脚本**：`README.md` 第 141 行与 `.gitignore` 头部都已明确"没有额外的打包脚本这一步"
   （`HC-11` 就是为虚构的 `scripts/sanitize_and_pack.sh` 立的案，`test_referenced_scripts_exist_in_this_repo` 会拒掉
   任何散文里的幽灵脚本）。发布 = `git archive` + 现有三门，不新增。
3. **每个发布动作前后都跑同一条 `bash scripts/all_gate.sh`**；红了就地停，不"绕过门禁先发再说"——
   这条本身就是 R 系列与 `docs/04` §2「立即终止该工具本轮全部任务」的适用对象。

---

## 6. 执行顺序（两天可完成，逐条带判据）

| 序 | 动作 | 判据（命令 → 期望） | 权限档 |
|---|---|---|---|
| 1 | ~~修 B0-1~~ **已在工作树修好**（`<ws>` + 不带根 `repo`，未删用例）→ 本行只剩"随第 2 行一起提交" | `python3 scripts/check_privacy.py tests` → `hits=0`（现况已如此） | auto（仅测试文件） |
| 2 | 收口 B0-2（完成路径），一次提交——**这是当下唯一真正卡住发布的动作** | `bash scripts/all_gate.sh` → `ALL_GATE_OK` | confirm（含 `.gitignore`/registry） |
| 3 | 更新 README（四联→五联的头注释 / `hermes_dispatch` 目录描述 / ≤1 vs ≤2 卡 / `all_gate.sh` 头注释）——passed 数与 cp 段已由并发同步 | `python3 -m pytest tests/test_doc_facts.py -q` 全绿 + §4.1 表逐行复算 | auto（文档） |
| 4 | 把 README 的 `\d+ passed` 纳入 `test_doc_facts` 断言面 | 新增用例 RED→GREEN | auto（tests） |
| 5 | 建 `CONTRIBUTING.md` + `SECURITY.md`（§4.4 要点） | `python3 -m pytest tests/ -q -rs` → skip 消失且两文件过两闸 | auto |
| 6 | `pyproject.toml`：补 `agentops`/`oagent` include 或改为"源码发行"声明 + `readme`/`license`/`license-files`/`urls` | `python3 -m build` 后在临时 venv `pip install` 并跑 `agentops-loop --check`，或 README 明确声明 | confirm（发布契约） |
| 7 | `FC-11` cron 超售治理（模板互斥 + 间隔 ≥ `agent_timeout` + 跨链锁） | `grep -n "BOARD" scripts/agent_loop_tick.py` 已参数化；`python3 -m pytest tests/test_loop.py -q` 含锁占用用例 | confirm |
| 8 | `FC-12` priority 口径裁定（文档 + 模板 + 双向用例） | `python3 -m pytest tests/test_plan.py tests/test_loop.py -q` | confirm（契约） |
| 9 | B1-3 脱敏（选 A/B/C 之一）并同步 `NOTICE` —— **2026-11-05 人类裁定 `A+B，B 先行`：B 已落地（`NOTICE` 第 58–89 行 + `README.md` 首段），A 待另卡，约束见 §1 B1-3 收口块** | `git grep -l -iE "xinda\|yudao\|phpcode"` 为空（A 完成后），或 `NOTICE` 文案与实测自洽（**当前由 B 满足**） | **human**（不可逆对外发布决定，已签署） |
| 10 | §5 发布流程步骤 1–5（不推送） | **两种分发口径分开判**：`git clone` 快照内 `all_gate.sh` → `ALL_GATE_OK`；`tar`/`zip` 解包快照只跑内容三判据（§5 步骤 4），**不许宣称"解包后门禁全绿"**（原因见第 11 行） | human 签署 |
| 11 | 收口 `HC-15`：快照（无 `.git`）解包后 `agentops.memory.check` 必红 → 定"发行口径" | 复现：`tar --exclude=./.git --exclude=./state -cf - . \| tar -xf - -C /tmp/snap && cd /tmp/snap && python3 -m agentops.memory.check --file agentops/memory/lessons.example.yaml` → 现红 5 行 `commit=HEAD 但仓库没有提交历史`；裁定后要么该命令在快照下绿，要么 README/§5 明确"仅 `git clone` 分发，zip 只作离线归档" | **human**（改判据口径） |
| 12 | 历史发布面裁定（§5 步骤 6 注）→ 新 ADR **`0008`**（`0007` 已被"运行现场不入库 + 加载器回退模板"占用，见 §1 B0-2 的 `?? docs/adr/0007-….md` 行） | 新 ADR 落 `docs/adr/` 并被 `docs/adr/README.md` 索引（`test_each_adr_is_listed_in_adr_index`） | **human** |
| 13 | §2 三项目开启（逐项目过 Q1–Q7 七问） | `PYTHONPATH=. python3 -m agentops_hub.loop --check` 无 FAIL 行；`legion_check.py` 无 WARN | confirm/human |

---

## 附 A · 本次实测读数（时点 2026-11-04，全部可用文中命令复算）

| 项 | 读数 |
|---|---|
| `python3 -m pytest tests/ -q` | 定稿时点 `238 passed, 1 skipped`（skip=`CONTRIBUTING.md 尚未落地`）；同小时早期 `1 failed/239`、`7 failed/231`、交接基线 `17 failed/221` → 并发写入所致，见文首 ⚠ |
| `bash scripts/all_gate.sh` | 定稿时点 `ALL_GATE_OK`（五联全过）；早期一次红在第 2 联（B0-1 隐私门） |
| 五联第 1 联 | `SECRET_SCAN_OK`（全树，含 `tests`） |
| `python3 scripts/check_privacy.py tests` | `hits=0`（修前 `hits=1 rules=workspace-abs-path:1 @ test_clone_bootstrap.py:119`） |
| `python3 scripts/legion_check.py` | `LEGION_OK divisions=3 drift=0` 且**无 WARN**（本机 `projects.yaml` 已把 xinda backlog 对齐 registry；修前 1 条 `LEGION_WARN` 双真源。⚠ 属本机接线修复，不入库） |
| `python3 scripts/legion_preflight.py` | `PREFLIGHT_OK divisions=3`（inspect `staged=1`，另两条 `staged=0`） |
| `PYTHONPATH=. python3 -m agentops_hub.loop --check` | 4 条 FAIL（3× `('scope' was unexpected)` 现带"方言冲突"归因 + 1× `Is a directory`）+ `CHECK_FAILED projects=3 evals=12 deny=9` |
| `python3 -m agentops.loop.plan --file agentops/loop/legion-backlog.yaml --check` | `BACKLOG_OK tasks=7`（定稿前最后一刻该命令因 `agentops/loop/plan.py` 被并发编辑到一半而抛 `IndentationError: line 251`——见文首 ⚠，以复算命令此刻输出为准） |
| **快照分发（无 `.git`）第 2/3 联** | `agentops.memory.check` → **`LESSONS_FAILED count=5`**，5× `commit=HEAD 但仓库没有提交历史`（教训 `HC-15`，本文 §5 步骤 4/§6 第 11 行据此把 clone 与 archive 两个口径分开）；同树 `agentops.inventory` 则绿：`REGISTRY_FALLBACK` + 2× `WARN 未接下游` + `INVENTORY_OK agents=3 drift=0` |
| 下游工作区脏度 | inspect 12 / xinda-consume 132 / yiye-main 11,278 项（`docs/08` 记 35,149 → 已漂，待就地注记） |
| `state/board.db` | 86,597,632 字节（`du -sh` 83M），`git check-ignore -v` 命中 `.gitignore:18:/state/`，tracked 数 0 |
| tracked 文件 | 206 个，其中 54 个含内部战线真名；`*.py` 107 个，SPDX 头 0 个 |
| 分支态 | `main` 领先 `origin/main` 2 个提交（`git rev-list --left-right --count` → `0 2`），origin = gitee 私有远端 |
