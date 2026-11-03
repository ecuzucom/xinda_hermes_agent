# robot-belt（虚构夹具仓库 / fixture repo）

一条分拣传送带上分拣机器人的**最小可跑代码**，供 `scripts/demo_bootstrap.py`
复制成临时 git 仓库来演练闭环。目录即分层：

```
src/belt/domain     纯领域核：状态机与不变量，零 IO、零框架、零 hardware import
src/belt/hardware   阈值与驱动适配：能力上限的单一真源
src/belt/control    规划层：经 hardware 的 capacity() 查询，不各自抄阈值
tests/static        分层契约用例（门禁的一部分，见 gate/policies.yaml 之外的第二道闸）
tests/unit          纯核单测
doc/                文档：宣称的每个数字旁边必须有复算命令
```

复算本仓现状（不要相信本文件里的任何数字，自己跑一遍）：

```bash
find src -name '*.py' | wc -l                                    # 模块数
python3 -m pytest tests -q                                       # 用例数与结果
python3 -m pytest tests/static/test_layering.py -q -o log_cli=1  # 分层违规清单
```

虚构项目：本目录内容不来自任何真实业务系统。
