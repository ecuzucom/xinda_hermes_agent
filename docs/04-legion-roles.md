# 04 · 军团编制：七个角色

> 角色 ≠ 工具。同一个 CLI 可以承担不同角色；**同一张卡上执行者与评审者必须是不同主体**。
> 角色定义落在项目侧（提示词 + 可写范围 + 工具面），编排层只认卡上的 `owner` 字段。

## 1. 七个角色

| # | 角色 | 干什么 | 可写范围（卡上的 `allowed_paths`） | 交付物 | 由谁来评审它 |
|---|---|---|---|---|---|
| 1 | 参谋部（strategy） | 战略设计：上下文地图、通用语言表、ADR 裁决、波次编排 | `docs/**`、编排仓自身 | 上下文地图、术语表、ADR | 人类司令 |
| 2 | 工兵营（boundary mining） | 挖边界：写**现在必然失败**的静态契约用例 | `*/src/test/**`、`tests/static/**` | 失败清单 = 债务登记表 | 宪兵队 + 史官 |
| 3 | 突击队（implementation） | 聚合实现：纯领域核 + TDD 单测 | 指定单模块 `domain/**` | 聚合 + 单测 + 覆盖率基线 | 参谋部（口径）+ 宪兵队（门禁） |
| 4 | 辎重队（migration） | 迁移与接线：DAL/Repository/迁移脚本/模块装配 | `infrastructure/**`、`sql/**`（仅新增） | 迁移脚本 + 装配变更 | 人类司令（数据不可逆） |
| 5 | 宪兵队（gate & guard） | 门禁与守卫：gate 脚本、policy 漂移检测、合入前对账 | `ci/**`（通常属 human 级，只出 patch） | `gate-results.md` | 人类司令 |
| 6 | 史官（lessons） | 经验沉淀：候选教训 → 晋升为静态用例 | `projects/<id>/lessons.yaml`、`tests/**` | 晋升后的 `test_lesson_*.py` | 宪兵队 + 人类 |
| 7 | 人类司令（human commander） | 一切 🔒：commit/merge/tag、密钥轮换、生产配置、真实库 DDL、部署、实机动作 | — | 批准或否决 | —（不外包） |

角色的可写范围是**卡上写的**，不是提示词里"劝"的。`allowed_paths` 之外的任何改动，
执行器一律判 `denied` 并丢弃 worktree——角色边界由代码保证，不由措辞保证。

## 1.1 七个角色 → 卡上 `owner` 的实际取值（不可混用）

编制层是七个**职责**，schema 层是五个**枚举值**，两边不是一一对应。
v1 战役方言的 `owner` 受枚举硬约束（复算：
`python3 -c "import json;print(json.load(open('agentops/schemas/backlog.json'))['properties']['tasks']['items']['properties']['owner']['enum'])"`），
填错直接校验失败；v2 中枢方言的 `owner` 是自由字符串，靠本节口径约束。

| 角色（编制） | v1 `owner` 合法值 | 说明 |
|---|---|---|
| 参谋部 strategy | `architect` | 上下文地图、术语表、ADR |
| 工兵营 boundary mining | `engineer` | 只写测试目录，靠 `allowed_paths` 收窄 |
| 突击队 implementation | `engineer` | 与工兵营同值，用 `allowed_paths` + 卡号区分 |
| 辎重队 migration | `engineer` | 迁移脚本与装配；数据不可逆 → `risk_level` 通常 `human` |
| 宪兵队 gate & guard | `reviewer` | 门禁与守卫自身的改动属 human 级，通常只出 patch |
| 史官 lessons | `documenter` | 候选教训 → 用例 → `lessons.yaml` |
| 人类司令 | **不派卡** | 司令的产出落在卡面 `approval` 字段，不作为 `owner` 取值 |
| （编排者，非战斗角色） | `coordinator` | 拆卡、推进状态机、收口；v1 枚举里的第五个值 |

三点注意：

- `coordinator` 在 v1 枚举里存在，但**不在七个战斗角色之内**——它是编排位。
  把编排卡（如 `FC-02`）的 owner 写成 `engineer` 会让"执行者≠评审者"这条失去意义。
