# superAutoDataForge

[中文](README.md) · English

An unattended LLM data synthesis toolkit: question generation, solving, response rewriting, scoring and filtering — **zero human judges**. You set the direction in config; the models do the rest, producing SFT / RL training data (multi-turn chat, tool calls and harness-agent trajectories).

> This is a legacy version; a better system exists. It runs and produces usable samples, but judge consistency, topic coverage and the lack of a closed training loop are known limitations.

## Features

- **0 human judges** — edit `config/config.json` (languages, topic weights, difficulty, score threshold, skills, concurrency) and walk away. Generation, solving, rewriting, scoring and filtering run end to end.
- **Three pipelines + mix** — `chat` (multi-turn dialogue / coding), `toolcall` (multi-turn tool calls), `agent` (harness environment, trajectory and deliverables); `mix` blends them by weight.
- **RL-style scoring on static SFT / RL sampling** — judge scores decide whether a sample lands in `accepted.jsonl` or `rejected.jsonl`; thresholds, pass rates and rejection reasons are all recorded. Parameters are not updated.
- **Multi-model endpoint pool** — any OpenAI-compatible API works (mimo, DeepSeek, Qwen, local vLLM / llama.cpp, …). The default `pool` scheduler picks the least-loaded endpoint by `inflight / capacity`; all three roles share one semaphore per endpoint.
- **Live dashboard** — progress, event replay, sample table, rubric, judge reasons, history and reports. Reads `output/` only, works even after the run process exits.
- **Small and hackable** — under 60 Python files, config-driven; a decent baseline or upstream for an automatic training loop.

## How it works

```text
config direction → ask (question + env) → solve (trajectory) → judge (rubric score) → accepted / rejected
```

1. An endpoint pool routes ask / solve / judge requests round-robin by load.
2. Each job runs ask → solve → judge; score ≥ `common.min_score` goes to `accepted.jsonl`, otherwise `rejected.jsonl`.
3. Everything is appended to `events.jsonl` and rendered by the built-in dashboard (`main.py serve`).

More diagrams and details (Chinese): [README.md](README.md), config reference: [docs/config-guide.md](docs/config-guide.md).

## Models trained on data from this pipeline

| Model | ModelScope | Hugging Face |
| --- | --- | --- |
| LFM2.5-24B-A2B-gguf-train-agent-lora | [WWWHHX](https://www.modelscope.cn/models/WWWHHX/LFM2.5-24B-A2B-gguf-train-agent-lora) | [wh-wh-wh](https://huggingface.co/wh-wh-wh/LFM2.5-24B-A2B-gguf-train-agent-lora) |
| Qwen3.6-35B-A3B-gguf-train-agent-lora | [WWWHHX](https://www.modelscope.cn/models/WWWHHX/Qwen3.6-35B-A3B-gguf-train-agent-lora) | [wh-wh-wh](https://huggingface.co/wh-wh-wh/Qwen3.6-35B-A3B-gguf-train-agent-lora) |
| Qwen3.8-27B-gguf-train-agent-lora | [WWWHHX](https://www.modelscope.cn/models/WWWHHX/Qwen3.8-27B-gguf-train-agent-lora) | [wh-wh-wh](https://huggingface.co/wh-wh-wh/Qwen3.8-27B-gguf-train-agent-lora) |
| Qwen3.5-4B-Loop | [WWWHHX](https://www.modelscope.cn/models/WWWHHX/Qwen3.5-4B-Loop) | [wh-wh-wh](https://huggingface.co/wh-wh-wh/Qwen3.5-4B-Loop) |

Synthesized dataset:

| Dataset | ModelScope | Hugging Face |
| --- | --- | --- |
| Lingyue-SFT-8K-16K | [WWWHHX](https://www.modelscope.cn/datasets/WWWHHX/Lingyue-SFT-8K-16K) | [wh-wh-wh](https://huggingface.co/datasets/wh-wh-wh/Lingyue-SFT-8K-16K) |

## Quick start

WSL Ubuntu, Python 3.10+:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
# fill api_key for the endpoints you use, remove unused ones from api.ask / solve / judge
.venv/bin/python main.py                    # mix 100 samples
.venv/bin/python main.py serve --port 8899  # dashboard
```

## Contact

- WeChat: `Xxxw0329` (note: superAutoDataForge)
- Email: `xiaohui032901@foxmail.com`

## License

[MITNC-1.0](LICENSE) (MIT + No Claude): free to use, modify, distribute and sell for everyone except Anthropic, its affiliates, and Claude-operated systems; derivative works must keep the same exclusion.
