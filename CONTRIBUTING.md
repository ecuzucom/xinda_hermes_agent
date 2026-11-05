# Contributing

> 本文件是**门面对外接口**，不是文档层的一份：规范层与记录层的划分见
> [`docs/README.md`](docs/README.md) §1，这里只写「贡献的门槛是什么」，
> 规则原文一律指回真源，不在本文件复述第二遍（复述即双真源，见
> [`docs/adr/0005-doc-layering-single-source-for-rules.md`](docs/adr/0005-doc-layering-single-source-for-rules.md)）。

## 1. 动手前先读两页

| 读什么 | 为什么 |
|---|---|
| [`docs/README.md`](docs/README.md) | 两层文档怎么分、冲突时谁的口径算数（真源优先级链只写在 [`docs/01-architecture.md`](docs/01-architecture.md) §4） |
| [`docs/03-gate-rules.md`](docs/03-gate-rules.md) | R1~R11 的**唯一真源**。`gate/AGENT_GATE_RULES.md` 只是指向它的指针，改规则改这里 |

要接入自己的项目，看 [`docs/07-adoption-guide.md`](docs/07-adoption-guide.md)；
术语以 [`docs/09-glossary.md`](docs/09-glossary.md) 为准。

## 2. 唯一的硬门禁

```bash
bash scripts/all_gate.sh        # → ALL_GATE_OK
```

干净克隆即可跑通，不依赖任何本机配置。它串五联：`secret_scan` → `pytest tests/`
→ `agentops.evals.run`（v1 守卫评测）→ `legion_check` → `legion_preflight`。

**不许用这些东西换绿灯**：`--no-verify`、`-DskipTests`、`-Dmaven.test.skip`、`@Disabled`、
`skip` 标记。它们不改变事实，只改变读数——本仓把这叫「假绿灯」，
判定口径见 [`docs/06-self-evolution.md`](docs/06-self-evolution.md) §5。

红了就地停，不「绕过门禁先发再说」。

## 3. 不能提交的内容

- 本机绝对路径、账号名、内网地址、主机名、任何凭据形态的字符串。
  路径在入库文件里一律写 `<ws>` 占位（= 本机工作根，由 `scripts/legion_check.py` 运行时展开）。
- **任何运行现场文件**：`projects.yaml`、`state/`、`data/`、`agentops/loop/backlog.yaml`、
  `agentops/memory/lessons.yaml`、`agentops/guard/paths.yaml`、`agentops/registry.yaml`。
  它们是本机接线与闭环产物，换台机器就该重建；要贡献的是它们的 `.example` 模板。
  判据（提交前自查）：

  ```bash
  git check-ignore -v <文件路径>        # 命中即属运行现场，别 add -f
  python3 scripts/secret_scan.py .      # 推送前脱敏门，命中即非零退出
  python3 scripts/check_privacy.py docs
  ```

- 反向判据同样成立：**模板与入库真源不许被同一条忽略规则误伤**
  （教训 `HC-13`，复算 `python3 -m agentops.memory.check --file agentops/memory/lessons.example.yaml` → `LESSONS_OK`）。
- 第三方项目代码。本框架只在 `NOTICE` 里按机制级引用外部项目（Apache-2.0 §4(d) 口径），
  不接受任何把别的仓库源码搬进来的 PR。

## 4. 改到契约就要 human 档评审

以下路径是**契约与门禁自身的定义**，改动会放大到以后所有卡，必须由人类评审，
不能由 agent 或单一 reviewer 自批：

- `schemas/`、`agentops/schemas/` — 卡库方言与中枢契约（ID 正则、必填字段、顶层结构）
- `policies/` — 分域红线
- `agentops/evals/cases/`、`agentops_hub/evals/` — 守卫评测集（**must-deny 用例不得为了变绿而减少**）
- `agentops/guard/` — `allowed_paths` 越界拦截本体
- 安全阈值、联锁判据、`risk_level` 分级口径

理由与范围见 [`docs/07-adoption-guide.md`](docs/07-adoption-guide.md) 第 2 步末段：
守卫自身的定义文件必须站在 human 档，否则「谁来守卫守卫者」没有答案。

## 5. 卡片与测试的提交规矩

1. **先选方言**：v1（`agentops/`，ID `AG-/XD-/YY-/FC-`，12 必填）与 v2（`agentops_hub/`，ID `T-*`，
   13 必填含 `lane`）并存，对比表与选边规则在 [`docs/02-card-schema.md`](docs/02-card-schema.md) §0。
   跨项目/框架自身的卡进 `agentops/loop/legion-backlog.yaml`（框架卡库，版本控制内即机器真源）。
2. **RED 先入库**：新用例与卡一起提交，先提交失败用例再改实现。
   证据落盘到 `agentops/runs/<CARD>/`，产物（surefire XML / pytest 输出）必须在仓里指得到。
3. **卡里的 `inputs` 只准填 grep 实测结果**，禁止转录文档里的数字（教训 `HC-02`）。
   文档散文里每个数字旁边必须跟一条复算命令，否则评审直接打回
   （[`docs/README.md`](docs/README.md) §4 第 1 条；`tests/test_doc_facts.py` 会机判
   「散文写的 `scripts/*` 必须存在」，幽灵引用回不来）。
4. **提交用显式路径**，禁裸 `git commit` / `git add -A`（教训 `HC-01`）：

   ```bash
   bash scripts/safe_commit.sh -m "<msg>" -- <显式路径1> <显式路径2>
   ```

## 6. 文档放哪里

`docs/` 是技术文档唯一的家。根层另开 `doc/`、`documentation/`、`wiki/`、`notes/`
会被 `tests/test_doc_facts.py::test_no_stray_markdown_is_tracked` 判红；
根层放行只按**文件名**（本文件与 `SECURITY.md` 等在 `_ROOT_COMMUNITY_MD` 集合里），
不是按后缀——随便起个 `ROADMAP.md` 照样红。

入库前两步：按层续号（规范层 `NN-kebab.md`，记录层 `NN_中文.md`，认层靠前缀不靠编号首位），
再登记进 [`docs/README.md`](docs/README.md) §2 的目录表。未登记等于不存在（教训 `HC-16`）。

## 7. 许可

贡献即接受本仓的双许可切分：新增工程 Apache-2.0（`LICENSE`），
2026-11 之前 `agentops/` v1 历史快照 MIT（`LICENSE-MIT`）。
为什么这么切、为什么 v1 不重写，见
[`docs/adr/0001-dual-license-v1-v2.md`](docs/adr/0001-dual-license-v1-v2.md)。
