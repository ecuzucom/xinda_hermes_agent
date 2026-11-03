# Agent 派单与合入门禁规则（教训卡落地）

> 实现: `gate/fileops_gate.sh` | 教训卡: T-LC-FILEOPS-ESCALATE-01, T-LC-UNTRACKED-GATE-01
> 文中 `check_*.py` / `check_card_*.sh` 一类脚本由被指挥的项目仓提供（hub 不复制仓内工具），本文件只固化口径。

## R1 大批量文件操作一律外派复杂任务档
- 单卡涉及 **>50 个文件移动/修改** → 外派高能力档（`<complex-task-cli> --cwd <项目 repo> -- "<卡 prompt>"`，要落地改动才加 `--write`，只读分析一律不加）。本地档曾一次删 675 个源文件并自创重构模块，**本地小模型禁止承接批量文件操作**。
- 失效 key 对应的云端档（401 起）**不再是任何卡片的派发目标**；用户明确恢复并复测前别再往那条链派单。
- 外派产出一律照过 R2 对账与 R4 tracked 门禁；`--write` 不等于免门禁合入。
- 本地档仅用于: 单文件/双文件小改、只读分析+单文档产出、机械 git 分类。
- hub 自动闭环同链：卡片显式标 `lane: complex` → executor 用该项目 `projects.yaml` 的 `complex_agent_cmd`（复杂任务档 `--write`，cwd 落隔离 worktree）；**未配 complex_agent_cmd 的 complex 卡直接 error 拒跑**，不静默退回小模型。缺省（无 lane 字段）仍是本地档；agent 日志头写 `# lane:`、runs 台账 note 写 `lane=complex` 便于复盘哪档干的。

## R2 合入前强制对账（移动类产出）
- `fileops_gate.sh reconcile <worktree> <dest>`: git status D 清单必须与目标目录文件 **comm 差集为 0** 且无非根层删除，否则整单拒收、`git checkout -- .` 回退。

## R3 prompt 红线用白名单动作枚举
- 写"只允许: 编辑A/B两文件 / git mv 根层文件到 archive / 新增单文档+commit"，不写"禁止乱改"式黑名单（黑名单对本模型族约束力弱）。

## R4 派单前 tracked 门禁
- `fileops_gate.sh tracked <repo> <files...>`: 目标文件不在 HEAD → 该卡**不能走 worktree 隔离**（agent 会越出改主工作区且不可回滚，见 BUILD-001 事故）。改走主工作区直接执行 + 人工确认。

## R5 配置类 YAML 产出必过 safe_load_all
- 本地小模型改 YAML 有**丢缩进**破坏层级的既往缺陷；合入前 `fileops_gate.sh yaml <files...>`（多文档文件用 safe_load_all 而非 safe_load）。

## R6 沙箱型 CLI 的 worktree 提交模式
- agent 在 worktree 内 `git add/commit` 会因 `.git/worktrees` 元数据只读而失败（含 --add-dir 主仓偶发无效）；产出照收，**外层代提交**是标准动作，不算 agent 失败。

## R7 CLI 适用性结论（实测，非评测分数）
- 沙箱写码档: 主力（本地档），必须与 worktree 隔离配合使用。
- oneshot 问答档: 只适合纯问答（无文件写权限，产出由外壳落盘）；**其无头写模式经会话工具链派发会被安全分类器硬拦**——会话内只派只读审阅棒，写卡交 timer 或人工执行脚本（T-LC-YOLO-HEADLESS-BLOCK-01 实证）。
- 文件监听类 CLI: 若 watcher 递归监听 `/` 会致 inotify 风暴并假死（4/4 假死即退役）；版本不支持收窄监听时别调参续命。
- 复杂任务外派档: 默认只读、落地需显式 `--write` 且照过 R2/R4；**可写 cwd 必须由配置声明的白名单根目录限定**，本文件不写机器路径（见 `templates/projects.example.yaml` 的 `repo` 字段）。
- 网关型档: 响应 >180s 的通道仅留 intake 台账用途，不进执行链。

## R8 done 必须附主分支 commit 短 SHA（2026-11-01 T-LC-DONE-VS-MERGED-01）
- 卡标 done 前跑 `analysis/check_done_merged.py`；产出未进主分支的 done 一律撤回为 in_progress。human 档卡的 done 只能由人工合入后给出。
- 主干口径 = HEAD + develop + main + master 全部在册候选（项目仓可能以 worktree 打开，产出实际进 develop；本仓无 main 时别只对着 HEAD 判，2026-11-02 曾因此把两张已进 develop 的卡误撤回 review）。
- 2026-11-02 补 `DONE_NO_EVIDENCE`：无 `agent/<卡号>` 分支且 message-直提口径也落空的卡，过去一律打 `DONE_NOBRANCH` 默认放行，T-X-DOC-001 据此挂着 done 而实际未开工（evidence 路径在工作树与各主干树都不存在）。现在若 evidence 含仓库相对路径且在任何主干树里查不到 → 报 DONE_NO_EVIDENCE 并以 exit=1 阻断；绝对路径(/tmp 现场日志)与纯文字证据不参与判定，改打「需人工看卡面」。
- 修法只有两种，不接受第三种: 把产出真提交进主干（并发脏工作树场景属人工动作），或把卡撤回 in_progress 并在 note 写清实测证据。

## R9 派单前两复测（T-LC-PREMISE-RERUN-01 / T-LC-PATH-SCOPE-01）
- `bash analysis/check_card_premises.sh`：report 静态结论(数字/目录态/配置态)转卡前必实测，偏差写进卡 note。
- `python3 analysis/check_card_scope.py`：allowed_paths 含仓外绝对路径(~/**、/开头)或外层同名目录 → 结构性不可验收，先改卡再派单。
- 派单前核对卡 owner/status 与 backlog 近 15 分钟写入痕迹（`analysis/list_open_cards.py` 为必查项）——同库存在并发指挥会话，防双写同卡（T-LC-ORCHESTRATOR-CLAIM-01）。

## R10 通道先探针后派单
- 任何多棒派发前，先对目标通道发一次单词探针（`<complex-task-cli> -- "只回复两个字: OK"`，4s 级），探针失败即整批改派下一可用档，禁止带病起跑。
- 复杂任务默认档 = 高能力 CLI（默认只读、落地需 `--write` 且照过 R2/R4）；云端档仅在用户明确授权并复测通过后恢复资格。
- 事故依据: 某云端 key 于 23:19 起 401，事实核对棒 92 万 token 白烧、构建棒未起跑即灭；探针 20 秒即可拦截。

## R11 废弃模型通道必须从全部配置面摘除，不得作兜底
- 摘除点覆盖各 CLI 的配置面：`~/.codex/config.toml`（provider 块）、`~/.codex/*.config.toml`（改名 `*.disabled-<日期>`，原内容留 `.bak-<日期>`，不物理删除以便审计）、`~/.hermes/config.yaml`（别名删除 + profile 的 `fallback_providers` 清空）、`~/.openclaw/openclaw.json`（agent fallback 与 defaults 摘除，主模型回退本地模型，内存 `modelFallback` 同步）、以及 `~/.local/bin/` 下的云端档包装脚本（无显式环境变量时 exit 1 并指向复杂任务档）。**只在一个入口停用等于没停。**
- 复测：各 CLI `login status` 无 config warning；全部配置面 `safe_load_all` 通过且废弃模型引用为 0；路由用例断言绿。
- 不要为「恢复云端档」重新粘回这些块——按 R10，授权 + 探针复测通过后才重新登记。
