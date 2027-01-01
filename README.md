# superAutoDataForge

[English](README.en.md)

大模型无人值守数据合成工具：自动出题、解题、描述续写与打分筛选，0 人工 judge，产出 SFT / RL 训练数据，人只负责出方向，Agent自动合成完整的多轮对话、多轮toolcall和多轮harness agent数据

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-orange.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![PRs Welcome](https://img.shields.io/badge/PRs-Welcome-brightgreen.svg)](https://github.com/keyxh/superAutoDataForge/issues)

**联系 & 交流**：微信 `Xxxw0329`（备注：superAutoDataForge） · 邮箱 `xiaohui032901@foxmail.com`

> 过期版本，手上有更好的系统。能跑、能出样本，但打分一致性、主题覆盖和静态采样闭环都有问题。

## 目录

- [这是什么](#这是什么)
- [合成闭环](#合成闭环)
- [机制](#机制)
- [用这套数据训的模型](#用这套数据训的模型)
- [快速开始](#快速开始)
- [目录结构](#目录结构)
- [常见问题](#常见问题)
- [联系与交流](#联系与交流)
- [License](#license)

## 这是什么

- **没人 judge**：人只改 `config/config.json` 定方向（语言、主题、难度、分数门槛、技能、端点并发），出题、解题、描述续写、打分、按 `min_score` 分流全交给模型。
- **三条管线 + mix**：`chat`（多轮对话 / 代码问答）、`toolcall`（多轮工具调用）、`agent`（harness 环境 + 轨迹 + 交付物），`mix` 按权重混合调度。
- **RL 打分思路用在 SFT + RL 静态采样**：judge 分只决定样本进 `accepted.jsonl` 还是 `rejected.jsonl`，不更新参数；分数阈值、通过率、拒绝理由都落盘可查。
- **多模型端点池**：OpenAI 兼容接口，任何一家模型都能接；`pool` 调度按 `inflight / capacity` 挑最闲端点，三角色共享同一个信号量。
- **自带看板**：实时进度、事件回放、样本表、评分细则、judge 理由、历史运行和报告；只读 `output/`，进程停了也能回看。
- **开源可改**：配置驱动、源码不到 60 个 .py 文件，适合当数据合成基线或改造成自动训练系统的上游。

## 合成闭环

参考了李天泽（Liquid）合成系统设计分享里的这张图，借了它的分段和迭代思路，但去掉了人工审核、人工校准，改成 0 人工 judge，人只配方向；出题环节另参考 Ornith：

![李天泽合成系统设计分享原图（标注了 v001 的改动）](docs/reference-annotated.png)

![合成闭环](docs/synthetic-loop.png)

## 机制

人只配方向，0 人工 judge：`config/config.json` 和 `skills/html-aesthetic.md` 定语言、主题、难度、分数门槛和端点并发；出题、解题、打分、按 `min_score` 分流全交给模型。RL 打分思路落在 SFT + RL 静态采样，分数只筛样本，不更新参数。

端点池按 `inflight / capacity` 挑最闲的，全空闲时轮转分散；ask / solve / judge 共用端点信号量。默认 `schedule: pool` 走多模型轮转，配置模板以 mimo 为例（另带 deepseek、qwen 和本地模型示例）；并发手配：各端点 `concurrency` 求和得到 `RunContext.slots`，`--slots` 可覆盖。

![线程轮转](docs/thread-round-robin.png)

![手动线程配置](docs/thread-config.png)

![运行架构](docs/architecture.png)

![真实看板：agent 批次 35 题、34 通过、均分 90.8](docs/dashboard.png)

## 用这套数据训的模型

下面这些模型都是用这套管线合成的数据训练的，仓库放这儿：

| 模型 | ModelScope | Hugging Face |
| --- | --- | --- |
| LFM2.5-24B-A2B-gguf-train-agent-lora | [WWWHHX](https://www.modelscope.cn/models/WWWHHX/LFM2.5-24B-A2B-gguf-train-agent-lora) | [wh-wh-wh](https://huggingface.co/wh-wh-wh/LFM2.5-24B-A2B-gguf-train-agent-lora) |
| Qwen3.6-35B-A3B-gguf-train-agent-lora | [WWWHHX](https://www.modelscope.cn/models/WWWHHX/Qwen3.6-35B-A3B-gguf-train-agent-lora) | [wh-wh-wh](https://huggingface.co/wh-wh-wh/Qwen3.6-35B-A3B-gguf-train-agent-lora) |
| Qwen3.8-27B-gguf-train-agent-lora | [WWWHHX](https://www.modelscope.cn/models/WWWHHX/Qwen3.8-27B-gguf-train-agent-lora) | [wh-wh-wh](https://huggingface.co/wh-wh-wh/Qwen3.8-27B-gguf-train-agent-lora) |
| Qwen3.5-4B-Loop | [WWWHHX](https://www.modelscope.cn/models/WWWHHX/Qwen3.5-4B-Loop) | [wh-wh-wh](https://huggingface.co/wh-wh-wh/Qwen3.5-4B-Loop) |

合成出的数据集：

| 数据集 | ModelScope | Hugging Face |
| --- | --- | --- |
| Lingyue-SFT-8K-16K | [WWWHHX](https://www.modelscope.cn/datasets/WWWHHX/Lingyue-SFT-8K-16K) | [wh-wh-wh](https://huggingface.co/datasets/wh-wh-wh/Lingyue-SFT-8K-16K) |

## 快速开始

WSL Ubuntu，Python 3.10+：

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
# 先在 config/config.json 里填好要用的端点 api_key，并从 api 三个角色里删掉不用的端点
.venv/bin/python main.py                    # mix 100 条
.venv/bin/python main.py serve --port 8899  # 看板
```

常用命令：

```bash
.venv/bin/python main.py chat -n 30         # 只跑 chat
.venv/bin/python main.py toolcall -n 10     # 只跑 toolcall
.venv/bin/python main.py agent -n 20        # 只跑 agent
.venv/bin/python main.py mix --ratio 6:1:3  # 自定义三管线比重
.venv/bin/python main.py list               # 列出历史运行
```

配置怎么写看 [docs/config-guide.md](docs/config-guide.md)；运营素材看 [docs/operations-kit.md](docs/operations-kit.md)。

## 目录结构

```text
main.py                 入口：chat / toolcall / agent / mix / serve / list
config/config.json      全部配置（端点、主题权重、难度、mix 配额、技能挂载）
datapipe/core/          配置、端点池、运行上下文、事件、通用工具
datapipe/pipeline/      chat / toolcall / agent 管线与 mix 调度
datapipe/judge/         评审、评分细则与奖励计算
datapipe/server/        实时看板、SSE、历史运行与报告
skills/                 解题技能（会拼到 solve 的 system prompt 末尾）
docs/                   配置手册、运营素材、示意图
```

运行产物写到 `output/<时间戳>-<随机码>/`：`accepted.jsonl`、`rejected.jsonl`、`events.jsonl`、`samples/`、`report.json`、`meta.json`。

## 常见问题

**需要什么模型才能跑？** 任何 OpenAI 兼容接口都行。填好 `models` 里的 `base_url` / `api_key` / `model`，再从 `api` 三个角色里删掉不用的端点。

**真能出训练数据吗？** 能，仓库里四个用本管线数据微调的模型就是证据。但这是过期版本，分数一致性、主题覆盖有已知问题，当基线看。

**支持 Windows 吗？** 代码不依赖系统调用，但默认环境是 WSL Ubuntu；Windows 原生没测过。

**没有 GPU 能跑吗？** 能，合成只调 API；解题/评审里需要执行代码的环境要求也不高。

## 联系与交流

- 微信：`Xxxw0329`（加好友备注：superAutoDataForge）
- 邮箱：`xiaohui032901@foxmail.com`

问题、建议、合作、想交流数据合成或训练都欢迎联系。如果这个项目对你有帮助，点个 Star ⭐ 支持一下。

## License

[MITNC-1.0](LICENSE)（MIT + No Claude）：其他人照常免费使用、修改、商用和分发，唯独 Anthropic 及其关联方、Claude 系产品与爬虫不在授权范围内；衍生作品需保留同样条款。
