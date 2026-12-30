"""事件总线：写 events.jsonl + 推给 SSE 订阅者。

事件结构（前端只依赖这几个字段）：
  seq       自增序号
  ts        时间戳
  run       run id
  kind      run | stage | log | sample | progress | done | error
  task      任务 id（可空）
  line      chat / chatcode / toolcall / agent
  stage     ask / solve / judge / save
  msg       给人看的一行
  data      结构化附加（样本摘要、分数等）
"""

from __future__ import annotations

import os
import queue
import threading
import time

from .utils import append_jsonl, read_jsonl


class EventBus:
    def __init__(self, run_id: str, run_dir: str | None = None):
        self.run_id = run_id
        self.run_dir = run_dir
        self.path = os.path.join(run_dir, "events.jsonl") if run_dir else None
        self._subs: list[queue.Queue] = []
        self._lock = threading.Lock()
        self._seq = 0
        if self.path and os.path.isfile(self.path):
            rows = read_jsonl(self.path)
            if rows:
                self._seq = int(rows[-1].get("seq") or len(rows))

    def publish(self, kind: str, msg: str = "", *, task: str = "", line: str = "",
                stage: str = "", data=None) -> dict:
        with self._lock:
            self._seq += 1
            seq = self._seq
            subs = list(self._subs)
        event = {
            "seq": seq,
            "ts": round(time.time(), 3),
            "run": self.run_id,
            "kind": kind,
            "task": task,
            "line": line,
            "stage": stage,
            "msg": msg,
            "data": data or {},
        }
        if self.path:
            try:
                append_jsonl(self.path, event)
            except Exception:
                pass
        for q in subs:
            try:
                q.put_nowait(event)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(event)
                except Exception:
                    pass
        return event

    # 便捷
    def log(self, msg: str, *, task: str = "", line: str = "", stage: str = "", data=None):
        return self.publish("log", msg, task=task, line=line, stage=stage, data=data)

    def stage(self, stage: str, msg: str, *, task: str = "", line: str = "", data=None):
        return self.publish("stage", msg, task=task, line=line, stage=stage, data=data)

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=4000)
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def history(self, after_seq: int = 0, limit: int = 2000) -> list[dict]:
        if not self.path:
            return []
        rows = [r for r in read_jsonl(self.path) if int(r.get("seq") or 0) > after_seq]
        return rows[-limit:]


class NullBus(EventBus):
    """不落盘、不推送，用于单测与干跑。"""

    def __init__(self):
        super().__init__("null", None)


class DeltaPump:
    """把 token 流按时间/长度节流成事件。

    逐字写 events.jsonl 会把文件撑爆（一次 5k 字的答案 = 5k 条事件），
    这里按 150ms 或 180 字符批量发，前端仍然是逐段流入的效果。
    """

    def __init__(self, bus: EventBus, task: str, phase: str = "solve",
                 min_interval: float = 0.15, min_chars: int = 180):
        self.bus = bus
        self.task = task
        self.phase = phase
        self.min_interval = float(min_interval)
        self.min_chars = int(min_chars)
        self._buf: dict[tuple, dict] = {}
        self._count = 0

    def push(self, channel: str, text: str, name: str | None = None) -> None:
        if not text:
            return
        key = (channel or "say", name or "")
        st = self._buf.setdefault(key, {"text": "", "ts": time.time()})
        st["text"] += text
        now = time.time()
        if len(st["text"]) >= self.min_chars or (now - st["ts"]) >= self.min_interval:
            self._emit(key, st["text"])
            st["text"] = ""
            st["ts"] = now

    def _emit(self, key: tuple, text: str) -> None:
        channel, name = key
        self._count += 1
        self.bus.publish("delta", "", task=self.task, line="", stage=self.phase,
                         data={"channel": channel, "text": text, "name": name})

    def flush(self) -> None:
        for key, st in list(self._buf.items()):
            if st["text"]:
                self._emit(key, st["text"])
                st["text"] = ""
        self._buf = {}
