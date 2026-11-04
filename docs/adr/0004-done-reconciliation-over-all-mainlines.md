# 0004 · done 对账覆盖全部在册主干，并新增 `DONE_NO_EVIDENCE` 阻断

- 状态：Accepted
- 日期：2026-11-02（`DONE_NO_EVIDENCE` 同日补）
- 实现：口径在本仓（`03-gate-rules.md` R8），脚本由**被指挥的项目仓**实现
  （历史锚点 `T-LC-DONE-VS-MERGED-01`，如 `analysis/check_done_merged.py`）
- 相关：`02-card-schema.md` §6（evidence 可复算铁律）、教训 `HC-07`（同类"宣称与库内实存不符"）

## 背景

两张卡挂着 `done`，其 `evidence` 里的仓库相对路径**在工作树和所有主干树里都查不到**
——实际根本没开工。同时另一侧暴露相反的错误：项目以 worktree 打开、产出实际进了
`develop`，而只对着 `HEAD` 判定的对账把两张已进 develop 的卡误撤回 `review`。

所以这一步要同时解决两个失败面：**假 done** 与 **误撤真 done**。

## 决策

1. **主干口径 = `HEAD` + `develop` + `main` + `master` 的全部在册候选**，
   不是"当前分支"，也不是"叫 main 的那条"。项目仓没有 `main` 时不许只按 `HEAD` 判。
2. **产出没进主干的 done 一律撤回 `in_progress`**；`human` 级卡的 done 只能由人工合入后给出。
3. 新增 **`DONE_NO_EVIDENCE`**：无 `agent/<卡号>` 分支且 message-直提口径也落空时，
   若 `evidence` 含**仓库相对路径**且在任意主干树里都查不到 → 报 `DONE_NO_EVIDENCE`
   并 `exit=1` 阻断。（旧口径 `DONE_NOBRANCH` 默认放行，正是它放过了那两张假 done。）
4. **绝对路径（现场日志）与纯文字证据不参与该判定**，改打「需人工看卡面」——
   机器不去推断它没有权限判的东西。
5. 修法只有两种，不接受第三种：把产出真提交进主干（并发脏工作树场景属人工动作），
   或把卡撤回 `in_progress` 并在 `note` 写清实测证据。

## 代价

- 多主干候选让对账**变慢且依赖本机在分支状态**：分支被删/未 fetch 时会漏判。
  因此该口径要求"全部在册候选"，宁可多查不可少查。
- `DONE_NO_EVIDENCE` 会**误伤合法情形**：evidence 用了相对路径但产物在 `.gitignore`
  范围内的项目会撞上（本仓自己的 `gate-results.md` 就是 ignored 文件）。这类卡的正确写法
  是改用可复算命令，或走"需人工看卡面"分支，而不是给门禁加豁免——**加豁免等于把洞留回去**。
- 脚本落在项目仓而非本仓：hub 不复制被指挥仓的工具，代价是三条战线的实现可能各自漂移，
  需要靠 R9 派单前复测兜。
