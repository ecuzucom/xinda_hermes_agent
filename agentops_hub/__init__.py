"""agentops_hub：Workspace 级 Agent 自迭代中枢。

模块地图：
    config    项目登记（projects.yaml）与适配
    guard     交付路径守卫（auto/confirm/human + 内容红线）
    plan      任务卡状态机与工单
    lessons   教训库（候选 → 用例钉住 → 晋升）
    extract   遥测采集 + LLM/启发式经验蒸馏
    evals     golden 评测集（allow + must-deny）
    executor  git worktree 隔离执行 + 治理完整性快照
    release   门禁/合并/热重载/健康检查/回滚
    loop      编排器（systemd timer 入口）
    selfupdate 运行时 npm 包自升级（staging + 回滚）
    report    周报聚合
    runs      运行记录 JSONL
"""
__version__ = "0.1.0"