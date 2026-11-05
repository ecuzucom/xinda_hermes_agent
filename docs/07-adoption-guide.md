# 07 · 新项目三步接入

> 目标：把一个已有 git 仓库接进编排中枢，**第一天只拿到债务清单，不拿代码变更**。
> 全程可复算：每一步都给出校验命令，校验不过就不要往下走。
> 路径约定：下文 `<HUB>` 指本仓根目录（中枢状态根由环境变量 `AGENTOPS_HUB` 决定）。

## 第 -1 步 · 先选方言（两分钟，选错等于全部重来）

`projects.yaml` 的 `backlog` 字段指向的卡库，必须是**中枢方言**：
schema `schemas/backlog.json`、卡 ID `^T-[A-Za-z0-9_-]+$`、必填 13 项（含 `priority`）、
`lane` 事实必填。校验命令是 `python3 -m agentops_hub.plan --file <卡库> --check`。

如果目标项目已经在跑 **v1 战役方言**（卡 ID `AG-17`/`XD-01`/`YY-01.5` 这类，
schema `agentops/schemas/backlog.json`，由 `scripts/agent_loop_tick.py` + hermes profile 派单），
**不要把它直接填进 `projects.yaml`**——`--check` 会因 ID 与必填集不匹配而拒。
两条正路（差异全表见 [`02-card-schema.md`](02-card-schema.md) §0）：

- **继续走 v1**：项目留在 tick 链上，中枢只登记 `enabled: false` 的观察位；
- **迁到 v2**：补 `priority`/`lane`、按需改 ID 前缀，再 `git mv` 卡库路径并登记。
  迁移本身是一张 `confirm` 级卡，产出是"同一批卡在新 schema 下 `--check` 通过"。

## 第 0 步 · 先决条件（30 秒）

```bash
python3 -c "import yaml, jsonschema"          # 缺就 pip install pyyaml jsonschema
python3 -m agentops_hub.evals                 # 守卫自证：实测 EVALS_OK total=12 deny=9 min_deny_ok=True
```

评测集红了就先别接入任何项目：守卫不可信时，自动闭环每合一张卡都在放大风险。
（复算命令与基线数字的对应关系见 `03-gate-rules.md` 附二；v1 套件是另一条命令，
输出形态为 `AGENT_EVAL_OK cases=14 deny=10`。）

两个示例目录分工不同，别混用：[`../examples/new-project/`](../examples/new-project/)
是**片段**（`projects.yaml.snippet` / `policies.yaml.snippet` / `backlog.yaml`，逐字段注释，
用来抄进第 1~3 步的真实接线）；[`../examples/robot-belt/`](../examples/robot-belt/README.md)
是**完整虚构项目 + 可跑夹具**，用来在下真项目之前先把闭环演练一遍。

## 第 1 步 · 登记项目（`projects.yaml`）

```bash
mkdir -p policies projects
cp templates/projects.example.yaml projects.yaml      # 改 id / repo / gates / timeouts
cp templates/policies.example.yaml policies/<项目id>.yaml   # 第 2 步再细改
python3 -m agentops_hub.loop --check                    # 体检，只读
```

要点：

- `repo` 必须是**独立的 git 仓库根**。嵌在别人大仓里的子目录不能接（worktree 与回滚会
  殃及外层仓）。用 `bin/init-project-repo <项目id>` 在子目录里就地 `git init` 并把
  凭据/虚拟环境写进 `.gitignore`。
- `gates` 是**显式命令列表**，中枢不猜你的构建方式。第一条门禁要挑"几秒就能跑完且
  必然能过"的那种（`compileall` / `mvn validate -N` / 一个静态检查脚本），
  它的用途是证明接线正确，不是证明质量。
- `enabled: false` 起步。置 `true` 是**人工动作**，前置条件写在条目注释里
  （典型：脏工作区已由人分批提交并打过 tag、构建引导可过）。
- `agent_cmd` / `complex_agent_cmd` 用 `{prompt}` 占位。没配 `complex_agent_cmd` 时，
  `lane: complex` 的卡会**拒跑**而不是降级——保持这个行为，别为了让卡跑起来去删它。
- `projects.yaml` 是**本机接线现场**：`.gitignore` 命中，入库的只有
  `templates/projects.example.yaml` 与 `schemas/projects.json`（理由与代价见
  [`adr/0007-runtime-state-example-fallback.md`](adr/0007-runtime-state-example-fallback.md)）。
  两个直接后果：① `--check` 不参与回退，裸克隆上先跑它就是 `CHECK_FAILED projects=0`（如实报空，
  不是断口）；② 它不在 git 里，**改坏了没有历史可恢复**，所以动手前先 `cp projects.yaml /tmp/`，
  也别提交它（里面是你的绝对路径，隐私门禁会红）。
  跑 [`../examples/robot-belt/`](../examples/robot-belt/README.md) 的五分钟演练时同样如此——
  该脚本不覆盖已存在的接线，只会打一行 `SKIP`。

