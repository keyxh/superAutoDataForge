# VR 数据合成管线（v001）

先说清楚：这是过期版本，我手上已经有更好的系统了。这套代码能跑、能出样本，但打分一致性、主题覆盖和静态采样闭环都有明显毛病，留在这里当思路记录和可复现基线，别当成品看。详细的问题清单写在 [设计说明](docs/design.md)。

面向大模型的无人值守数据合成工具（LLM synthetic data generation / data synthesis pipeline）。人工只配置方向与参数，从出题、解题、描述续写到打分分流全程由模型自主完成，不需要人工标注、人工 judge 或逐条审核。

参考 Liquid（李天泽）的合成系统设计分享和 Ornith 数据合成系统（只参考出题）的管线，内置 chat、toolcall、agent 三条合成管线和 mix 混合调度：多模型端点池按负载轮转，VR / VR 打分思路落在 SFT + RL 的静态采样上，按分数阈值筛样本、留驳回理由，产出可直接用于监督微调和强化学习采样的对话、工具调用与 Agent 执行轨迹数据。带实时看板、评分细则、失败审计和手动并发配置，适合当数据合成基线、蒸馏数据产线，或改造成自动训练系统的上游管线。

![看板实际运行截图：agent 批次 35 题、34 通过、均分 90.8](docs/dashboard.png)

上面这张是真实跑完的一批 agent 数据，看板直接从 `output/` 读，不用管线进程还活着。

## 训练出的模型

下面的模型都是用这套管线合成的数据训练的，仓库放这儿：

| 模型 | ModelScope | Hugging Face |
| --- | --- | --- |
| LFM2.5-24B-A2B-8K-Agent-LoRA | [WWWHHX](https://www.modelscope.cn/models/WWWHHX/LFM2.5-24B-A2B-8K-Agent-LoRA) | [wh-wh-wh](https://huggingface.co/wh-wh-wh/LFM2.5-24B-A2B-8K-Agent-LoRA) |
| Qwen3.6-35B-A3B-8K-Agent-LoRA | [WWWHHX](https://www.modelscope.cn/models/WWWHHX/Qwen3.6-35B-A3B-8K-Agent-LoRA) | [wh-wh-wh](https://huggingface.co/wh-wh-wh/Qwen3.6-35B-A3B-8K-Agent-LoRA) |
| Qwen3.8-27B-8K-Agent-LoRA | [WWWHHX](https://www.modelscope.cn/models/WWWHHX/Qwen3.8-27B-8K-Agent-LoRA) | [wh-wh-wh](https://huggingface.co/wh-wh-wh/Qwen3.8-27B-8K-Agent-LoRA) |
| Qwen3.5-4B-Loop | [WWWHHX](https://www.modelscope.cn/models/WWWHHX/Qwen3.5-4B-Loop) | [wh-wh-wh](https://huggingface.co/wh-wh-wh/Qwen3.5-4B-Loop) |

文档：

- [训练出的模型](docs/models.md) — 上面四个模型的仓库链接
- [设计说明](docs/design.md) — 参考来源、为什么去掉人工 judge、踩过的坑和已知问题
- [配置手册](docs/config-guide.md) — 每个字段干什么、换模型/加端点/调线程怎么改
- [怎么跑](docs/quickstart.md) — 环境、命令、产物
- [架构说明](docs/architecture.md) — 代码层实际怎么跑的
- 图：[闭环](docs/synthetic-loop.svg) · [线程轮转](docs/thread-round-robin.svg) · [手动线程配置](docs/thread-config.svg) · [运行架构](docs/architecture.svg) · [参考原图（过期）](docs/reference-legacy-workflow.jpg)

环境用 WSL Ubuntu，agent / toolcall 要在 Linux shell 里跑。Python 3.10+，装 `requirements.txt` 里的三个包：

```bash
cd /mnt/d/xx/distill_code/final/v001
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
```

`config/config.json` 已经配好全部参数，预置 mimo、deepseek、qwen 三个官方公开端点和一条本地模型示例（`http://127.0.0.1:8080/v1`，`api_key: xxxxxxxx`），都不含真密钥。填好要用的端点密钥、从 `api` 三个角色里删掉不用的行就能起：

```bash
.venv/bin/python main.py                    # 按配置跑 mix 100 条
.venv/bin/python main.py serve --port 8899  # 只看板
.venv/bin/python main.py list               # 历史批次
```

仓库里不放真密钥，`config/config.json` 和各文档都是占位符；自己跑时把对应端点的 `api_key` 填上即可。
