# 配置手册

这份只讲 `config/config.json` 怎么写。参数都是当前跑通的那套，改某一处不用去翻源码。配置按文件路径读，带 mtime 缓存，编辑保存后下一次启动生效；正在跑的批次不会被改配置打断，要换方向就停掉重起一条。

命令行参数优先级高于配置文件：`-n` 盖 `common.n`，`--mode` 盖 `run.mode`，`--slots` 盖 `common.slots`，`--ratio` 盖 `mix_ratio`，`--config` 换整份配置文件，`--output` 换产物根目录。想试新方向又不想动主配置，复制一份再 `--config config/config_test.json` 最省事。

带 `_note` 开头的键是给人看的注释，程序会跳过，可以随便写。

## 模型端点与调度

配置文件预置了三个官方公开 API 端点和一条本地模型示例，全部不带真密钥，ask / solve / judge 三个角色都引用了它们，靠温度区分：

```json
"api_defaults": { "timeout": 240, "rpm": 0 },
"models": {
  "mimo":     { "base_url": "https://api.xiaomimimo.com/v1",                  "api_key": "YOUR_API_KEY_HERE", "model": "mimo-v2.6-flash", "concurrency": 10, "rpm": 0,  "max_tokens": 32768 },
  "deepseek": { "base_url": "https://api.deepseek.com/v1",                    "api_key": "YOUR_API_KEY_HERE", "model": "deepseek-chat",   "concurrency": 10, "rpm": 0,  "max_tokens": 32768 },
  "qwen":     { "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "api_key": "YOUR_API_KEY_HERE", "model": "qwen-plus",  "concurrency": 5,  "rpm": 60, "max_tokens": 32768 },
  "local":    { "base_url": "http://127.0.0.1:8080/v1",                       "api_key": "xxxxxxxx",          "model": "local-model",    "concurrency": 2,  "rpm": 0,  "max_tokens": 32768 }
},
"schedule": "pool",
"api": {
  "ask":   [{ "model_ref": "mimo", "temperature": 0.9 }, { "model_ref": "deepseek", "temperature": 0.9 }, { "model_ref": "qwen", "temperature": 0.9 }, { "model_ref": "local", "temperature": 0.9 }],
  "solve": [{ "model_ref": "mimo", "temperature": 0.7 }, { "model_ref": "deepseek", "temperature": 0.7 }, { "model_ref": "qwen", "temperature": 0.7 }, { "model_ref": "local", "temperature": 0.7 }],
  "judge": [{ "model_ref": "mimo", "temperature": 0.2 }, { "model_ref": "deepseek", "temperature": 0.2 }, { "model_ref": "qwen", "temperature": 0.2 }, { "model_ref": "local", "temperature": 0.2 }]
}
```

**开跑前必做两步**：给你要用的端点填真实 `api_key`，并把不用的端点从 `api` 三个角色的数组里各删掉一行（`models` 里留着没关系，池子只建被 `api` 引用到的端点）。不删的话，占位符 key 或没起来的本地服务会报 401 / 连接失败并计入错误数。只想先用 mimo，就把三个角色数组缩成一条 `{"model_ref": "mimo", "temperature": ...}`。走本地模型时，把 `local.api_key` 的 `xxxxxxxx` 换成你本地服务要求的值（没鉴权就留着，或随便填个非空字符串），并按实际改 `base_url` 的路径和 `model` 名。

| 字段 | 含义 |
| --- | --- |
| `models.<name>.base_url / api_key / model` | OpenAI 兼容接口三件套，换供应商只动这里 |
| `concurrency`（也认 `thread`） | 这个端点的在途请求上限，ask / solve / judge 共用同一个信号量 |
| `rpm` | 每分钟请求上限，`0` 不限；上游按 RPM 限流时填实际值（qwen 预置 60） |
| `max_tokens` | 单次生成上限 |
| `api_defaults.timeout` | 单次请求超时秒数，默认 240 |
| `schedule` | `pool` 为端点池轮转；写成别的值（如 `role`）走老的角色模式 |
| `api.<role>[].model_ref` | 引用 `models` 里的哪个端点；也可直接内联 `base_url` / `model` |
| `api.<role>[].count` | 只在该条目上重复展开 N 份，用来临时抬高某个角色的条数 |
| `api.<role>[].temperature` | 角色温度；当前出题 0.9、解题 0.7、打分 0.2 |
| `chat.api` / `toolcall.api` / `agent.api` | 单条管线覆盖默认 `api`，合并而非整体替换 |