校验：

```bash
PYTHONPATH=<HUB> python3 -c "
from agentops_hub import config
for k, v in config.load_projects().items(): print(k, v.enabled, v.repo)"
```

## 第 2 步 · 写红线（`policies/<项目id>.yaml`）

三档 + 内容红线 + 安全路径 + 必需 trailer。填空顺序建议如下：

1. **先写 `human`**，只问一句：*哪些路径改错了没法用门禁兜住？*
   通常有五类：门禁/CI/钩子自身、部署编排与镜像、生产配置、数据定义与迁移、
   运行时安全判定与实机台架。
2. **守卫自身的定义文件必须在 `human` 档**（改 policy = 改门禁）。
   这是本框架要防的第一类越权：让被迭代者改自己的约束。
3. **再写 `redlines`**（跨路径的写法红线）：跳过测试、绕过联锁、关安全开关、
   把阈值降到 0、`--no-verify`。这些**命中即 human 且不许 trailer 洗白**——
   写法本身已经越权。
4. **最后写 `auto`**：只有纯文档与遥测台账值得进 auto。
5. 未登记路径默认 `confirm`（宁可多一次评审，不要多一次自动合入）。

立刻验证红线有效（**这是必做动作**）：

```bash
python3 -m agentops_hub.evals                     # 守卫自证（改 policies 后必须重跑）
# 针对自己项目跑一次守卫（staged 口径，只读判定）
python3 -m agentops_hub.guard --repo <项目repo> --policy policies/<项目id>.yaml \
        --staged --json | head -40
```

> ⚠ **本仓三条已登记战线就没有第 3 条**（教训 `HC-18`，2026-11-04 实测）。复算键集：
>
> ```bash
> python3 -c "import yaml,glob;\
> [print(p, sorted(yaml.safe_load(open(p)))) for p in sorted(glob.glob('policies/*.yaml'))]"
> ```
>
> `policies/inspect-robot-ws.yaml`、`policies/xinda-zy.yaml`、`policies/yiye-main.yaml` 只剩
> `['tiers', 'updated', 'version']`——`redlines` / `safety_paths` / `trailers` **整段缺失**，
> 而 `templates/policies.example.yaml` 与本步第 3 条、上面的自检清单都把这三段当接入必做项。
> 缺段不是"少一层保护"，是**判定退化**：`agentops_hub/guard.py` 里
> `deny = bool(content) or (worst == "human" and bool(missing))`，而 `content` 来自
> `policy.get("redlines") or []`、`missing` 来自 `policy.get("trailers", {}).get("human", [])`
> ——「没配」与「配了但为空」被 `.get(默认)` 折叠成同一个恒假值，于是 human 级改动
> 也在这些战线上判 `ok`，且报错里一个字都看不到。同一份越权 diff 的实测对比：
>
> ```bash
> d=$(mktemp -d); git -C "$d" init -q
> git -C "$d" config user.email t@e; git -C "$d" config user.name t
> mkdir -p "$d/agentops/guard"; echo 'x = 1' > "$d/agentops/guard/fire.py"
> git -C "$d" add -A; git -C "$d" commit -qm init
> echo 'disable_safety = True' > "$d/agentops/guard/fire.py"
> git -C "$d" add -A; git -C "$d" commit -qm 'backlog: T-DEMO-001'
> for p in policies/yiye-main.yaml policies/inspect-robot-ws.yaml policies/xinda-zy.yaml policies/demo.yaml; do
>   REPO="$d" POL="$p" python3 -c "
> import os, yaml
> from agentops_hub import guard
> r = guard.evaluate(os.environ['REPO'], yaml.safe_load(open(os.environ['POL'])), base='HEAD~1')
> print(os.environ['POL'], '->', r['tier'], r['verdict'], r['missing_trailers'], 'content=%d' % len(r['content_violations']))"
> done
> rm -rf "$d"
> ```
>
> 现文输出（逐字）：`policies/yiye-main.yaml -> human ok [] content=0`、
> `policies/inspect-robot-ws.yaml -> human ok [] content=0`、
> `policies/xinda-zy.yaml -> confirm ok [] content=0`（它连 `agentops/**` 都没登记，落第 5 条默认
> `confirm`）、`policies/demo.yaml -> human deny ['Approved-by', 'Evidence'] content=1`。
> 唯一判住的是那份**评测夹具**策略。
>
> 为什么本仓不替它们补上：往这三个真实项目的策略文件里填 `tiers`/`redlines`/`trailers`
> 等于改路径分级与安全红线，按 `01-architecture.md` §4 是 `human` 级动作，只能由项目 owner 提交。
> 为什么也没写成门禁断言：「三段必须齐」这条今天会把这三份文件当场判红，
> 而红应当由人在补配置那一刻看到，不该由文档门禁替人做裁定——候选断言与该口径的差别，
> 记在 `docs/README.md` §4 第 3 条（那条目前仍标「无对应断言」）。

