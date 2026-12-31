# 运营素材包

给接手推广/运营的同学：文案、标签、配图、发布检查和口径都在这。**所有对外说法以本文件为准，别加戏。**

## 联系方式（对外统一留这个）

- 微信：`Xxxw0329`（备注：superAutoDataForge）
- 邮箱：`xiaohui032901@foxmail.com`
- 仓库：https://github.com/keyxh/superAutoDataForge

## 项目一句话

- **15 字**：无人值守的大模型数据合成工具
- **50 字**：人只配方向，AI 自动出题、解题、续写、打分筛选，产出 SFT / RL 训练数据。
- **100 字**：superAutoDataForge 是一个无人值守的数据合成工具。人只负责改配置定方向，出题、解题、描述续写、打分分流全程由模型完成，0 人工 judge。支持 chat、toolcall、agent 三条管线和 mix 混合调度，自带实时看板，产出可直接拿去训模型的多轮对话、工具调用和 Agent 轨迹数据。
- **英文一句**：An unattended LLM data synthesis pipeline: set the direction in config, and models handle question generation, solving, response rewriting, scoring and filtering end to end — zero human judges.

## 核心卖点

1. **0 人工 judge**：人只改配置，从出题到筛样本全自动；没有标注团队，也没有人工逐条审核。
2. **三条管线 + mix**：多轮对话、多轮 toolcall、harness agent 轨迹，按比重混合调度；一条命令跑一批。
3. **RL 打分思路落在 SFT + RL 静态采样**：judge 按维度打分，`min_score` 决定进通过还是驳回，拒绝理由留档可查。
4. **多模型端点池**：任何 OpenAI 兼容接口都能接，按负载挑最闲端点，ask / solve / judge 共享并发信号量。
5. **实时看板**：进度、事件回放、样本详情、评分细则、judge 理由、历史运行和报告；只读输出目录，跑完也能回看。
6. **有真实数据和模型背书**：仓库里四个已开源的微调模型，都是拿这套管线合成的数据训出来的（ModelScope + Hugging Face 双平台）。
7. **小巧、好改**：不到 60 个 .py 文件，配置驱动，适合当基线或者改造成自动训练系统的上游。

## 适合谁 / 用在哪

- 想批量产出 SFT / RL 训练数据、但不想养标注团队的团队
- 做数据合成、VR、蒸馏、Agent 训练的开发者
- 想研究「无人值守数据闭环」的学生和独立开发者：fork 下来改配置就能跑自己的方向

## 标签

**GitHub Topics（交给仓库管理员在 About 里填）**：

`synthetic-data` `data-synthesis` `llm` `vr` `sft` `agent` `tool-calling` `data-generation` `distillation` `training-data` `python`

**中文平台标签**：

`#大模型` `#数据合成` `#合成数据` `#SFT` `#RL` `#VR` `#Agent` `#ToolCall` `#模型训练` `#开源` `#AI工具`

## 平台文案模板

### 公众号 / 长文开头

> 训模型最缺的是什么？好数据。请标注团队太贵、太慢，自己写又不够多。
>
> 我们开源了一个小工具：**superAutoDataForge**。人只负责在配置文件里定方向——什么语言、什么难度、什么主题、多少条——剩下的出题、解题、写回答、打分、筛样本，全交给模型自己跑。
>
> 没有人工 judge。分数够高进 `accepted.jsonl`，不够进 `rejected.jsonl`，理由写得清清楚楚。跑完打开自带看板，哪道题过了、哪道题挂了、judge 为什么给这个分，一页全看完。

正文结构建议：解决什么问题 → 一张闭环图（`docs/synthetic-loop.png`）→ 三条管线各自产什么 → 真实看板截图（`docs/dashboard.png`）→ 用这套数据训出来的模型 → 怎么跑（三行命令）→ 联系方式（微信 `Xxxw0329`）。

### 小红书

