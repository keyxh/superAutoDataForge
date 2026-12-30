# 用这套管线训练出的模型

下面四个模型是用 v001 合成的数据训练得到的，每个都在 ModelScope 和 Hugging Face 挂了仓库：

| 模型 | 底座 | 形态 | ModelScope | Hugging Face |
| --- | --- | --- | --- | --- |
| LFM2.5-24B-A2B-8K-Agent-LoRA | `LiquidAI/LFM2.5-24B-A2B` | LoRA adapter + LoRA GGUF | [WWWHHX/LFM2.5-24B-A2B-8K-Agent-LoRA](https://www.modelscope.cn/models/WWWHHX/LFM2.5-24B-A2B-8K-Agent-LoRA) | [wh-wh-wh/LFM2.5-24B-A2B-8K-Agent-LoRA](https://huggingface.co/wh-wh-wh/LFM2.5-24B-A2B-8K-Agent-LoRA) |
| Qwen3.6-35B-A3B-8K-Agent-LoRA | `Qwen/Qwen3.6-35B-A3B` | LoRA adapter + LoRA GGUF | [WWWHHX/Qwen3.6-35B-A3B-8K-Agent-LoRA](https://www.modelscope.cn/models/WWWHHX/Qwen3.6-35B-A3B-8K-Agent-LoRA) | [wh-wh-wh/Qwen3.6-35B-A3B-8K-Agent-LoRA](https://huggingface.co/wh-wh-wh/Qwen3.6-35B-A3B-8K-Agent-LoRA) |
| Qwen3.8-27B-8K-Agent-LoRA | `Qwen/Qwen3.8-27B` | LoRA adapter + LoRA GGUF | [WWWHHX/Qwen3.8-27B-8K-Agent-LoRA](https://www.modelscope.cn/models/WWWHHX/Qwen3.8-27B-8K-Agent-LoRA) | [wh-wh-wh/Qwen3.8-27B-8K-Agent-LoRA](https://huggingface.co/wh-wh-wh/Qwen3.8-27B-8K-Agent-LoRA) |
| Qwen3.5-4B-Loop（灵跃-4B-Looped） | `Qwen3.5-4B` | 合并后的完整权重 | [WWWHHX/Qwen3.5-4B-Loop](https://www.modelscope.cn/models/WWWHHX/Qwen3.5-4B-Loop) | [wh-wh-wh/Qwen3.5-4B-Loop](https://huggingface.co/wh-wh-wh/Qwen3.5-4B-Loop) |
