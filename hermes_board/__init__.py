"""hermes_board：agent CLI 会话与任务执行看板（只读观察子系统）。

设计约束（不可协商）：
- **只读**：只读取各 CLI 的会话库/日志，绝不写、删、重命名源文件。
- **不执行**：本子系统不含任何"执行命令/改配置/重启服务"的代码路径。
- **脱敏**：入库前对文本做密钥脱敏，只保留摘要与指纹，报告与仓库不落原文。
- **可离线**：采集/解析/统计/Web 全部标准库实现，不引外部依赖。

分层：
    sources.py  只读源发现 + 增量指纹
    adapters/   各 CLI 形态 → 统一事件流
    ingest.py   采集编排（发现 → 解析 → 派生 → 落库）
    derive.py   会话 → 任务 / 工具调用 / 模型调用
    issues.py   失败指纹化 + 七类归因
    lessons.py  经验提炼（规则兜底）
    kpi.py      指标聚合
    report.py   Markdown/JSON/CSV 报告
    server.py   本地只读 Web 看板
    cli.py      命令行入口
"""
from __future__ import annotations

__version__ = "0.1.0"

__all__ = ["__version__"]