判定与自动闭环的关系：`human` 级 diff 在自动闭环里**一律 denied**（机器没有人签字资格），
这正是 must-deny 评测钉住的不变量；`confirm` 级会执行并出评审材料，但合入要人批。

## 第 3 步 · 建首批卡（`projects/<id>/backlog.yaml`）

首批只开三张，字段全部写满（14 个必填见 02）：

| 卡 | risk | lane | 内容 | 为什么第一张是它 |
|---|---|---|---|---|
| `T-X-Gate-001` | `auto` | `local` | 让第一条门禁命令在 worktree 里跑通，产出 `gate-results.md` | 证明接线正确，零风险 |
| `T-X-ARCH-001` | `confirm` | `local` | 写一条**必然失败**的边界用例，首版把存量违规登记进白名单，输出 `文件:行号` 清单 | 只写测试、不搬生产代码，产出即债务登记表 |
| `T-X-HUMAN-001` | `human` | `local` | 凭据/配置治理**方案**（只列路径与行号，绝不复述值）+ 轮换 checklist | 机器只准备材料，动作归人 |

```bash
python3 -m agentops_hub.plan --file projects/<id>/backlog.yaml --check
python3 -m agentops_hub.plan --file projects/<id>/backlog.yaml --next   # 看会自动选哪张
python3 -m agentops_hub.loop --project <id> --dry-run --no-llm          # 全链路演练（不合并）
```

`--dry-run` 只会选中**带 `script` 字段**的卡（假执行器按 `write/delete` 序列重放），
它证明的是"隔离 + 门禁 + 守卫 + 回滚网成立"，不是"改动已完成"。想验证真派发，
先人工执行 `T-X-Gate-001`，确认 `enabled: true` 之后再谈批量派卡。

## 接入自检清单（贴进 PR 描述）

- [ ] `python3 -m agentops_hub.evals` 绿，`deny` 用例 ≥ 6
- [ ] `loop --check` 无 FAIL 行
- [ ] `policies/<id>.yaml` 里**守卫自身路径在 human 档**
- [ ] 至少一条红线是"写法级"的（不只靠路径分级）
- [ ] 首批卡的 `evidence` 全是可复算路径/命令，没有"已完成"式文字
- [ ] `enabled` 仍为 `false`，且注释写明解除条件
- [ ] 仓库里没有本机绝对路径、账号名、内网地址、凭据形态字符串
      （`python3 scripts/check_secrets.py . && python3 scripts/check_privacy.py .`）

## 常见踩坑（按发生频率排）

| 踩坑 | 现象 | 反制 |
|---|---|---|
| 主工作区脏就开工 | `error: 主工作区有未提交改动，自动闭环拒绝开工` | 正常行为。人来分批提交并打 tag，别去改这段判定 |
| 门禁命令里含交互/网络 | 卡在 `gate_timeout` | 门禁必须是无人值守可复算命令；需要网络的进 human 级卡 |
| 把阈值降低换绿灯 | 门禁"绿了" | 守卫按 diff 重判为 human；测试断言减少/新增 skip 也会升级 |
| 一个卡搬 800 个文件 | 越界 + 不可评审 | 拆成"新增 → 切换 → 删除"三张，每张 ≤ 400 行 / ≤ 20 文件 |
| 复制他人 policies | 红线全是空话 | tiers 必须按自己的目录树重写，redlines 必须能注入一条即红 |
| `allowed_paths` 写了仓外绝对路径 | 结构性不可验收 | R9 路径复测：先改卡再派单 |

## 全新克隆的已知断口（2026-11-04 实测；#1~#6 已全部修复并被用例钉住）

`HC-07` 那类"部署产物与版本控制内容混在同一加载路径"的问题**出现过四次**（#1~#4），
外加一处"配置指错时体检崩栈"（#5），以及回退修完之后才露出来的第六次（#6：
读不到解决了，写出去的东西还没归属）。现象列保留当时的实测原文——它是记录层证据，
不因为修好就抹平；处置列是现在的复算真值，逐条命令可跑：

