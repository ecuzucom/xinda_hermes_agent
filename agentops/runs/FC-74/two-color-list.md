# FC-74 双色清单：hermes-agent 开源化前置卫生扫描（2026-11-07）

扫描器：`scripts/check_secrets.py` / `scripts/check_privacy.py`（--json，值一律 <redacted>）。
范围口径：全仓扫描后按 `git ls-files` 拆分——**推送门禁只看 tracked 面**（untracked 不进 commit）。

## 结论：**可推送**（tracked 红项已清零；黄项按策略保留）

## 红项（阻断推送）→ 已全部处置

| 文件 | 行 | 规则 | 处置 |
|---|---|---|---|
| agentops/loop/legion-backlog.yaml | 718,719 | local-username + local-home-path | `/home/<username>` → `<HOME>` 占位（sed 全局，备份 .bak-20261107_sanitize） |
| agentops/loop/legion-backlog.yaml | 1902 | local-username + local-home-path | 同上 |

复扫读数：tracked RED = **0**（privacy_scan_post.json 按 `file` 字段重算）。
处置后 `plan --check` → BACKLOG_OK tasks=73（字符串占位不改卡面契约）。

## 黄项（需复核，不阻断）→ 保留

| 文件 | 行 | 规则 | 保留理由 |
|---|---|---|---|
| agentops/loop/legion-backlog.yaml | 1013,1015,1027,1629 | workspace-abs-path | `/tools/workspace/...` 是卡库结构性约定（跨项目 allowed_paths/inputs 依赖绝对路径），全量改写属人类裁定档 |
| agentops/memory/lessons.candidate.yaml | 56 | workspace-abs-path | 同上（evidence_path 引用） |

untracked 面 52 处（projects.yaml、.bak、扫描输出自引用等）不进推送，不处置。

## secrets 扫描

- 全仓：**count=0**（secrets_scan.json，by_rule={}）——无凭据形态命中
- 牙齿用例：注入含 AKIA 形态假密钥 + 假私钥块的 scratch 文件 →
  `check_secrets.py` rc=1、count=3、命中 aws-access-key-id / private-key-block / secret-assignment
  三规则（判红成立）；scratch 已即时删除，未入库

## 门禁复核

- 处置后 `bash scripts/all_gate.sh` 复跑读数见 two-color-list 同目录 all_gate_rerun.log
- 已知面：all_gate 的 privacy 测试只扫 docs/ 档，legion-backlog 的 home 路径此前不在门禁视野
  ——本清单补的就是这个盲区（推送门禁 ≠ 五联门禁，口径更宽）
