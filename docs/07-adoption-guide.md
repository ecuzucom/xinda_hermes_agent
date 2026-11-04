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

## 全新克隆的已知断口（2026-11-04 实测；#4 已修并被用例钉住）

`HC-07` 那类"部署产物与版本控制内容混在同一加载路径"的问题**又出现四次**，
以下是可复算的真值，接入前先看，别当成自己配错了：

| # | 现象 | 复算命令 | 根因 | 绕法 |
|---|---|---|---|---|
| 1 | v1 卡库校验崩栈 | `python3 -m agentops.loop.plan --check` → `FileNotFoundError: .../agentops/loop/backlog.yaml` | `backlog.yaml` 被本仓 `.gitignore` 判为运行现场（只入库 `backlog.example.yaml`），加载路径没有 example 回退 | 先 `cp agentops/loop/backlog.example.yaml agentops/loop/backlog.yaml` → `BACKLOG_OK tasks=14 status={'done': 14}` |
| 2 | v1 清单机判失败 | `python3 -m agentops.inventory` → `INVENTORY_ERROR: .../agentops/registry.yaml` | `inventory.py` 硬读 `agentops/registry.yaml`，该文件**既不在库也没有 `.example`**（只有 `agentops/schemas/registry.json`；`agentops/upstream/registry.example.yaml` 是另一张表，别拿它顶） | 按 schema 现造一份，或改用 `scripts/legion_check.py`（它读入库的 `registry.legion.yaml`，输出 `LEGION_OK divisions=3 drift=0`） |
| 3 | v1 教训库巡检崩在同一处 | `python3 -m agentops.memory.check` → `LESSONS_ERROR: .../agentops/memory/lessons.yaml` | 同 #1：`lessons.yaml` 被 gitignore，旁边有 `lessons.example.yaml` 但加载路径不回退 | `cp agentops/memory/lessons.example.yaml agentops/memory/lessons.yaml` → `LESSONS_OK count=5`（模板自洽性见 #4，已修）；不铺现场也可用 `--file agentops/memory/lessons.example.yaml` 直接复算 |
| 4 | ~~教训模板自身在本仓永不自洽~~ **已修（2026-11-04）** | `python3 -m agentops.memory.check --file agentops/memory/lessons.example.yaml` → `LESSONS_OK count=5` | 与 #1~#3 不同因：原模板是**从 inspect_robot_ws 实例拷贝**的，5 条 `case:` 写的是那个项目的 `tests/static/` 布局，而本仓测试在 `tests/test_*.py`——模板指向的钉住用例在克隆里根本不存在，于是这条巡检对新环境**逻辑上不可能变绿**（教训 `HC-12`） | 已重写为本仓自证的五条（L-01~L-05，逐条 case/evidence 都指本仓在库文件），并由 `tests/test_doc_facts.py::test_lessons_example_is_self_consistent` + `test_memory_check_is_green_on_the_example_template` 钉住；下游原始教训仍在其仓内 `agentops/memory/lessons.yaml`，未丢失 |
| 5 | 中枢体检崩栈而非报 FAIL（**本机配置专属，不是克隆障碍**） | `python3 -m agentops_hub.loop --check`：裸克隆 → `FileNotFoundError: .../projects.yaml`；`cp templates/projects.example.yaml projects.yaml` 后 → 可读的 `CHECK_FAILED projects=2 evals=12 deny=9`；换成本机手写过的 `projects.yaml` → 未捕获的 `yaml.scanner.ScannerError` | ① `check_all()` 只捕 `(ValueError, OSError)`，而 PyYAML 抛的 `ScannerError` 不属于二者；② 本地 `projects.yaml` 里某战线的 `backlog:` 仍指向一份 **Markdown 报告**而非 YAML 卡库 | 把 `backlog:` 指到真 YAML 卡库；根治是 `check_all` 捕 `YAMLError` 并打 `FAIL <pid> backlog: ...` 行（教训 `HC-10`） |

#1/#2/#3 是**同一个根因的再次复发**：把"本机跑出来的配置"和"版本控制里的模板"
混在同一个加载路径上，且加载器不做 example 回退。`HC-07` 已经在 `agentops/guard`
这一处修好（回退 + stderr 告警 + 3 条用例钉住），另外三处待同样处理。
#4 是同一族问题的**下一层**，也已修：就算回退补上，模板内容本身还得自指自洽——
判据是「模板里每个 `case:`/`inputs:` 路径都能在同一次克隆里 `ls` 到」，
这条现在是 `tests/test_doc_facts.py` 的断言之一，不再靠人记。

即便带着 #1~#3/#5，**全量门禁仍然可过**：`bash scripts/all_gate.sh` 在干净克隆上实测
`SECRET_SCAN_OK` + `AGENT_EVAL_OK` + `LEGION_OK` + `PREFLIGHT_OK` → `ALL_GATE_OK`
（pytest 通过数的快照只在 [`../README.md`](../README.md) 快速开始节维护，此处不复述，免得两处各漂各的），
因为 `all_gate` 走的是入库真源（`registry.legion.yaml` + `tests/`），不碰 #1~#5 那几条本地命令。
对外承诺要以 `all_gate.sh` 为准，别把 README 里的单条命令当门禁。

第 2/#5 条还暴露一个**真源覆盖面缺口**：`scripts/legion_check.py` 的 `drift` 只校验
`registry.legion.yaml` 内部字段的路径存在性（读它的 `main()` 可确认），
**不比对 `projects.yaml` 与 registry 是否指向同一份卡库**。上面那条"backlog 指向 md"
就是两边各指一处而 `drift=0` 照样绿——登记面的一致性要自己守：

```bash
# 两条口径同看一眼：registry 里的 ledger vs projects.yaml 里的 backlog
python3 scripts/legion_check.py
python3 -c "import yaml;d=yaml.safe_load(open('projects.yaml'));[print(p['id'],p.get('backlog')) for p in d['projects']]"
```
