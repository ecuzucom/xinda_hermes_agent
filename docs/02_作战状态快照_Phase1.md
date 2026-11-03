# 作战状态快照 — Phase 1（2026-11-03）

| 战线 | Phase 1 结果 | 关键提交 | 门禁真值 |
|---|---|---|---|
| inspect_robot_ws | AG-15..18 四卡登记（fire_exec/rosclaw 拆分均 confirm 级） | `509a666` (develop, 未push) | BACKLOG_OK tasks=18；ci/static.sh 532 passed/1 failed/1 skipped + patrol 38 passed；唯一红为他人 WIP 未跟踪用例与 doc/05 数字漂移，未代改 |
| xinda_zy | W0 测试破冰进行中（详见 项目文档/测试破冰 报告） | — | mvn 首次真实执行结果见 XD 报告 |
| yiye-main | YY-00 清场 25 件归档(20 git mv rename100%) + 5 脚本路径参数化 + YY 四卡登记 | `1cbad863` (pro, 未push) | YY-01 编译试点=红：reactor 阶段 `version can neither be null/empty/blank`；环境 Maven3.9.9+JDK21 与 jdk8 声明不符 → 立 ADR 议题 risk=human |

## 风险登记（需人类复核）

1. **yiye-main 脏索引**：约 2.4 万条他人在册 `phpcode→archive/phpcode` 暂存条目未提交且工作区缺文件；本次以 pathspec 限定提交完全隔离，YY-02 开工前必须先复核该索引。
2. **inspect_robot_ws**：`test_doc_facts` 红为 doc/05 静态文件数漂移（48→49，多出他人未跟踪 `tests/static/test_safety_keys.py`），待该 WIP 提交后随卡整改。
3. **调度已接**：hermes 4 jobs（三项目工作日 09:15/09:30/09:45 tick + 周日 20:00 军团复盘），ticker heartbeat 正常。

## 教训候选（待用例化收编）

- L-CAND-1：在他人有 staged 改动的工作区提交，必须 `git commit -- <pathspec>` 限定路径，禁用裸 `git commit`（本次 inspect 首次提交裹入他人 .gitignore，soft-reset 重做纠正）。
- L-CAND-2：AGENTS.md 文档宣称的债务规模（33 脚本硬编码）须实测校准（实际 5 个）——卡 inputs 只信 grep 实测，不信文档。
