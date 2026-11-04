# 0002 · 卡 ID schema 从单战线前缀泛化为多前缀

- 状态：Accepted
- 日期：2026-11-04
- 实现：commit `f92539f` `fix(schema)+test: backlog 契约去单战线残留`
- 相关：`../agentops/schemas/backlog.json`、`../tests/test_backlog_schema.py`、
  `02-card-schema.md` §0、教训 `HC-08`

## 背景

框架 v1 的 schema 是从 inspect_robot_ws 单项目成形的，卡 ID 校验硬编码 `^AG-`。
2026-11-04 凌晨的 tick 预演实爆：xinda 与 yiye 两条战线的台账 **100% 过不了**
`plan --check`——除了 ID 前缀，还有 `risk_level: none`、`depends_on` 里塞散文、
缺 `evidence`、裸冒号被 YAML 读成映射等问题。三项目共用一张法典，但 schema 只认一条战线。

## 决策

- v1 卡 ID 泛化为 `^[A-Z]{2,4}-[0-9]{2,3}(\.[0-9])?$`：允许 2~4 字母战线前缀
  （`AG`/`XD`/`YY`/`FC`）、2~3 位序号、可选 `.N` 子卡（`YY-01.5`）。
- 三条用例钉住边界（`tests/test_backlog_schema.py`）：多前缀放行 / 松散 ID 拒 /
  根 `scope` 必填。
- tick 提示词加一句「完工必过 `plan --check`」，把机判前置到写卡动作。

## 明确不做

- **不去统一 v1 与 v2 的 ID 规则**。v2 中枢方言继续用 `^T-[A-Za-z0-9_-]+$`。
  两套方言的必填集、`owner` 是否枚举、`lane` 有无都不同，合并 schema 会让
  三战线在途台账全部失效——改为在 `02-card-schema.md` §0 写清"先选方言"。
  （复算：`python3 -c "import json;print(len(json.load(open('schemas/backlog.json'))['properties']['tasks']['items']['required']))"` = 13；
  同法读 `agentops/schemas/backlog.json` = 12。）

## 代价

- `^[A-Z]{2,4}-` 允许了语义模糊的前缀（任何大写缩写都合法），前缀含义只靠约定与
  `registry.legion.yaml` 的 division id 对应，schema 层不再能识别"这张卡属于哪条战线"。
- 子卡 `.N` 使卡号不再是分支名的唯一安全形式（`YY-01.5` 里的点需要包装脚本处理）。
- 泛化后**松散 ID 仍然会被拒**，历史台账若要迁入必须先清洗字段，这是一次性成本。
