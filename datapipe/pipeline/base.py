"""管线基座：run 目录、任务规格、并发调度、落盘、模式（sft / grpo）。

目录约定
output/<run_id>/
    meta.json            运行元信息
    events.jsonl         全部事件（SSE 回放源）
    accepted.jsonl       机器判过
    rejected.jsonl       机器判不过
    review.jsonl         人工改判（叠加，不动机器产物）
    samples/<id>.json    单样本完整记录（含 trace）
    temp/                临时工作区（judge 环境等）
    environment/         agent / toolcall 的题目环境
    report.html          结束后生成的自包含报告
"""

from __future__ import annotations

import json
import os
from collections import Counter, deque
import random
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed

from ..core.events import EventBus
from ..core.llm import LLM
from ..core.novelty import NoveltyBuffer
from ..core.pool import ModelPool

# agent 线 done 硬门槛开关：12-03 用户要求暂时关闭，让模型自己跑；
# judge 按交付物质量裁决。要收紧改回 True。
REQUIRE_DONE_AGENT = False
from ..core import shellenv
from ..core.settings import (ROOT, describe_spec, load_config, output_root,
                             sample_spec, section)
from ..core.utils import append_jsonl, ensure_dir, log, rand_name, run_id, write_json


def _load_skill(path: str | None) -> str:
    """读答题技能：单个 .md/.txt，或目录下所有 .md/.txt，拼成一段。"""
    if not path:
        return ""
    p = str(path) if os.path.isabs(str(path)) else os.path.join(ROOT, str(path))
    parts: list[str] = []
    try:
        if os.path.isfile(p):
            with open(p, encoding="utf-8", errors="replace") as f:
                parts.append(f.read())
        elif os.path.isdir(p):
            for name in sorted(os.listdir(p)):
                if not name.lower().endswith((".md", ".txt")):
                    continue
                fp = os.path.join(p, name)
                with open(fp, encoding="utf-8", errors="replace") as f:
                    parts.append(f"## {name}\n" + f.read())
    except Exception as exc:  # noqa: BLE001
        log(f"读取答题技能失败：{exc}", "skill")
        return ""
    text = "\n\n".join(x.strip() for x in parts if x.strip())
    return text[:24000]