> 开源了一个「自动造训练数据」的工具🔥
>
> 人只改配置定方向，AI 自己出题、自己解题、自己打分筛选，0 人工 judge。
> 一次跑完：多轮对话 + 多轮 toolcall + agent 轨迹全都有📦
> 还带实时看板，每条样本为什么通过/驳回都能看到👀
>
> 已经用它训出了 4 个开源模型（ModelScope / HF 都能搜到）
> GitHub 搜：superAutoDataForge
>
> 交流/合作：微信 Xxxw0329 ｜ xiaohui032901@foxmail.com

配图：`docs/reference-annotated.png` 或 `docs/synthetic-loop.png`（首图）、`docs/dashboard.png`（效果图）、`docs/architecture.png`（技术感）。

### 知乎回答 / 想法

> 我们做了个无人值守的数据合成管线，开源了：superAutoDataForge。
>
> 思路很直接：人不碰样本，只改配置定方向（语言、主题权重、难度、分数门槛、并发）。出题、解题、描述续写、打分、分流全由模型完成。RL 那套打分思路被我们放在 SFT + RL 的静态采样上：分数只用来筛样本，不更新参数，接回训练循环是后面的事。
>
> 目前支持 chat / toolcall / agent 三条管线加 mix 混合调度，产出可以直接拿去 SFT 或 RL 采样。仓库里有 4 个用这套数据训出来的模型可以对照看。
>
> 说清楚：这是过期版本，打分一致性和主题覆盖都有问题，当基线看。仓库地址和配置手册在评论区/主页，欢迎提 issue。

### 即刻 / 微博

> 开源了一个大模型数据合成工具 superAutoDataForge：人只配方向，出题、解题、描述续写、打分筛选 0 人工 judge，全交给 AI。chat / toolcall / agent 三条管线 + 实时看板，已有 4 个用它的数据训出来的模型。过期版本，当基线用。GitHub 搜 superAutoDataForge，交流微信 Xxxw0329。

### X / Twitter（英文）

> Open-sourced superAutoDataForge: an unattended LLM data synthesis pipeline.
>
> Set the direction in config → models generate questions, solve them, rewrite responses, score and filter. Zero human judges.
>
> chat / toolcall / agent pipelines + live dashboard. 4 fine-tuned models trained on its data are already public.
>
> Repo: github.com/keyxh/superAutoDataForge

### V2EX / 掘金 / 技术社区

> 标题：开源一个无人值守的大模型数据合成工具（chat / toolcall / agent + 看板）
>
> 分享一个自己写的 VR 数据合成管线。人只改 config 定方向，出题→解题→打分→分流全自动，没有人工 judge。支持多端点池调度、mix 混合配额、SFT / GRPO 两种采样、实时看板。代码不到 60 个 py 文件，配置驱动，好改。
>
> 已知问题也直说：这是过期版本，judge 分数有一定漂移，主题覆盖靠手调权重，静态采样没接回训练循环。
>
> 仓库：https://github.com/keyxh/superAutoDataForge ，配置手册在 docs/config-guide.md。有问题欢迎回帖或加微信 Xxxw0329 / 邮件 xiaohui032901@foxmail.com。

## 配图清单

| 图 | 用途 |
| --- | --- |
| `docs/reference-annotated.png` | 参考来源说明（李天泽分享原图 + 我们改了什么），长文/知乎用 |
| `docs/synthetic-loop.png` | 主视觉：0 人工 judge 闭环，首图首选 |
| `docs/architecture.png` | 运行架构：入口 → 上下文 → 三条管线 → 端点到落盘 → 看板 |
| `docs/dashboard.png` | 真实看板截图：agent 批次 35 题 / 34 通过 / 均分 90.8 |
| `docs/thread-round-robin.png` | 机制图：端点池轮转 |
| `docs/thread-config.png` | 机制图：并发槽位怎么配 |
| `docs/social-preview.png` | 1280×640 社交分享卡片，发链接配图、上传仓库 Social preview |

## 常见提问怎么回

**Q：真的不用人看吗？**
A：不用。人只改配置文件，从出题到筛样本都是模型干。看板上有个可选的手动改判按钮，是运维兜底，不算在流程里。

**Q：数据质量靠谱吗？**
A：有 judge 打分和 `min_score` 门槛，驳回样本和原因都留档。但要如实说这是过期版本，分数一致性和主题覆盖有已知问题，适合当基线，不适合当成品吹。

