# 怎么跑

## 环境

必须在 WSL Ubuntu 下跑，agent 和 toolcall 要在真实 Linux shell 里建工作区、执行命令。Windows 原生 Python 不适用。Python 3.10 以上，装三个依赖：

```bash
cd /mnt/d/xx/distill_code/final/v001
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

`requirements.txt` 里是 `openai`、`httpx`、`flask`。启动时会打印一行 `[env]`，确认 shell 和 Python 路径，看到 Windows 路径就说明环境不对。

## 配置

`config/config.json` 已经配好全部参数，预置 mimo、deepseek、qwen 三个官方公开端点（`api_key: YOUR_API_KEY_HERE`）和一条本地模型示例（`http://127.0.0.1:8080/v1`，`api_key: xxxxxxxx`）。跑之前给要用的端点填真实 key，并把不用的端点从 `api` 三个角色里各删掉一行，否则占位符会报 401 或连接失败。细节看 [配置手册](config-guide.md)。

## 命令

```bash
# 按 config.json 默认跑
.venv/bin/python main.py

# 指定管线和条数
.venv/bin/python main.py mix -n 100 --port 8899
.venv/bin/python main.py chat -n 30
.venv/bin/python main.py agent -n 50 --mode grpo
.venv/bin/python main.py toolcall -n 10

# 只看板 / 列历史批次
.venv/bin/python main.py serve --port 8899
.venv/bin/python main.py list
```

常用的几个覆盖参数：`-n` 条数、`--mode sft|grpo`、`--slots` 任务槽、`--config` 换配置文件、`--output` 换输出目录、`--port` 固定看板端口、`--ratio` mix 比重（如 `6:1:3`）、`--no-open` 不自动弹浏览器。

`main.py serve` 默认绑 `127.0.0.1`，固定端口后 Windows 侧开 `http://127.0.0.1:8899/` 就能看。跑批结束看板会留着，`Ctrl+C` 退出。实际界面长这样：[dashboard.png](dashboard.png)。

## 结果在哪

每批落在 `output/<时间戳>-<随机码>/`：

| 文件 | 内容 |
| --- | --- |
| `accepted.jsonl` / `rejected.jsonl` | 按 `min_score = 60` 分流后的样本 |
| `events.jsonl` | 逐条事件流，看板 SSE 回放用 |
| `meta.json` | 配置快照、端点调用统计、分数汇总 |
| `review.jsonl` | 看板人工改判记录，会同步搬样本桶 |
| `report.html` / `samples/` | 单批离线报告与代码、工作区产物 |

`--mode grpo` 时同一题会采多条候选，看板结果视图能按组对比分数。想合并所有批次的通过样本，用 `datapipe/tools/` 下的合并脚本或自己扫 `accepted.jsonl`，注意别把中断批次的半成品算进去。

## 几个常碰的问题

**报缺 `openai` / `httpx`**：忘了 `. .venv/bin/activate`，或者依赖没装全。

**看板打不开**：WSL 里没固定端口时端口是随机的，看终端打印的 `[ui ]` 地址；跨系统访问就固定 `--port 8899`。

**agent 找不到 shell**：回到 WSL 里跑，入口的 `[env]` 行会显示 `/bin/bash`。

**上游 502 / 429**：把对应端点的 `concurrency` 调小（如 `models.mimo.concurrency`），或加 `--slots`，请求失败已有重试。

**`main.py list` 里出现「无响应」**：进程中断留下 `meta.json` 状态残留，删掉空壳目录或把状态改成 `finished` 即可，样本数据不受影响。

代码层细节看 [架构说明](architecture.md)，参数看 [配置手册](config-guide.md)，设计取舍和已知问题看 [设计说明](design.md)。