- 工兵营/突击队/辎重队共用 `engineer` 值，**区分它们靠 `allowed_paths` 而不是靠 owner**。
  这是 v1 枚举粒度不足的既成事实；不要为了"看起来更细"去改枚举——改枚举 = 改契约，human 级。
- hermes profile 侧只有三份定义（复算 `ls hermes_dispatch/profiles/` = `engineer`/
  `reviewer`/`readonly`），而 v1 的 `owner` 枚举有五个值（复算
  `python3 -c "import json;print(json.load(open('agentops/schemas/backlog.json'))['properties']['tasks']['items']['properties']['owner']['enum'])"`）——
  **对齐的只有 2 个，缺 3 个同名 profile**（`coordinator`/`architect`/`documenter`）；
  反方向也不齐：`readonly` 没有任何 owner 值指向它，它只服务只读勘察类任务。
  按调度协议"profile 缺位即失败"，这三类 owner 的卡落地前要补 profile 或显式改派，
  不能靠默认 profile 蒙过去。v2 方言的 `owner` 是自由字符串（不受枚举约束），
  所以这条缺口只作用于 v1 战役链路。

## 2. 执行者 ≠ 评审者（不可协商）

- 写代码的 CLI 不评审自己的产出；编排者评审，人类批准。
- **任何工具不得批准另一工具的任务卡**；工具之间不互派活：入口档不给攻坚档派单，
  批量档不评审编排档的结论。
- `--no-verify`、跳过门禁、伪造 `gate-results.md` = **立即终止该工具本轮全部任务**，
  并把该事件写成一张教训卡（见 06）。
- 双签场景（涉及权限语义、资金/不变量的卡）：执行 → 编排者评审 → 第二个工具复核 diff
  → 人类签字，四者缺一即未完成。

## 3. 并发四条规则（集团作战不踩脚）

1. **单写者**：同一模块、同一 worktree 同时只允许一个写 Agent。派卡前检查编排仓的
   `state/loop.lock` 与目标 worktree 的锁文件；主工作区有未提交改动时**不开工**。
2. **配额**：每项目每轮 ≤ 2 卡（与 `loop --max-cards 2` 一致）；跨项目并行 ≤ 3 路。
3. **依赖前置**：登记/止血波次未过不得开边界波次；边界用例未转绿不得开聚合搬迁。
   这条由卡上的 `depends_on` 机器保证，不靠人记（见 02 §4）。
4. **失败即弃**：卡失败 = `git worktree remove --force` + `git branch -D`，
   **禁止试图"修复脏状态"**。现场留在 `state/` 里供复盘，主分支一个字节不动。

补充两条来自实测的并发纪律：

- 认领卡之前看卡库近 15 分钟的写入痕迹（R9）。同一个卡库里存在多个指挥会话时，
  双写同一张卡是必然会发生的。
- 角色提示词里的工具面收窄（例如只读档不给写权限）通常是**安装期**选择而非运行时 ACL：
  单进程 CLI 换角色要重装配置，不会自动切换。不要把"提示词约束"当成"权限边界"。

## 4. 角色如何落到配置里

一个项目侧的角色定义至少包含四块（本仓 `examples/` 给出可读的骨架）：

```yaml
role: reviewer                 # 角色名 = 卡上 owner 的取值
runtime: <只读档>               # 工具面：读什么、能不能写
writable: []                   # 评审角色一律空
gate: ["bash ci/static.sh"]    # 它跑什么门禁（只执行固定命令，不拼 YAML 里的任意命令）
budget:                        # 变更预算，防无限迭代
  max_files: 8
  max_iterations: 3
  max_failed_verifications: 2
  stop_on_same_failure: true   # 同一失败指纹第二次出现即停
```

变更预算的意义：agent 的典型失败模式不是"做不出来"，而是"换个措辞继续撞同一个失败"。
`stop_on_same_failure` 把它变成硬停，停下来的产物是一张 blocked 卡 + 一条候选教训，
而不是第三轮重新烧掉的推理额度。
