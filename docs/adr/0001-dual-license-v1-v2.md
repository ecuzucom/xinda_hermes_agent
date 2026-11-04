# 0001 · v1 历史快照保留 MIT，新工程用 Apache-2.0

- 状态：Accepted
- 日期：2026-11（本仓开源化时定）
- 相关：`../LICENSE`（Apache-2.0）、`../LICENSE-MIT`、`../README.md` §License、`../NOTICE`

## 背景

本仓有两个世代的代码：`agentops/`（v1，从 inspect_robot_ws 泛化出来的项目内闭环，
2026-11 之前的 master 提交都围着它写）与 `agentops_hub/` + `hermes_board/` + `oagent/`
（v2 世代，中枢化重做）。要把整套东西开源发布时，历史提交里已经带着 MIT 声明，
直接改声明等于替历史改写许可。

## 决策

- **v2 新增工程（`agentops_hub/`、`hermes_board/`、`oagent/`、脚本与模板）：Apache-2.0**，
  主许可文件 `LICENSE`。
- **`agentops/` v1 框架与 2026-11 之前的历史快照：继续承认 MIT**，随仓附 `LICENSE-MIT`。
- `NOTICE` 说明机制级参照关系：本仓**不复制任何上游代码，只借机制**
  （`05-ddd-tdd-method.md` §4 那张表是"借什么"的清单，不是 vendored 依赖清单）。

## 代价与约束

- 双许可文件必须同时留在仓库里，任何打包/发布脚本都要带走两份 + `NOTICE`。
  ⚠ `NOTICE:66` 与 `.gitignore:10` 都点名发布前应跑 `scripts/sanitize_and_pack.sh`，
  而该脚本**当前不在仓库里**（`ls scripts/` 可复算）——发布链路存在宣称缺件，
  已登记为教训候选 `HC-11`；在补齐之前，发布前只能人工核对
  `python3 scripts/secret_scan.py . && python3 scripts/check_privacy.py .`。
  后一条会把**已 gitignore 的本地 `projects.yaml`** 也算进去（实测
  `hits=9 rules=workspace-abs-path`，来自本机接线文件而非入库内容），
  判读时只看入库文件是否干净。
  ✅ **2026-11-04 更正（本条约束已解除）**：`NOTICE` 与 `.gitignore` 两处文案已改为
  实测存在的三道脱敏门（`secret_scan.py` / `check_secrets.py` / `check_privacy.py`），
  幽灵脚本名只留在本 ADR 与记录层历史里；`tests/test_doc_facts.py` 已把
  「规范层引用的 `scripts/*` 必须存在」做成机判，`HC-11` 就此收编。
- 引用 v1 代码片段进 v2 时要人工确认方向：MIT → Apache-2.0 兼容，反向不行。
- 读代码的人容易误以为"两套框架 = 两个许可之外的两代产品"，所以许可差异**不是**
  v1/v2 的技术分界；技术分界见 `01-architecture.md` §2.1。

## 曾被放弃的方案

- **全仓统一 Apache-2.0**：会替 2026-11 之前的历史提交单方面改许可，放弃。
- **全仓保持 MIT**：放弃了 v2 世代想要的专利授权条款（Apache-2.0 §3），放弃。
