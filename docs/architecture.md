# 代码层实际怎么跑

先看一眼真实界面，后面的说明都对应这张图上的数字：

![看板实际运行截图](dashboard.png)

这是 `20261217-101815-ws6m` 这一批 agent 任务跑完后的样子：35 个结果 / 35 题、通过 34、未过 1、均分 90.8、17 个任务槽。中间那排评分细则是 judge 按维度算出来的均分，下面表格每行是一条样本，带主题、Rtask 得分、verify 是否通过和 judge 理由。点任意一行能展开完整轨迹，HTML 产物可以直接在抽屉里预览，Python 产物能点运行。这是历史批次的数据，17 个槽是当时两台测试端点的容量之和；当前模板的槽位算法见 [配置手册](config-guide.md)。

## 看板不依赖跑批进程

`datapipe/server/runs.py` 开头写了约定：server 不读管线进程的内存状态，一切从 `output/` 目录扫。找批次、读 meta、数样本、放 SSE 事件，全靠文件。所以命令行跑完、进程退了，或者服务后起，看板都能看到同一份数据；反过来，进程被杀掉而 `meta.json` 还停在 `running`，看板会判成「无响应」，这就是历史批次里那批假运行状态的由来。

`main.py` 跑批时会顺手起一个看板线程，把 `run_id` 和输出目录传进去；`main.py serve` 则只起服务，不碰任何管线。默认端口随机，WSL 下建议固定 `--port 8899`，Windows 侧浏览器开 `http://127.0.0.1:8899/`。

## 一次请求走过哪些文件

| 环节 | 文件 | 实际做的事 |
| --- | --- | --- |
| 配置与 CLI | `main.py`、`datapipe/core/settings.py` | 解析参数，按 mtime 缓存 `config.json`，`section()` 把顶层 `api` / `common` 合并进指定管线 |
| 环境与端点池 | `datapipe/core/shellenv.py`、`datapipe/core/pool.py` | 启动时一次定死 shell 与 Python 路径；`Pool` 按 `base_url\|model` 去重建客户端，同端点三个角色共用信号量，按 `inflight/capacity` 选最闲的 |
| 任务上下文 | `datapipe/pipeline/base.py` | 建 `RunContext`，算 `slots`，开 `ThreadPoolExecutor(max_workers=slots)`，写 `meta.json` 和事件流 |
| 四条管线 | `chat/`、`toolcall/`、`agent/`、`mix.py` | 出题、解题、验证；`mix` 按时段和比重串调度三条子管线 |
| 评审与奖励 | `datapipe/judge/` | 按角色 rubric 打分、算奖励分、给通过/驳回理由 |
| 落盘与看板 | `datapipe/server/runs.py`、`app.py`、`report.py` | 分流写入 jsonl，`events.jsonl` 经 SSE 推给前端，顺带生成 `report.html` |

调度有两套。当前 `schedule=pool`：ask / solve / judge 不再各自锁一个模型，而是任意角色按「当前谁最闲」分到任意端点，端点容量是所有角色共享的上限。写成 `role` 则退回老模式，每个角色只用自己的那一组条目。槽位数的算法和手动覆盖见 [线程配置](thread-config.svg)，全空闲时怎么分散请求见 [线程轮转](thread-round-robin.svg)。

## 落盘的东西

每批一个 `output/<时间戳>-<随机码>/` 目录，核心文件：

- `meta.json`：配置快照、端点容量与角色调用统计、进度、均分。样本级问题排查先看它。
- `accepted.jsonl` / `rejected.jsonl`：按 `min_score` 分流后的样本，每行包含题面、轨迹、评审与 reward 拆解。
- `events.jsonl`：全量事件流，看板 SSE 回放的就是这个。那次 agent 批次 35 题写了 4.5 万行事件，所以前端只按 `tail` 拉尾部、分页渲染，不能一次全塞进 DOM。
- `review.jsonl`：看板人工改判的留痕。改判会连同样本跨桶搬迁、翻转 `accepted`，不只是追加日志。
- `samples/`：HTML、Python、agent 工作区等中间产物。
- `report.html`：单批离线报告，看板上也能直接打开。

前端模板在 `datapipe/server/templates/`，渲染逻辑在 `static/render.js`；`index.html` 是空批次时的兜底页，有批次时 `/` 直接重定向到最新一批的 `live/<run_id>`。

## 四条管线各自在做什么

chat（chatcode）先出任务规格，再生成骨架和首问，多轮对话后如果有可运行代码就提取出来执行评审，否则直接让模型评审。toolcall 先造工具环境，基于环境出题，每题采多解，记录工具调用轨迹，再用验证器重放核对。agent 先备好任务和环境，复制一份工作区给解题，记录命令与交付物，再复制一份干净的评审副本做验证，避免解题过程污染判定。mix 按 `mix` 配额和 `mix_ratio` 把这三种任务穿插调度，子批次名字带 `-chat` / `-toolcall` / `-agent` 后缀。

各管线的参数怎么改，见 [配置手册](config-guide.md)；设计上的取舍和已知问题见 [设计说明](design.md)；跑批命令见 [怎么跑](quickstart.md)。根目录的 `系统架构与运行流程.md` 和 `agent-workflow.png` 是更早的原始设计稿。
