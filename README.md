# 电商售后 Agent · 故障回放与回归测试

这个项目演示一个工具型 Agent 的退款调用如何在响应超时时被稳定复现、修复并纳入回归。所有订单和退款都是模拟数据。Python 3.11+，标准库即可运行。

## 两分钟演示

```bash
cd /agent-replay
bash demo.sh
python3 -m unittest -v
```

演示用同一个 JSONL 文件分别运行旧版和修复版。预期旧版退款 ID 为 1 和 2，修复版只有 ID 1，首次轨迹差异出现在重试的工具结果。测试进一步验证修复版重试拿回原 ID。

## 录制和回放

```bash
python3 replay.py record --implementation baseline --trace /tmp/my-timeout.jsonl
python3 replay.py replay --implementation baseline --strict --trace /tmp/my-timeout.jsonl
python3 replay.py replay --implementation fixed --trace /tmp/my-timeout.jsonl
```

录制使用独占创建，避免覆盖已有轨迹。默认脚本模型让超时和重试可复现。真实模型适配器使用 OpenAI 兼容的 Chat Completions API。设置 AGENT_API_BASE（包含 API 版本路径）、AGENT_MODEL、AGENT_API_KEY 后，加上 --live 和新的轨迹路径即可录制。真实模型可选择不同工具行为，每条轨迹记录其实际选择。

## 阅读顺序

1. replay.py 的 run 负责模型和工具循环。
2. Business.call 在 SQLite 提交后注入超时。修复版依靠申请 ID 唯一约束并返回原记录。
3. Trace 负责事件记录、严格对比和允许工具结果改变的固定决策回放。回放使用全新的数据库和原模型输出，实际执行当前工具代码。
4. test_replay.py 检查数据库最终结果、参数偏差、轨迹截断及离线模型隔离。

测试中的业务操作 ID 对应一次模拟请求。每次 CLI 执行使用独立临时数据库。使用固定决策回放可比较工具或后端实现。评估新的 prompt 或模型时，需要重新录制其行为。

参考 [AgentReplay](https://github.com/hassanzafarr/AgentReplay) 的录制回放思路，参考 [LangWatch Scenario](https://github.com/langwatch/scenario) 的场景测试思路。源码为本项目独立实现。
