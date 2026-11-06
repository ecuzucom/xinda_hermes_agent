---
name: legion-spec-driven-refactor
description: 任务卡驱动的多 agent 军团重构规程——基线复算、高 star 参照系调研、编卡（含人读镜像行）、五联门禁验证、白名单派单与失败归因。用于对多个 agent 主导的项目做 Spec/DDD/TDD 规范驱动优化（含前端体验），或为这类工作排程与留证。
---

# 军团规范驱动重构规程

对应 hermes-agent 仓：`docs/02-card-schema.md`（卡面方言）、`docs/03-gate-rules.md`（规则真源）、
`docs/04_军团台账.md`（人读镜像）、`docs/01_军团调度协议.md`（派单链）、`docs/14_*`（参照系出处对照）。

## 何时使用

- 要把「规范驱动 / Spec 驱动 / DDD / TDD 重构」落到多个项目上，且执行者是长期存在的 agent CLI。
- 要接着上一轮的卡库继续调度（不是从零起项目）。
- 要优化 agent 运维看板或管理后台的前端体验，并希望有可核对的借鉴基线。

不适用：单文件小修（直接改）、需要真人审批的运动/喷放/安全阈值/部署类动作（派单不等于授权）。

## 六步闭环（每步都要留「当场复算」的读数）

1. **基线**：`bash scripts/all_gate.sh` → 逐条记下五联各自的输出与测试条数。基线不绿就先归因，
   不要在红门禁上叠改动，也不要把「别人也是红的」当成自己可以红。
2. **真值面**：`python3 scripts/legion_check.py`（division 漂移）、`python3 -m agentops.inventory`
   （agent 名册）、`python3 -m agentops.loop.plan --file <台账> --check`（卡面契约）。
   若 inventory 打 `REGISTRY_FALLBACK`，说明现场登记表缺失、读到的是夹具数字而不是本机实况——
   先补现场文件再谈「统筹所有 agent」。
3. **参照系**：按项目族选高 star 出处（spec-kit / Kiro = 规范工件化与 EARS；superpowers /
   OpenAI agents = 验证门与四联 fail-fast；MetaGPT / CrewAI / Aider = 角色与按文件交接；
   Voyager / ExpeL / Letta = 教训验证后入库与记忆分层；ArchUnit / import-linter /
   dependency-cruiser = 架构适应度函数；前端看 shadcn-admin / vben / Langfuse / Tabler）。
   **产出必须是「机制 → 出处 → 落到哪张卡」三列表**，不是感想；明确写出本轮没采纳什么及其代价。
4. **编卡**：一张卡只一个可验收目标。十二必填字段齐（`id/objective/status/risk_level/owner/
   approval/inputs/constraints/acceptance/evidence/allowed_paths/depends_on`）。
   同步写人读镜像行，格式严格是：
   `- id: XX-99 · <status> · <risk_level> · <owner> —— 一句话`（用例逐字段对账，比卡号不够）。
5. **验证**：`plan --check` → 相关单测 → `bash scripts/all_gate.sh`。
   改门禁判据必须成对写「牙齿用例」（故意制造漂移必须判红），否则等于没写。
6. **派单与收口**：派单只走白名单入口（见 hermes_dispatch 技能）；tick 每轮 ≤1 张、同名卡去重、
   全局在飞闸生效时如实报告 `SKIP_*` 而不是重试。报告里分开写「做到哪 / 没做什么 / 谁在跟我抢同一棵树」。

## 卡面三条容易踩的机判

- **priority 方向**：数字越大越急，且 `depends_on` 的前置必须**严格比它更急**（相等即判红）。
  被依赖的卡先取号时就把 priority 排好，别指望事后改判据。
- **additionalProperties: false**：字段名拼错是被拒而不是忽略——`allowed_path` 少一个 s 等于没有边界。
- **一份卡库一种方言**：v1（战役台账，12 字段、`^[A-Z]{2,4}-` id、owner 受枚举约束）与
  v2（中枢，13 必填含 `priority`、`^T-` id、有 `lane`）不混写；迁方言属人类裁定档。

## 前端体验优化的取证姿势

- 先证「要改的文件真的存在」：`grep -rl <符号名> <项目根>` 命中数当场复算，再据此写卡。
  上游脚手架（如 vben 的 `useRenderLayout.tsx`）常和本仓实底（如 Element Plus admin）不同形，
  照字面派工会得到一张打不到目标的卡。
- 优先做**包裹层单点改造**（表格空/加载/错三态、表头吸顶、操作列固定、过滤态 ⇄ URL、
  语义 token 层 + 无闪烁暗色、状态色单源、KPI→明细下钻），一次改全站受益。
- 判「前端好不好」必须真跑起来看：起服务 + 浏览器实测主路径与边界态；
  单测与类型检查只能证明代码正确性，不能证明功能正确性。做不到就明说没验证。

## 硬红线（违反即停，不要「先改完再说」）

- 不放宽任何闸：schema required 集、guard 档位、`risk_level` 阈值、门禁步骤数、扫描目标范围。
- 不代提交、不覆盖、不 stash 他人未提交在制品；撞车就绕行并登记冲突。
- 凭据不进会话：需要密钥只引用变量名或文件路径；扫配置面只取路径/行号/变量名，值一律 `<redacted>`。
- 对外可见且不可逆的动作（推公开远端、删数据、动生产）先要人类点名授权；
  `--dry-run` 通过不构成发布许可，扫描器绿也不构成。

## 收口报告模板

```
基线读数：<五联逐条 + 测试条数>
本轮产出：<台账 tasks=N、新增卡清单、镜像已同步、门禁复算结果>
调度面：<派单 task id + 角色 + 在飞/去重读数>
未做与代价：<明确列出，含「判卷模型未开」「未推送远端」这类>
他人 WIP 冲突面：<文件清单 + 归属推断，不改不提交>
下一步：<按 priority 排序的两三张卡，各自缺什么>
```