class RunContext:
    def __init__(self, line: str, cfg: dict | None = None, *, mode: str | None = None,
                 n: int | None = None, slots: int | None = None,
                 output: str | None = None, run_id_override: str | None = None,
                 auto_report: bool = True, stop_flag: str | None = None):
        self.cfg = cfg or load_config()
        self.line = line
        # mix 面板的「退出」按钮写一个标记文件；执行循环每完成一题就检查，
        # 命中就不再提交新任务，让当前管线尽快收尾回到调度。
        self.stop_flag = stop_flag
        self.sec = section(self.cfg, line)
        self.common = self.sec.get("common") or {}
        self.mode = (mode or self.common.get("mode") or "sft").lower()
        if self.mode not in ("sft", "grpo"):
            raise ValueError(f"mode 只能是 sft / grpo：{self.mode}")
        self.n = int(n if n is not None else (self.common.get("n") or 5))
        self.grpo_samples = max(1, int(self.common.get("grpo_samples") or 3))
        self.min_score = float(self.common.get("min_score") or 60)
        self.auto_report = auto_report

        self.run_id = run_id_override or run_id()
        base_out = output or output_root(self.cfg, self.sec)
        self.run_dir = os.path.join(base_out, self.run_id)
        self.temp_dir = ensure_dir(os.path.join(self.run_dir, "temp"))
        # 工作区全部落在 temp 下：environment 是临时产物，不该和最终数据混在 run 根目录
        self.env_root = ensure_dir(os.path.join(self.temp_dir, "env"))
        self._env_dirs: dict[str, str] = {}
        self._env_lock = threading.Lock()
        # 最近出过的题目：出题时回灌给模型，避免整批都在重复同一批场景
        self.recent_titles: deque[str] = deque(maxlen=40)
        self.topic_counts: Counter = Counter()
        self.topic_log: deque[dict] = deque(maxlen=200)
        self._title_lock = threading.Lock()
        self.samples_dir = ensure_dir(os.path.join(self.run_dir, "samples"))
        self.accepted_path = os.path.join(self.run_dir, "accepted.jsonl")
        self.rejected_path = os.path.join(self.run_dir, "rejected.jsonl")
        self.ask_failed_path = os.path.join(self.run_dir, "ask_failed.jsonl")
        self.review_path = os.path.join(self.run_dir, "review.jsonl")
        self.meta_path = os.path.join(self.run_dir, "meta.json")
        self.report_path = os.path.join(self.run_dir, "report.html")

        self.bus = EventBus(self.run_id, self.run_dir)

        # 模型池：请求按 ask > solve > judge 排队。
        # schedule=pool 时同一上游端点的额度跨角色共享，任务槽 = 额度之和。
        self.schedule = str(self.sec.get("schedule") or "role").lower()
        self.pool = ModelPool(self.sec.get("api") or {}, schedule=self.schedule)
        self.ask_llm = self.pool.role("ask")
        self.solve_llm = self.pool.role("solve")
        self.judge_llm = self.pool.role("judge")
        # 终端总数 = 出题模型条数（可用 slots 显式覆盖）
        self.slots = max(1, int(slots or self.common.get("slots") or self.pool.slots))

        first_ask = (self.sec.get("api", {}).get("ask") or [{}])[0]
        self.model_name = first_ask.get("model") or ""
        self.t_ask = float(first_ask.get("temperature") or 0.9)
        self.t_solve = float((self.sec.get("api", {}).get("solve") or [{}])[0].get("temperature") or 0.7)
        self.t_judge = float((self.sec.get("api", {}).get("judge") or [{}])[0].get("temperature") or 0.2)

        self.max_steps = int(self.sec.get("max_steps") or 40)
        self.judge_max_steps = int(self.sec.get("judge_max_steps") or 5)
        # internal_sampling=True：采样在管线内部展开（例如 toolcall 一环境多题），
        # base 只按 task 跑一次，不再按 grpo_samples 展开。
        self.internal_sampling = bool(self.sec.get("internal_sampling") or line == "toolcall")
        self.reward_cfg = self.sec.get("reward") or {}
        self.meta = self.sec.get("meta") or {}
        self.solve_max_steps = int(self.sec.get("solve_max_steps") or 20)
        self.questions_per_env = int(self.sec.get("questions_per_env") or 3)
        # 答题技能：可选，拼到解题 system prompt 末尾
        self.answer_skill = _load_skill(
            self.sec.get("answer_skill_path")
            or (self.common.get("answer_skill_path"))
        )
        nov = self.sec.get("novelty") or {}
        self.novelty = NoveltyBuffer(
            threshold=float(nov.get("threshold") or 0.62),
            n=int(nov.get("ngram") or 3),
        )
        self.extra = dict(self.sec.get("extra") or {})

        self._lock = threading.Lock()
        self.stats = {"total": 0, "accepted": 0, "rejected": 0, "ask_failed": 0, "error": 0,
                      "jobs_done": 0, "score_sum": 0.0, "scores": []}
        self.started = time.time()
        self._write_meta("running")

    # ------------------------------------------------------------ meta
    def _api_brief(self) -> dict:
        api = self.sec.get("api") or {}
        out = {}
        for role, items in api.items():
            out[role] = [
                {k: ("***" if k == "api_key" else v) for k, v in item.items()}
                for item in (items or [])
            ]
        return out

    def _write_meta(self, status: str):
        payload = {
            "run": self.run_id,
            "line": self.line,
            "schema_version": 2,
            "mode": self.mode,
            "n": self.n,
            "slots": self.slots,
            "schedule": self.schedule,
            "capacity": self.pool.snapshot().get("capacity") or {},
            "grpo_samples": self.grpo_samples,
            "questions_per_env": self.questions_per_env if self.line == "toolcall" else 1,
            "min_score": self.min_score,
            "model": self.model_name,
            "status": status,
            "started": self.started,
            "updated": time.time(),
            "finished": time.time() if status != "running" else None,
            "stats": self.snapshot_stats(),
            "api": self._api_brief(),
            "shell": shellenv.get(),
            "dir": self.run_dir,
        }
        try:
            write_json(self.meta_path, payload)
        except Exception:
            pass

    def snapshot_stats(self) -> dict:
        with self._lock:
            scores = list(self.stats["scores"])
            total = self.stats["total"]
            return {
                "total": total,
                "accepted": self.stats["accepted"],
                "rejected": self.stats["rejected"],
                "error": self.stats["error"] + self.stats["ask_failed"],
                "jobs_done": self.stats["jobs_done"],
                "avg_score": round(sum(scores) / len(scores), 2) if scores else 0.0,
                "max_score": round(max(scores), 2) if scores else 0.0,
                "min_score": round(min(scores), 2) if scores else 0.0,
                "accepted_rate": round(self.stats["accepted"] / total, 3) if total else 0.0,
                "pool": self.pool.snapshot(),
            }

    # ------------------------------------------------------------ 任务
    def prepare_tasks(self) -> list[dict]:
        seed = self.common.get("seed")
        rng = random.Random(seed if seed is not None else None)
        tasks = []
        seen_specs: set[str] = set()
        for i in range(self.n):
            # 环境/规格重复时直接重抽，避免同一批产出雷同任务。
            for _ in range(8):
                spec = sample_spec(self.line, self.sec, rng)
                key = json.dumps(spec, sort_keys=True, ensure_ascii=False, default=str)
                if key not in seen_specs:
                    break
            seen_specs.add(key)
            # 只记录类别与数量，给提示词看，不参与抽样/拒绝。
            cat = str(spec.get("point") or spec.get("domain") or "other")
            with self._title_lock:
                self.topic_counts[cat] += 1
                self.topic_log.append({"index": i, "category": cat})
            tasks.append({
                "id": f"{self.line}-{i:04d}",
                "prepare_lock": threading.Lock(),
                "index": i,
                "line": self.line,
                "spec": spec,
                "desc": describe_spec(spec),
            })
        return tasks

    def task_workdir(self, task_id: str) -> str:
        return ensure_dir(os.path.join(self.temp_dir, task_id))

    def task_envdir(self, task_id: str) -> str:
        """每题一个独立目录，目录名纯随机，靠 _index.json 找回。

        名字里不带任务编号：`agent-0000` 这种一看就知道自己是第几题、
        同级还有多少题，模型容易顺着编号去猜别的任务的路径。
        随机名 + 索引，既保住独立目录，也不泄露结构。
        """
        with self._env_lock:
            cached = self._env_dirs.get(task_id)
            if cached and os.path.isdir(cached):
                return cached

            index = self._load_env_index()
            name = index.get(task_id)
            if name:
                path = os.path.join(self.env_root, name)
                if os.path.isdir(path):
                    self._env_dirs[task_id] = path
                    return path

            while True:
                name = rand_name(12)
                if not os.path.exists(os.path.join(self.env_root, name)):
                    break
            path = ensure_dir(os.path.join(self.env_root, name))
            index[task_id] = name
            self._save_env_index(index)
            self._env_dirs[task_id] = path
            return path

    def add_title(self, text: str) -> None:
        title = (text or "").strip().splitlines()[0][:120] if (text or "").strip() else ""
        if not title:
            return
        with self._title_lock:
            self.recent_titles.append(title)

    def recent_title_list(self) -> list[str]:
        with self._title_lock:
            return list(self.recent_titles)

    def topic_snapshot(self) -> dict:
        """当前各类别已出数量；只用于提示模型换花样，不过滤/不阻断。"""
        with self._title_lock:
            return dict(self.topic_counts)

    def _env_index_path(self) -> str:
        return os.path.join(self.env_root, "_index.json")

    def _load_env_index(self) -> dict:
        try:
            with open(self._env_index_path(), encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_env_index(self, index: dict) -> None:
        try:
            write_json(self._env_index_path(), index)
        except Exception:
            pass

    # ------------------------------------------------------------ 执行
    def execute(self, work_fn) -> dict:
        tasks = self.prepare_tasks()
        per_task = 1 if (self.mode == "sft" or self.internal_sampling) else self.grpo_samples
        jobs = [(t, k) for t in tasks for k in range(per_task)]
        self.bus.publish("run", f"开始执行：{self.line} / {self.mode} / {len(tasks)} 题 × {per_task} 次采样",
                         line=self.line,
                         data={"total": len(jobs), "mode": self.mode, "n": len(tasks),
                               "samples": per_task, "slots": self.slots,
                               "model": self.model_name,
                               "endpoints": {r: len(v) for r, v in (self.sec.get("api") or {}).items()}})
        log(f"{self.line} 启动：{len(tasks)} 题 × {per_task} 采样，终端 {self.slots}，输出 {self.run_dir}", "run")

        with ThreadPoolExecutor(max_workers=self.slots) as pool:
            futures = [pool.submit(self._wrapped, work_fn, t, k) for t, k in jobs]
            for fu in as_completed(futures):
                try:
                    fu.result()
                except Exception:
                    pass
                with self._lock:
                    self.stats["jobs_done"] += 1
                self._write_meta("running")
                # 面板退出：停止提交后续任务；已在跑的这批复试完就收尾
                if self.stop_flag and os.path.isfile(self.stop_flag):
                    for other in futures:
                        other.cancel()
                    log(f"{self.line} 收到退出标记，停止后续任务", "run")
                    break

        self.finish()
        return self.snapshot_stats()

    def _wrapped(self, work_fn, task: dict, sample_idx: int):
        tid = task["id"] if sample_idx == 0 else f"{task['id']}#{sample_idx}"
        self.bus.publish("progress", f"开始 {tid}", task=tid, line=self.line,
                         data={"spec": task["spec"], "sample": sample_idx,
                               "slot": (int(task.get("index") or 0) % max(1, self.slots)) + 1})
        try:
            result = work_fn(self, task, sample_idx)
            samples = result if isinstance(result, list) else [result]
            for sample in samples:
                if sample:
                    self.save(sample, task, sample_idx)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self.stats["total"] += 1
                if getattr(exc, "ask_failed", False):
                    self.stats["ask_failed"] += 1
                    append_jsonl(self.ask_failed_path, {
                        "id": tid, "error": str(exc)[:500], "ts": time.time(),
                    })
                    self.bus.publish("sample", f"出题失败 · {tid}", task=tid, line=self.line,
                                     data={"error": str(exc)[:300]})
                    return
                self.stats["error"] += 1
            detail = traceback.format_exc()[-2500:]
            log(f"{tid} 失败：{exc}", "error")
            self.bus.publish("error", f"{tid} 失败：{exc}", task=tid, line=self.line,
                             data={"traceback": detail})

    # ------------------------------------------------------------ 落盘
    def save(self, sample: dict, task: dict, sample_idx: int) -> None:
        reward = sample.get("reward") or {}
        score = float(reward.get("reward") or 0)
        passed = bool(reward.get("passed")) and score >= self.min_score
        # agent 线 done 硬门槛（可关）：12-03 用户要求暂时去掉，让模型自己跑，
        # 交不交 done 由 judge 按交付物质量裁决。要收紧时把 REQUIRE_DONE_AGENT 改回 True。
        if REQUIRE_DONE_AGENT and self.line == "agent" and sample.get("stop_reason") != "done":
            passed = False
        sample["accepted"] = passed

        if self.mode == "grpo":
            meta = sample.setdefault("meta", {})
            meta.setdefault("group_id", task["id"])
            meta.setdefault("candidate_index", sample_idx)
        sample["schema_version"] = 2
        row = self.export_row(sample)
        path = self.accepted_path if passed else self.rejected_path
        append_jsonl(path, row)
        try:
            write_json(os.path.join(self.samples_dir, f"{sample['id']}.json"), sample)
        except Exception:
            pass

        with self._lock:
            self.stats["total"] += 1
            if passed:
                self.stats["accepted"] += 1
            else:
                self.stats["rejected"] += 1
            self.stats["score_sum"] += score
            self.stats["scores"].append(score)

        self.bus.publish(
            "sample",
            f"{'通过' if passed else '驳回'} · {score:.1f} 分 · {task['id']}",
            task=sample["id"], line=self.line,
            data={
                "score": score,
                "accepted": passed,
                "spec": task.get("spec"),
                "title": (sample.get("question") or "").strip().split("\n")[0][:120],
                "judge_mode": (sample.get("judge") or {}).get("mode"),
                "gate": reward.get("gate"),
            },
        )
        # CLI 摘要：一行一条，不跟看板抢注意力
        mode = (sample.get("judge") or {}).get("mode") or "-"
        log(f"{'✓' if passed else '✗'} {sample['id']}  {score:5.1f}  {mode}", "sample")

    def export_row(self, sample: dict) -> dict:
        """jsonl 里存的行：训练需要的字段都在，去掉调试性大字段。"""
        return {
            "id": sample.get("id"),
            "line": sample.get("line"),
            "schema_version": 2,
            "mode": sample.get("mode"),
            "model": sample.get("model"),
            "meta": sample.get("meta"),
            "question": sample.get("question"),
            "reference": sample.get("reference"),
            "messages": sample.get("messages"),
            "trace": sample.get("trace"),
            "objective": (sample.get("reward") or {}).get("detail", {}).get("objective"),
            "reward": sample.get("reward"),
            "judge": sample.get("judge"),
            "stop_reason": sample.get("stop_reason"),
            "accepted": sample.get("accepted"),
            "ts": sample.get("ts"),
        }

    # ------------------------------------------------------------ 收尾
    def finish(self) -> None:
        stats = self.snapshot_stats()
        self._write_meta("finished")
        self.bus.publish("done", f"运行结束：通过 {stats['accepted']} / 总数 {stats['total']}，均分 {stats['avg_score']}",
                         line=self.line, data=stats)
        if self.auto_report:
            try:
                from ..server.report import build_report
                build_report(self.run_dir)
            except Exception as exc:  # noqa: BLE001
                log(f"报告生成失败：{exc}", "report")
        log(f"完成：{stats}", "run")
        try:
            self.pool.close()
        except Exception:
            pass


def sample_row_brief(row: dict) -> dict:
    """给 UI 列表用的精简行。"""
    reward = row.get("reward") or {}
    return {
        "id": row.get("id"),
        "title": (row.get("question") or "").strip().split("\n")[0][:100],
        "score": reward.get("reward"),
        "accepted": row.get("accepted"),
        "meta": row.get("meta"),
        "judge_mode": (row.get("judge") or {}).get("mode"),
    }


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)