`api` 也支持老写法 `"api": {"base_url": ..., "model": ...}`，三个角色共用一条；不推荐，换角色温度不方便。

想再加一个 mimo 端点（比如同模型不同并发，或另一个 mimo 模型），在 `models` 里复制一份改个名字、填好 key，再去 `api` 三个角色里各补一条 `model_ref`。例如把 `mimo2` 加进池子：

```json
"models": {
  "mimo2": {
    "base_url": "https://api.xiaomimimo.com/v1",
    "api_key": "YOUR_API_KEY_HERE",
    "model": "mimo-v2.6-flash",
    "concurrency": 5,
    "rpm": 0,
    "max_tokens": 32768
  }
},
"api": {
  "ask":   [{ "model_ref": "mimo" }, { "model_ref": "mimo2", "temperature": 0.9 }],
  "solve": [{ "model_ref": "mimo" }, { "model_ref": "mimo2", "temperature": 0.7 }],
  "judge": [{ "model_ref": "mimo" }, { "model_ref": "mimo2", "temperature": 0.2 }]
}
```

`pool` 模式下请求按 `inflight / capacity` 挑当前最闲的端点，不是谁排在前面谁先上，也不是严格的一问一换。一个端点的 `concurrency` 是它给三个角色共享的总额度，不会 ask 占满后又额外给 judge 开一份。上游老报 502 或 429，先把 `concurrency` 调小（比如 10 → 4），再配 `rpm`，比改重试次数管用。

## 线程槽位怎么算

`pool` 模式下任务槽 = 所有被 `api` 引用端点的 `concurrency` 之和。当前四个模板全启用是 10 + 10 + 5 + 2 = 27 个槽，`ThreadPoolExecutor(max_workers=27)`；只留 mimo 一个就是 10 个槽。文档里那张看板截图是早期另两台测试端点跑的，显示 17 个槽，跟当前模板无关。

要临时压低并发，不必改配置：

```bash
.venv/bin/python main.py mix -n 20 --slots 4 --port 8899
```

或者在 `common` 里写 `"slots": 6` 作为长期值。优先级是 `--slots` > `common.slots` > 池子自动算出来的值。改槽位只影响同时跑几道题，不会改端点的 `concurrency` 上限；想真正给上游降载，得改 `models.<name>.concurrency`。机制图见 [thread-config.svg](thread-config.svg) 和 [thread-round-robin.svg](thread-round-robin.svg)。

## 跑什么、跑多少

```json
"run": { "pipeline": "mix", "mode": "sft" },
"common": { "n": 100, "grpo_samples": 3, "min_score": 60 },
"mix": { "chat": 45, "toolcall": 10, "agent": 45 },
"mix_ratio": "6:1:3"
```

`run.pipeline` 取 `chat`（含 chatcode）、`toolcall`、`agent`、`mix`，也可以不写，直接靠命令行子命令指定。`run.mode` 取 `sft` 或 `grpo`：`sft` 每题一条解；`grpo` 每题采 `common.grpo_samples` 条候选，同一题共享题面和首问，看板能按组对比分数。

`mix` 里的三个数字是实际配额，写整数就是固定条数，写 `{"min": 3, "max": 5}` 则每次运行抽一次，写 `0` 跳过该管线。`mix_ratio` 只管调度时按什么比重穿插三条管线（`chat:toolcall:agent`），不改总配额；`--ratio 6:1:3` 可临时覆盖。想快速试一小批，用 `-n`，不用动配置里的 `common.n`。

`common.output` 默认 `output`，每批落在 `output/<时间戳>-<随机码>/`；`common.seed` 默认 `20261126`，固定种子方便复现抽样分布。

## 门槛与答题技能

`common.min_score = 60`：judge 给分达到 60 进 `accepted.jsonl`，否则进 `rejected.jsonl`。当前 agent 批次的通过率 97%、均分 90.8，说明 60 对这类题偏松；想收紧先试 75 或 80，别一次拉到 90。

`common.answer_skill_path = "skills/html-aesthetic.md"` 会把这个 md（或目录下所有 md）拼到解题角色的 system prompt 末尾。做前端页面题时挂它，做后端或纯算法题可以留空：

```json
"common": { "answer_skill_path": "" }
```

## 出题方向

方向全靠权重配置，没有人工筛题。权重是相对值，每种语言的细主题表（`topic3`）内部求和保持 `1.0` 最省事，程序其实会自己归一，但手写时归一更容易看出偏移。

