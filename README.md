# superAutoDataForge
大模型无人值守数据合成工具：自动出题、解题、描述续写与打分筛选，0 人工 judge，产出 SFT / RL 训练数据，人只负责出方向，Agent自动合成完整的多轮对话、多轮toolcall和多轮harness agent数据

先说清楚：这是过期版本，我手上已经有更好的系统了。这套代码能跑、能出样本，但打分一致性、主题覆盖和静态采样闭环都有明显毛病，留在这里当思路记录和可复现基线，别当成品看。详细的问题清单写在 [设计说明](docs/design.md)。

## 机制

**人只配方向，0 人工 judge。** 语言比例、主题权重、难度、分数门槛、端点并发、答题技能都写在 `config/config.json` 和 `skills/html-aesthetic.md` 里。出题、解题、描述续写、打分、按 `min_score` 分流到 `accepted.jsonl` / `rejected.jsonl` 全部由模型自主完成，中间没有人工审核。看板里的「通过 / 驳回」按钮和 `review.jsonl` 只是运维兜底，不算质检链路。

**RL 打分思路落在 SFT + RL 的静态采样上。** 同一题按角色调 ask / solve / judge，judge 按任务完成、质量、格式、风格、思考、步数等维度算分；过线就留样，分数只决定进哪个文件，不回传更新模型参数。这不是在线 RL，要改造成自动训练系统，还得在后面补周期性训练和回归评测。参考 Liquid（李天泽）的合成系统设计分享和 Ornith 数据合成系统（Ornith 只参考出题）的管线组织方式，借的是分段和出题思路，不是代码。

![0 人工 judge 的合成闭环](docs/synthetic-loop.svg)

**线程轮转。** `pool` 模式下请求按 `inflight / capacity` 挑当前最闲的端点；全空闲时按轮转起点分散，避免容量最大的端点把请求全吃掉。ask / solve / judge 共用同一端点的并发信号量，一个端点的 `concurrency` 是三个角色共享的总额度，不会 ask 占满后又额外给 judge 开一份。

![端点池轮转](docs/thread-round-robin.svg)

**手动线程配置。** `models.<name>.concurrency`（也认 `thread`）求和得到池容量，构成 `RunContext.slots`，再由 `ThreadPoolExecutor(max_workers=slots)` 起任务线程；`common.slots` 或 `--slots` 可以覆盖这个总数。调并发只改各端点的 `concurrency`，想临时压并发用 `--slots`。

![手动线程配置](docs/thread-config.svg)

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
