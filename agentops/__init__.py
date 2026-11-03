"""agentops — Agent 自治迭代基础设施（L2：分支 + 门禁 + 人工合并）。

定位
    宿主侧工具层：任务卡状态机、路径分级守卫、golden 评测、运行记录、教训与技能
    晋升提案、本机 Agent 清单。**不是 ROS 包**，不进 colcon，不碰运行时链路。

边界（与 AGENTS.md §0 三条铁律一致）
    * 本包不做任何安全判定：阈值只在 `src/rosclaw/config/safety_config.yaml`
      与 `safety_validator.cpp`；guard 只回答“这次改动需要谁签字”。
    * 不新增 ROS 通路 / MCP server / 喷放入口；对 Agent 的能力面只做**收窄**。
    * 任何“为了让门禁变绿”的放宽（删用例、改期限、关闸）都会被 guard 判为 human
      级并拒绝无审批的合并。

为什么 `__init__.py` 只放文档
    与 `insp_evidence/__init__.py` 同一条纪律：一旦这里 import 了 yaml/jsonschema，
    `python3 -c "import agentops.paths"` 在没有可选依赖的机器上就会整片失败。
"""