全局难度：

```json
"difficulty": { "profile": "easy", "levels": { "easy": 0.5, "medium": 0.4, "hard": 0.1 }, "max_level": 3 }
```

`profile=easy` 让简单题占大头，`max_level` 卡住上限。agent 管线有自己的 `agent.difficulty`，当前是 0.35 / 0.5 / 0.15，比全局更难一点，不受顶层 `difficulty` 覆盖。

chat 管线的三层分布：

- `chat.Topic`：语言占比，当前 web 0.45、py 0.25、java 0.08、go 0.06、rust 0.06、cpp 0.05、c 0.03、bash 0.02。
- `chat.topic2`：对话侧重，功能开发 0.4、逻辑 chat / 日常 chat / 指令遵从各 0.2。只想要开发题就写 `{"功能开发": 1.0}`。
- `chat.topic3.<语言>`：每种语言下的具体题目类型。web 有 30 类，2D、3D、H5 混在一起；py 19 类、java 13 类，等等。要加一类直接往对应语言里加键，要砍掉某类（比如不想要 3D）就把它删掉再归一。

agent 管线同理：`agent.topic` 是语言，`agent.topic2` 是任务形态，`agent.topic3.<语言>` 是细主题。当前 `topic2` 里 `env_fix 0.4 + env_check 0.4` 占 80%，主要练排错和环境检查；想多做从零搭环境，把 `env_new` 从 0.12 提上去，同时把前两项让出来。

toolcall 不用语言权重，靠 `toolcall.business` 这份业务清单轮转抽取（订单、库存、日志、报表等 24 项），加一行就多一种业务。`toolcall.multi = 0.4` 控制多轮比例，`questions_per_env = 3` 是每个环境生成几道题，`solve_max_steps = 10` 是解题步数上限。

agent 的解题后端在 `agent.miniagent`：

```json
"agent": {
  "miniagent": {
    "backend": "internal",
    "context_chars": 120000,
    "cli": { "enabled": false, "command": "claude -p {prompt}", "timeout": 900 }
  },
  "max_steps": 40,
  "solve_max_steps": 25
}
```

`backend=internal` 走内置循环；把 `cli.enabled` 改成 `true` 可以委托给本机 CLI，命令里用 `{prompt}` 和 `{workdir}` 占位。`max_steps` 是 agent 总步数，`solve_max_steps` 是单次解题步数。

## 评审步数

`chat.web_judge_steps = 2`、`chat.code_judge_steps = 4`，`chat.judge_max_steps`、`toolcall.judge_max_steps`、`agent.judge_max_steps` 都是 5。步数越大单条越慢，之前用 25 / 12 时耗时明显拉长、分数没见涨，才统一收到 5。一般不用动。

## 常见改动速查

| 想做的事 | 改哪里 |
| --- | --- |
| 填密钥后开跑 | `models` 下对应端点的 `api_key`，再从 `api` 三个角色里删掉不用的行 |
| 换模型或供应商 | `models.<name>` 的 `base_url` / `api_key` / `model` |
| 上游频繁 502 / 429 | 该端点的 `concurrency` 调小，必要时配 `rpm` |
| 同时跑多个模型 | 填好各端点 key，`api.ask/solve/judge` 各补一条 `model_ref` |
| 临时限制并发 | 命令行加 `--slots N`，或 `common.slots` |
| 只跑 chat、不要 agent | `main.py chat -n 30`，或 `mix.agent` 设 `0` |
| 每道题多采几条候选 | `--mode grpo`，配 `common.grpo_samples` |
| 提高通过门槛 | `common.min_score`，配 75 起试 |
| 前端题想关掉审美技能 | `common.answer_skill_path` 置空 |
| 只要 3D / 只要 H5 | 改 `chat.topic3.web`，只留对应主题并归一 |
| 让 agent 多做排错 | 调高 `agent.topic2.env_fix` / `env_check` |
| 扩充 toolcall 业务 | 往 `toolcall.business` 加一行 |
| 不改主配置做试验 | 复制一份配置，用 `--config` 指定 |

## 密钥

仓库里的 `config/config.json` 和所有文档都不含真密钥：mimo / deepseek / qwen 的 `api_key` 是 `YOUR_API_KEY_HERE`，本地模型 `local` 的 `api_key` 按占位写成 `xxxxxxxx`。自己跑时只填要用的那几个，别把真密钥提交进 git；如果曾经误提交过，得先去供应商那里吊销重签，光删 commit 没用。
