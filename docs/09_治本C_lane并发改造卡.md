# 治本 C · agentops_hub · lane 感知并发改造卡（方案简报）— 2026-11-04

> **层定位**：记录层的**待批决策简报**（与 `05_待批卡方案简报.md` 同一队列，`docs/README.md` §2 有索引）。
> 「lane」的规范口径在 [`02-card-schema.md`](02-card-schema.md) §2 与
> [`03-gate-rules.md`](03-gate-rules.md) R1，术语定义在
> [`09-glossary.md`](09-glossary.md) §1；本文件只写这一次改造的取舍，不是长期规则。
> **2026-11-04 复核：本卡前置 1 仍成立**——`projects.yaml` 三个战线全部
> `enabled: false` 且 `agent_cmd: null`，即循环根本不派卡，C 的收益仍是 0：
> `python3 -c "import yaml;[print(p['id'],p.get('enabled'),p.get('agent_cmd')) for p in yaml.safe_load(open('projects.yaml'))['projects']]"`
> （同一次读取还撞到 `xinda-zy` 的 `backlog:` 指向一份 md 报告而非 YAML 卡库，见教训 `HC-10`。）

> 承接「1 止血 → 2 治本(A/B)」。A/B 已合并进 main(`783324b`)。
> 本卡是 **C 的设计与裁定**,不是已实现的代码。回复「批准 C」我才按 worktree+门禁流程动 `agentops_hub/loop.py`。
> **结论先行:建议暂缓,附触发条件。** B 已消掉绝大部分队头阻塞,C 的边际收益当前为 0、而风险为真。

## 背景:为什么 A/B 之后还惦记 C
现状 `agentops_hub/loop.run_project` 是 `for _ in range(max_cards)` **串行**逐张执行,
`executor.execute` 阻塞整个 tick 直到 agent 返回或 `timeout`。外部又有全局 `state/loop.lock`
flock 保证**单写者**。历史痛点:一张卡住的本地 9B 卡占着 1800–3600s 把后面卡全堵死。
- **A** 解决「瞬时故障→永久 blocked」;
- **B** 把本地卡超时降到 `local_agent_timeout`(默认 600s,沙盒实测配 60s)→ 卡死本地卡**快速回收**,队头阻塞已从「小时级」压到「分钟级」。
- **C** 想做的是**吞吐**:多卡并行,而不是排队。

## 干什么(若批准)
把「按项目 × 按卡」的全串行,改成 **项目内仍串行、跨项目并行**,并加 **lane 感知并发闸门**:
- `local` lane 并发上限 = **1**(单张 3060 12GB,`qwen3.5:9b-64k` 独占 10.7GB,两张本地模型必然互 evict → 更慢;见止血勘察);
- `complex`/云 lane 并发上限 = **N**(默认 2,可配 `projects.yaml: max_cloud_parallel`),因为云端不抢本机显存;
- 用 `ThreadPoolExecutor` 把阻塞的 `util.run_cmd` 摊到线程,主线程只做编排与记账。

## 攻击面(为什么不能轻率)——三个真实正确性陷阱
1. **backlog.yaml 并发写坏(最关键)**:`plan.set_status` / `requeue_transient` / `_bump_retry_count`
   都是「读全文→改一行→写 `path+".tmp"`→`os.replace`」。**同项目两张卡并发**会:
   (a) 读到彼此过期的快照 → 丢更新;(b) **共用同一个 `path+".tmp"` 文件名** → 互相截断/覆盖,
   `os.replace` 竞争可致 backlog.yaml 半截损坏。
   → **硬性约束:C 必须保证「每个 backlog.yaml 单写者」**。最省事的正确解 = **项目内串行不动**,
   只并行「跨项目」;绝不在同一 backlog 上并发。
2. **治理文件自动还原会反噬在途人工改动**:`executor` 每轮 `snapshot_integrity` 后
   `verify_integrity`,一旦发现 `agentops_hub/*.py`、`policies/*` 等治理文件变了就**从快照 copy2 还原**。
   本会话已多次撞到「另一 Qoder 会话实时改 `hermes_board/*`」。C 提高并发 = 更频繁触发还原窗口,
   **可能把人工在途的治理改动静默 revert 掉**。→ 批准 C 前必须先定:verify 只校验**本轮快照之后**的漂移,
   还是维持现状;并明确 C 期间 hub 治理文件冻结人工编辑。
3. **`loop.lock` 语义**:外层 flock 是**跨进程**单写者(systemd timer 与手跑互斥)。C 的并行是**进程内**线程,
   不破坏 flock;但记账文件(`state/<pid>/agent_runs.jsonl`、`last_loop.json`)同进程内多线程写也要按 #1 同样串行化。

## 验收(若批准,worktree 门禁口径)
- 新增集成用例:两项目各 1 张云卡 → 断言并行且两份 backlog.yaml **互不损坏**(逐字节可解析、无丢状态);
- 用例:同项目 2 张卡 → 断言**仍串行**(证明单写者约束生效);
- 用例:local lane 恒并发=1(信号量),complex 并发=N;
- `agentops_hub` 现有 `test_loop.py` 全绿不回归;`all_gate.sh` 五联全绿(SECRET/pytest/EVAL/LEGION/PREFLIGHT);
- 治理文件完整性:并发跑一轮后 `git diff` 证明 `agentops_hub/*.py` 未被自还原污染人工改动。

## 回滚
pathspec 限定单提交,未 push 前 `revert` 即净;并发度经 `max_cloud_parallel` 开关控制,
设为 1 即退化回今天的串行(等价旧行为),可灰度。

## 前置(批准前须先满足,否则 C 有害无益)
1. **≥2 个项目 `enabled:true` 且各自配了 `agent_cmd`**(现在 3 个项目全 `enabled:false`、`agent_cmd` 为空 → 循环根本不派卡,C 收益恒为 0);
2. 至少一条 **云/complex lane** 的真实在途队列(观测到排队延迟),纯本地卡的并行受 #1 显存上限=1,并行无意义;
3. 明确并**冻结** C 窗口内对 `hermes_board/*`、`agentops_hub/*` 的人工并发编辑(否则撞上攻击面 #2)。

## 建议
**暂缓 C。** 触发重建条件:上述前置 1+2 同时成立、且实测跨项目排队延迟成为瓶颈时再开。
理由:B 已把队头阻塞降到分钟级;C 引入的是并发正确性风险(backlog 写坏、治理自还原反噬人工改动),
而当前 0 启用项目使 C 收益为 0——典型「高成本、负期望」。把算力先投给真正卡人的
**Qoder-CN 云鉴权**(920 auth_failed)与巡检主链,回报远高于 C。