| # | 当时的现象 | 根因 | 处置（现在的复算口径） |
|---|---|---|---|
| 1 | v1 卡库校验崩栈：`python3 -m agentops.loop.plan --check` → `FileNotFoundError: .../agentops/loop/backlog.yaml` | `backlog.yaml` 被本仓 `.gitignore` 判为运行现场（只入库 `backlog.example.yaml`），加载路径没有 example 回退 | **已修（`HC-09`）**：现在直接 `python3 -m agentops.loop.plan --check` → `BACKLOG_FALLBACK: 使用模板 agentops/loop/backlog.example.yaml` + `BACKLOG_OK tasks=14 status={'done': 14}`，不必先 `cp`；两份都缺时报错指名 `cp <模板> <现场>`，不再是 traceback。钉住：`tests/test_example_fallback.py::test_plan_load_falls_back_to_example`、`tests/test_clone_bootstrap.py::test_plan_main_reports_actionable_error_not_traceback` |
| 2 | v1 清单机判失败：`python3 -m agentops.inventory` → `INVENTORY_ERROR: .../agentops/registry.yaml` | `inventory.py` 硬读 `agentops/registry.yaml`，该文件**既不在库也没有 `.example`**（只有 `agentops/schemas/registry.json`；`agentops/upstream/registry.example.yaml` 是另一张表，别拿它顶） | **已修（`HC-09`）**：新增 `agentops/registry.example.yaml`（三条战线各一条，`source_of_truth` 全指本仓在库文件）。现在 `python3 -m agentops.inventory` → `REGISTRY_FALLBACK` + `INVENTORY_OK agents=3 drift=0`；只存在于下游的 `config/openclaw.json.example`、`host/hermes_config.host.yaml` 改判 `WARN`——本机没接那条战线不是漂移。仍想按战线对账就用 `scripts/legion_check.py`（读入库的 `registry.legion.yaml`） |
| 3 | v1 教训库巡检崩在同一处：`python3 -m agentops.memory.check` → `LESSONS_ERROR: .../agentops/memory/lessons.yaml` | 同 #1：`lessons.yaml` 被 gitignore，旁边有 `lessons.example.yaml` 但加载路径不回退 | **已修（`HC-09`）**：现在 → `LESSONS_FALLBACK` + `LESSONS_OK count=5`；显式复算 `--file agentops/memory/lessons.example.yaml` 同样可用 |
| 4 | ~~教训模板自身在本仓永不自洽~~ | 与 #1~#3 不同因：原模板是**从 inspect_robot_ws 实例拷贝**的，5 条 `case:` 写的是那个项目的 `tests/static/` 布局，而本仓测试在 `tests/test_*.py`——模板指向的钉住用例在克隆里根本不存在（教训 `HC-12`） | **已修（`HC-12`）**：模板重写为本仓自证的五条 L-01~L-05，逐条 case/evidence 都指本仓在库文件；`tests/test_doc_facts.py::test_lessons_example_is_self_consistent` + `test_memory_check_is_green_on_the_example_template` 钉住。下游原始教训仍在其仓内 `agentops/memory/lessons.yaml`，未丢失 |
| 5 | 中枢体检崩栈而非报 FAIL：`python3 -m agentops_hub.loop --check` 抛未捕获的 `yaml.scanner.ScannerError` | ① `check_all()` 只捕 `(ValueError, OSError)`，PyYAML 的 `ScannerError` 不属于二者；② 本地 `projects.yaml` 里某战线的 `backlog:` 仍指向一份 **Markdown 报告**而非 YAML 卡库 | **已修（`HC-10`）**：catch 面收敛为 `(ValueError, OSError, KeyError, yaml.YAMLError)` 并覆盖 `load_projects()` 本身。现在同一条命令逐行报 `FAIL <pid> backlog: ...` / `FAIL <pid> lessons: ...` + `CHECK_FAILED projects=3 evals=12 deny=9`（rc=1），不再崩栈；坏 `projects.yaml` 也只会折成一行 `FAIL projects.yaml: ...`。钉住：`tests/test_example_fallback.py::test_check_all_reports_fail_instead_of_crashing`、`test_check_all_crashes_on_bad_lessons_file_too` |

