# 架构说明（robot-belt 虚构夹具）

## 1. 分层与依赖方向

```
control  ──▶  hardware  ──▶  (设备/SDK)
   │
   └──────▶  domain（纯核，不许反向依赖任何东西）
```

允许的跨层边（白名单，**只减不增**，见 docs/05 §2）：

| 源 | 目标 | 原因 | 什么时候能删 |
|---|---|---|---|
| `src/belt/control/planner.py` | `belt.hardware.limits` | 迁移中：T-BELT-MOVE-001 把直读阈值改成 `capacity()` 查询 | 该文件不再 import 常量本体时 |

## 2. 三条铁律（由用例强制，不由本文强制）

1. **domain 零依赖**：`belt/domain/**` 不得 import `belt.hardware` / `belt.control` / 任何 IO 模块。
2. **阈值单一真源**：速度上限只在 `hardware/limits.py` 声明一次，其他层只能查询。
3. **不变量在核内**：非法状态跃迁必须由 `domain.assert_transition()` 抛出，
   不许散落在调用方"顺手判一下"。

守这三条的用例：`tests/static/test_layering.py`、`tests/unit/test_sort_state.py`。

## 3. 门禁口径

| 命令 | 判据 |
|---|---|
| `python3 -m compileall -q src` | 退出码 0 |
| `python3 -m pytest tests -q` | 全绿，用例数只升不降 |
| `bash gate/gates.sh .` | `GATES_OK` |

阈值/联锁/台架/部署相关路径属 `human` 档（见 `examples/robot-belt/gate/policies.yaml`），
自动闭环一律 denied。

## 4. 本文数字的来源

本文件刻意不写"多少个模块""多少条用例"这类数字——
文档宣称与实测漂移是跨项目反复出现的模式（docs/06 §5），要数字就自己跑 §3 的命令。
