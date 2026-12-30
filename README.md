# superAutoDataForge
大模型无人值守数据合成工具：自动出题、解题、描述续写与打分筛选，0 人工 judge，产出 SFT / RL 训练数据，人只负责出方向，Agent自动合成完整的多轮对话、多轮toolcall和多轮harness agent数据

过期版本，手上有更好的系统。能跑、能出样本，但打分一致性、主题覆盖和静态采样闭环都有问题。

参考了李天泽（Liquid）合成系统设计分享里的这张图，借了它的分段和迭代思路，但去掉了人工审核、人工校准，改成 0 人工 judge，人只配方向；出题环节另参考 Ornith：

![李天泽合成系统设计分享原图（标注了 v001 的改动）](docs/reference-annotated.png)

## 机制

人只配方向，0 人工 judge：`config/config.json` 和 `skills/html-aesthetic.md` 定语言、主题、难度、分数门槛和端点并发；出题、解题、打分、按 `min_score` 分流全交给模型。RL 打分思路落在 SFT + RL 静态采样，分数只筛样本，不更新参数。

![合成闭环](docs/synthetic-loop.png)

端点池按 `inflight / capacity` 挑最闲的，全空闲时轮转分散；ask / solve / judge 共用端点信号量。并发手配：各端点 `concurrency` 求和得到 `RunContext.slots`，`--slots` 可覆盖。

![线程轮转](docs/thread-round-robin.png)

![手动线程配置](docs/thread-config.png)

![真实看板：agent 批次 35 题、34 通过、均分 90.8](docs/dashboard.png)

用这套数据训的模型：

| 模型 | ModelScope | Hugging Face |
| --- | --- | --- |
| LFM2.5-24B-A2B-8K-Agent-LoRA | [WWWHHX](https://www.modelscope.cn/models/WWWHHX/LFM2.5-24B-A2B-8K-Agent-LoRA) | [wh-wh-wh](https://huggingface.co/wh-wh-wh/LFM2.5-24B-A2B-8K-Agent-LoRA) |
| Qwen3.6-35B-A3B-8K-Agent-LoRA | [WWWHHX](https://www.modelscope.cn/models/WWWHHX/Qwen3.6-35B-A3B-8K-Agent-LoRA) | [wh-wh-wh](https://huggingface.co/wh-wh-wh/Qwen3.6-35B-A3B-8K-Agent-LoRA) |
| Qwen3.8-27B-8K-Agent-LoRA | [WWWHHX](https://www.modelscope.cn/models/WWWHHX/Qwen3.8-27B-8K-Agent-LoRA) | [wh-wh-wh](https://huggingface.co/wh-wh-wh/Qwen3.8-27B-8K-Agent-LoRA) |
| Qwen3.5-4B-Loop | [WWWHHX](https://www.modelscope.cn/models/WWWHHX/Qwen3.5-4B-Loop) | [wh-wh-wh](https://huggingface.co/wh-wh-wh/Qwen3.5-4B-Loop) |

## 跑

WSL Ubuntu，Python 3.10+：

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
.venv/bin/python main.py                    # mix 100 条
.venv/bin/python main.py serve --port 8899  # 看板
```

配置怎么改看 [config-guide.md](docs/config-guide.md)。
