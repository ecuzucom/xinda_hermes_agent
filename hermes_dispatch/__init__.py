"""任务卡下发、控制、调整与执行状态查看的仓内入口。

规范真源：docs/14-task-dispatch-and-execution-view.md（FR-D 下发 / FR-V 查看）与
docs/18-worktree-priority-and-card-sets.md（工作树形态、优先级三段同尺）。
本包做四件事：
  submit   经 `hermes kanban create` 在指定看板创建一张卡（白名单校验 + 审计，不拼 shell），
           工作树四种形态 scratch/worktree/worktree:<path>/dir:<path> 都能显式指定；
  control  生命周期动词白名单（start/pause/resume/block/release/stop/finish/move/link/unlink），
           只映射到 kanban 的既有子命令，不代理 dispatch/daemon/chat；
           link/unlink 把「谁先谁后」落成板上的依赖边，取卡顺序由看板派发器自己决定，
           不靠人反复 pause/release 手工调度；
  adjust   改卡面字段与钉模型（edit / set-model）；
  status   复用 hermes_board.kanban 的只读观察层按卡/按板查看执行情况。
不直写看板库，不读取任何凭据。
"""
from __future__ import annotations

__all__ = ["cli"]