**Q：用什么模型跑？**
A：任何 OpenAI 兼容接口。仓库配置里给了 mimo、deepseek、qwen 三个官方端点和本地模型示例，key 都是占位符，自己填。

**Q：能训出什么？**
A：chat 多轮对话、toolcall 多轮工具调用、agent 轨迹和交付物。仓库里有 4 个用它数据训出来的开源模型（LFM2.5 / Qwen3.6 / Qwen3.8 LoRA 和 Qwen3.5-4B-Loop），可以自己去 ModelScope / Hugging Face 看。

**Q：和 Ornith / 其他合成系统什么关系？**
A：出题环节参考了 Ornith；整体分段和迭代思路参考了李天泽（Liquid）的合成系统设计分享，但去掉了人工审核、人工校准，改成 0 人工 judge。原创部分是自己写的管线代码和工程实现。

**Q：为什么叫 superAutoDataForge？**
A：Auto + Data + Forge，自动造数据。和作者另一个项目名一个系列。

## 涨 Star 打法（按优先级）

1. **仓库门面先补齐**（网页设置，10 分钟）：About 一句话保持现状；Topics 填 `synthetic-data` `data-synthesis` `llm` `vr` `sft` `agent` `tool-calling` `data-generation` `distillation` `training-data` `python`；Settings → Social preview 上传 `docs/social-preview.png`；打一个 `v1.0.0` Release。
2. **模型卡反向导流**（最有效）：四个已开源模型的 Hugging Face / ModelScope 模型卡里加一句「训练数据由 superAutoDataForge 合成：https://github.com/keyxh/superAutoDataForge」。看模型的人正好是目标用户。
3. **中文社区首发**：V2EX「分享创造」、即刻、小红书、知乎想法、掘金，标题带痛点（「不想养标注团队，用 0 人工 judge 的管线自己造训练数据」），配 `docs/social-preview.png` 或 `docs/synthetic-loop.png` 首图，文案照抄上面模板。同一篇内容别在多个群反复刷。
4. **海外同步**：X 发英文推（模板见上），Reddit `r/LocalLLaMA`、`r/MachineLearning` 和 Hacker News 的 Show HN 可以各发一次，标题用 `Show HN: Unattended LLM data synthesis with zero human judges`，正文直接贴仓库链接和一句已知限制。
5. **投稿开源榜**：HelloGitHub、GitHubDaily、AI 工具集这类聚合号/周刊，附一段 100 字简介 + 首图 + 联系方式，被收录一次能带一波稳定流量。
6. **留存与转化**：有人在 issue / 评论提问当晚回复；star 过 50 后加 README 首屏「Star History」图；定期把新产出（新模型、新数据批次）更新到 README「用这套数据训的模型」。

**节奏建议**：先朋友圈/群拿前 20–30 个初始 star（GitHub Trending 看短时增量），同一天集中发社区，首图统一用 `docs/social-preview.png`。别买 star，别群发 spam。

## 发布前检查

- [ ] 仓库 About 已填：一句话简介（用仓库当前描述）+ Topics（见上）
- [ ] Settings → Social preview 已上传 `docs/social-preview.png`
- [ ] README 图片都能正常显示（GitHub 网页打开检查一遍）
- [ ] LICENSE 显示 MITNC-1.0（GitHub 对自定义协议会显示「View license」）
- [ ] 四个模型卡已加回链到本仓库
- [ ] 发布时留联系方式：微信 `Xxxw0329`、邮箱 `xiaohui032901@foxmail.com`
- [ ] 转发到群里/平台时别只丢链接，带一张首图（`docs/social-preview.png` 或 `docs/synthetic-loop.png`）

## 运营口径（别越线）

- 必须提一句「过期版本，手上有更好的系统」，别包装成最新最强。
- 不承诺「一键出高质量数据」「效果吊打人工」这类话；只讲做了什么、产出什么、有哪些模型在用。
- 不暴露任何 API key、服务器地址、内部路径。
- 李天泽的图引用时保留「参考」署名，别写成自己的原创。
- 不刷 star、不搞标题党，这个项目卖点是「真跑通过、有数据、有模型、代码小」。
