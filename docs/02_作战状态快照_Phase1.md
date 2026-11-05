# 作战状态快照 — Phase 1（2026-11-03）

> **层定位**：这是**时点快照**（记录层，`docs/README.md` §1），只追加不改写。
> 想知道**现在**打到哪一步，看三条现役真源：
> `registry.legion.yaml`（战线真值表）+ `python3 scripts/legion_preflight.py`
> （逐战线台账预检，实测 `PREFLIGHT_OK divisions=3`）+ `05_待批卡方案简报.md`（人类闸门队列）。
> 本文里凡与 `08_四项目勘察事实清单_Phase2.md` 冲突的数字，以 08 的实测口径为准。

| 战线 | Phase 1 结果 | 关键提交 | 门禁真值 |
|---|---|---|---|
| inspect_robot_ws | AG-15..18 四卡登记 + **AG-17 执行完成**：patrol 决策逻辑抽 `PatrolPlanner`（新 270 行纯 stdlib，阈值全由调用方注入），RED 51 例先行→包内 80 passed、合跑 118 passed，12 场景新旧输出逐字等价对账；零新增绿→红 | `509a666` 登记 / `ef01fe6` 执行（develop, 未push）| BACKLOG_OK tasks=18 {done:14, planned:3, review:1}；ci/static.sh 532 passed/1 skipped/1 failed——唯一红为他人 WIP 引起的 doc/05 数字漂移，与基线逐字一致 |
| xinda_zy | **W0 破冰成功**：`xinda-module-tms-order` surefire 首跑 **112/112 绿**（47 份报告落盘），上游 xinda-common 71/71、common-domain 18/18（含 ArchUnit）全绿；XD-01..04 卡草案随报告产出 | 报告 `项目文档/测试破冰_W0_尝试报告_20261103.md`（工作区 132 项脏变更 diff 为空，未污染） | 根因修正：非「fd OOM」——是 ①`${revision}`+flatten 互锁（53 个 .flattened-pom.xml 被 git 跟踪，正规 install 即污染）②tms-order 2 个测试类引用不存在的 `Order`/`Address` ⇒ **HEAD 单独不可编译**，蓝本「样板冻结✅」宣称失实 ③hs_err 是 G1 SIGSEGV，`-Xmx1g`+单镜像 settings 可避 |
| yiye-main | YY-00 清场 25 件归档(20 git mv rename100%) + 5 脚本路径参数化 + **YY-01 第二轮诊断完成（status=review）**：reactor 红与 JDK/Maven 无关，根因 3 处逐条可复现——①他人未提交 pom 自指 `${revision}` ②他人未提交 ai-compliance 属性名拼错 ③HEAD 结构性缺陷(member 依赖聚合件)；工具链配方 JDK17+`-Drevision` 立即可用；全程隔离 worktree，主工作区零污染 | `1cbad863` 清场 / `adb773e8a7` 诊断（pro, 未push） | `docs/agent/BUILD_BASELINE_20261103.md` 命令/结果矩阵 29 份原始日志；最大杠杆=@OperateLog 统一供给 ≈55 错（提案 YY-01.5） |

## 风险登记（需人类复核）

1. **yiye-main 脏索引**：约 2.4 万条他人在册 `phpcode→archive/phpcode` 暂存条目未提交且工作区缺文件（staged_load 实弹复现 staged=23931 BLOCKED）；另有他人未提交的 pom 缺陷（自指 `${revision}`、属性名拼错）须由其主人收口，agent 不重复写入（YY-01 修复路线 §3）。YY-02 开工前必须先复核该索引。
2. **inspect_robot_ws**：`test_doc_facts` 红为 doc/05 静态文件数漂移（48→49，多出他人未跟踪 `tests/static/test_safety_keys.py`），待该 WIP 提交后随卡整改。
3. **调度已接**：hermes 4 jobs（三项目工作日 09:15/09:30/09:45 tick + 周日 20:00 军团复盘），ticker heartbeat 正常。
4. **inspect 静默漏库风险**：他人 staged 的 `.gitignore` 新增 `test/` 规则，导致 `src/**/test/` 包内 pytest 交付物被静默忽略（既有 `test_progress.py` 从未入库）。建议收敛为 `/test_results/` 或加 `!src/**/test/`；AG-17 新用例已 `git add -f` 强制入库规避。

## 教训收编

已迁移至 `03_自我学习日志.md`（HC-01..06，其中 HC-01/02/03 已钉住，04/05/06 待用例化）。原 L-CAND-1/2 即 HC-01/02。

> ⚠ 2026-11-04 追加：该表当日已从 HC-06 续写到 **HC-20**，其中 HC-07/08/09/10/11/12/13/16/19/20 已钉住，
> HC-04/05/06/14/15/17/18 仍是 `pinned-pending`。上面那句"HC-01..06"是本快照的时点口径，不代表日志现状；
> 现状一律以 `03_自我学习日志.md` 那一张表为准。复算条数：
> `grep -c '^| HC-' docs/03_自我学习日志.md`，输出即现状条数——**不在此写死数字**（写死就会漂，
> 本行原先写的「→ 17」在它同一天就过期了）。而且**没有机器在核对这张表的语义**：
> `tests/test_lessons.py` 测的是中枢的候选去重/晋升/过期逻辑，不读本文档——别把它当门禁。
> （`tests/test_doc_facts.py` 只核它**每行列数一致**，见 `HC-19`；哪条状态是真是假仍然只有人眼。）

## Phase 1 收口（2026-11-04 凌晨）

- 三线台账全部升格为 YAML 真源：inspect 18 卡 / xinda `xinda-consume/agentops/backlog.yaml` 4 卡（新建并 BACKLOG_OK）/ yiye 5 卡（新增 YY-01.5 @OperateLog 杠杆卡，commit `cf736a93c2`）。
- YY-01 实验 worktree 已回收（X1 一行修复证据存 `agentops/runs/YY-01/X1_one_line_fix.diff`）。
- 四条 hermes cron 提示词已同步台账现实（confirm 无锚点不执行 / HC-06 add -f / staged_load 前置 / 周报走 agentops_hub 管道）。
- **Phase 1 自主可完成项清零**；下一步全部卡在人类闸门：批准 AG-18（纯增测试）、AG-15/16（安全面）、收编三仓库他人 WIP、复核 yiye 脏索引。
