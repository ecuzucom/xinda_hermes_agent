# 0007 · 运行现场不入库，加载器统一回退同目录模板

- 状态：Accepted
- 日期：2026-11-04
- 实现：`agentops/paths.py::load_yaml_with_example()`、`agentops/registry.example.yaml`、
  `.gitignore`（`/data/` + `agentops/registry.yaml` 两行）、`docs/07-adoption-guide.md` 断口表 #1~#6
- 相关：`0005-doc-layering-single-source-for-rules.md`（真源分层）、
  教训 `HC-06`/`HC-07`/`HC-09`/`HC-12`/`HC-13`/`HC-15`

## 背景

三条对外承诺的命令在全新克隆上一律崩栈：`agentops.loop.plan --check`、
`agentops.inventory`、`agentops.memory.check`（`HC-09`）。这已经是同一根因在**一天之内第四次**
出现——第一次是 `HC-07` 的守卫策略 `paths.yaml`。

根因不是"忘了 cp"，而是两类文件被写在同一条加载路径上：

- 版本控制里的**模板** `*.example.yaml`（评审/演练夹具，必须入库才能教人字段口径）；
- 被 `.gitignore` 判为**运行现场**的 `backlog.yaml` / `lessons.yaml` / `registry.yaml` / `projects.yaml`
  （必然写着本机绝对路径、他人战线在途状态、当日漂移读数）。

现场文件为什么不入库：`scripts/check_privacy.py` 把 `/home/…` 与账号名判为私有信息，
一份带本机路径的卡库入库，发布前扫描必红；而 `HC-01`/`HC-13` 已经两次证明
"顺手把现场提交进去"的真实代价是替别人固化状态。

## 决策

- 现场文件继续不入库；**读不到时由加载器回退模板**，统一收口在
  `agentops/paths.load_yaml_with_example(path, label)`，规则三条：
  现场优先 → 模板补空位并往 stderr 打一行 `{LABEL}_FALLBACK` → 两份都缺才硬失败，
  且报错指名 `cp <模板> <现场>`，不甩 traceback。
- 回退**只补空位**：现场存在时绝不改优先级，由用例反向断言（不是口头承诺）。
- 模板必须在本仓自证：`case`/`evidence_path`/`source_of_truth` 等路径字段只准指
  同一次克隆里 `ls` 得到的相对路径，下游布局（`tests/static/…`、`config/…`、`host/…`）
  不许出现在模板值里（`HC-12`）。只存在于下游的读数改判 `WARN 未接下游`，不算漂移。
- `.gitignore` 的判据**成对**写：现场产物必须被命中，模板与入库真源必须不被命中。
  单边规则会分别复发 `HC-13`（跑一遍承诺命令弄脏工作区）与 `HC-06`（宽泛规则吞掉交付物）。
- 中枢体检里 `projects.yaml` **不参与回退**，缺它只折成一行 `FAIL projects.yaml: …`；
  它的 `repo:` 是别的项目路径，回退等于让体检对着不存在的战线跑。

## 代价

- 裸克隆上看到的绿灯是"评审夹具绿"，不是投产绿；区分它的手段是 stderr 那一行告警，
  以及断口表——新克隆的人必须先读到 `docs/07` 那一节才知道自己处于哪种状态。
- 每个新写的加载器都得走那个助手；谁自己 `open()` 一遍，`HC-09` 就原样复发一次。
  唯一抓手是用例（`tests/test_example_fallback.py`、`tests/test_clone_bootstrap.py`），
  散文纪律此前已经挡过三次，没挡住。
- 模板内容被用例硬断言（`lessons.example.yaml` 条数钉为 5、`registry.example.yaml` 逐条
  `source_of_truth` 必须存在）：往模板里追加条目要同时改用例。这是刻意的摩擦，
  代价是「本仓正式教训库没有可入库落点」（见 `docs/03_自我学习日志.md` 末节）。
- `commit: HEAD` 这类锚点在无 `.git` 的快照分发里解析不了 → 快照只作阅读用，
  复算一律要求 `git clone`（`HC-15`，未修）。

## 曾被放弃的方案

- **把现场文件入库**：见「背景」第二段；隐私扫描必红 + 替别人固化在途状态。放弃。
- **教人 clone 后先 `cp` 一遍**（原文档就是这么写的）：把人肉步骤当成门禁，
  而且 cp 出来的空壳会伪装成"已配置"。同日仍复发四次，说明散文挡不住重构。放弃。
- **读不到就用内置默认值且不告警**：静默降级正是 `HC-03`/`HC-10` 那类
  "drift=0 照样绿"的成因，与本仓 D7「不可校验即硬失败出声」冲突。放弃。
- **给 `agentops/inventory` 造一份本仓的 `config/openclaw.json.example` +
  `host/hermes_config.host.yaml` 让它变绿**：那是下游战线的运行面，本仓凭空造出来
  等于新增一个假真源；改成 `WARN 未接下游` 承认覆盖面缺口。放弃。
- **在 `paths` 里做全局 monkeypatch/装饰器统一拦截所有 YAML 读**：回退语义与
  "这份文件是什么"绑定（`projects.yaml` 不许回退），做成全局反而要加例外清单。放弃。