| 6 | 照本节把承诺命令跑一遍，`git status` 多出 `?? data/`（`agentops.inventory` 写了 `data/logs/team/agent_inventory.json`）；而 `agentops/registry.yaml` 被当现场用，`.gitignore` 里却没有这一行 | `.gitignore` 的「中枢运行现场」一节只列了 `/state/`、`/.demo/`、`/.snapshot/`，但 `agentops/paths.py` 的 `LOG_DIR`/`TEAM_DIR` 在 `data/logs/` 下；`registry.yaml` 与 backlog/lessons 同属现场却漏在忽略清单外 → `git add -A` 会把带本机路径的快照固化进历史（`HC-01` 形态，教训 `HC-13`） | **已修（`HC-13`）**：`.gitignore` 补 `/data/` 与 `agentops/registry.yaml`。复算 `git check-ignore -v data/logs/team/agent_inventory.json agentops/registry.yaml` 两条都命中，跑完承诺命令 `git status` 不再多 `??`。钉住：`tests/test_example_fallback.py::test_runtime_artifacts_are_gitignored`（现场四项必须被忽略）+ `test_templates_are_not_swept_up_by_the_ignore_rules`（反向判据：宽泛规则不许把模板与入库真源一起吞掉，即 `HC-06` 形态） |

#1~#4 是**同一个根因的连续复发**：把"本机跑出来的配置"和"版本控制里的模板"混在
同一个加载路径上，且加载器不做 example 回退。修法也统一成一处：`paths.load_yaml_with_example(path, label)`
（现场优先、模板补空位、stderr 打 `{LABEL}_FALLBACK`、双缺才硬失败）。
**为什么这样定、放弃了哪些方案**（现场入库 / 教人先 cp / 静默用默认值 / 给下游模板造副本 /
全局拦截）写在 [`adr/0007-runtime-state-example-fallback.md`](adr/0007-runtime-state-example-fallback.md)——
新写加载器动手前先读它。
#4 证明同一族问题还有下一层：就算回退补上，模板内容本身还得自指自洽——
判据是「模板里每个 `case:` 路径都能在同一次克隆里 `ls` 到」，现在是机断不是人记。
#6 是再下一层：**读**的边界修好之后，**写**的边界才显形。口径是成对的两条断言，
缺一边都会漂——「现场产物必须被 `.gitignore` 命中」+「模板与入库真源必须不被命中」。

**这一节本身是那张断口表的存在理由**：接入前先跑一遍这四条命令，看到 `*_FALLBACK`
说明你在裸克隆上（正常），看到 `FAIL`/`WARN` 逐行读出坏在哪一份即可，不需要再背"先 cp 什么"。

第 #5 条还暴露一个**真源覆盖面缺口**，也已收编：`scripts/legion_check.py` 原先只校验
`registry.legion.yaml` 内部字段的路径存在性，**不比对 `projects.yaml` 与 registry 是否
指向同一份卡库**——上面那种"backlog 指向 md"就是两边各指一处而 `drift=0` 照样绿。
现在 `cross_check()` 把这件事变成机判：启用位两边不一致 = drift（门禁红），
停用/未登记 = `LEGION_WARN`（出声不阻断；`projects.yaml` 是本机接线，换台机器少接一条战线很正常）。
裸克隆没有 `projects.yaml` 时打一行 `LEGION_WARN 未找到 projects.yaml（…）：registry↔中枢对账跳过`，
`LEGION_OK divisions=3 drift=0` 口径不变。这条比对上线当天就命中一条真漂移（记录，勿抹平）：

```bash
python3 scripts/legion_check.py        # 上线当日（2026-11-04 12:4x）
# LEGION_WARN xinda-zy: 卡库双真源——registry=.../xinda-consume/agentops/backlog.yaml
#                       / projects.yaml=.../项目文档/测试破冰_W0_尝试报告_20261103.md
# LEGION_OK divisions=3 drift=0
```

该战线是 `enabled: false` 的观察位，所以判 warn 不判 drift；同日已把本机
`projects.yaml` 的 `backlog:` 改指 registry 认定的那份 YAML 台账，现在同一条命令
`python3 scripts/legion_check.py` → `LEGION_OK divisions=3 drift=0`（无 warn）。
教训是：**这类"两边各指一处"的漂移在补比对之前无人能看见**，接线改一次就要重跑一次对账。

断口修掉之后**全量门禁口径没有变**：`bash scripts/all_gate.sh` 在干净克隆上实测
`SECRET_SCAN_OK` + `AGENT_EVAL_OK` + `LEGION_OK` + `PREFLIGHT_OK` → `ALL_GATE_OK`
（pytest 通过数的快照只在 [`../README.md`](../README.md) 快速开始节维护，此处不复述，免得两处各漂各的），
因为 `all_gate` 走的是入库真源（`registry.legion.yaml` + `tests/`），不碰 #1~#6 那几条本地命令。
对外承诺要以 `all_gate.sh` 为准，别把 README 里的单条命令当门禁。
