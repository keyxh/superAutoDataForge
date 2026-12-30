"""模型池 + 请求优先级调度。

机制（按用户要求）
- api 里每个角色（ask / solve / judge）可以配多条模型，条数决定该角色的并发终端数
- 「终端总数 = 出题模型（ask）的条数」：同时进行的任务数由 ask 条数决定
- 请求进全局闸门排队，优先级 ask > solve > judge；judge 有老化，避免被持续出题饿死
- 真正打在 API 上的并发限制由各自 LLM 实例的 thread / rpm 负责（HTTP 层排队）

为什么不用单一 ThreadPool 的 concurrency：
  那只是「同时跑几条任务」，管不到请求级别的优先级；这里把任务槽（slots）和
  请求闸门（Scheduler）分开，出题永远能插到答题/审题前面。
"""

from __future__ import annotations

import itertools
import threading
import time

from .llm import LLM
from .utils import clip, log

ROLES = ("ask", "solve", "judge")


class Scheduler:
    """全局请求闸门：按优先级放行。

    放行条件：
    1. 自己是该角色队列的队首
    2. 没有更高优先级的请求在等（或那些请求已老化）
    3. 自己已等待超过 aging 秒 → 强制放行（防饿死）

    注意：放行只是「允许发请求」，并发上限仍由 LLM 的 thread/rpm 控制。
    """

    def __init__(self, aging: float = 3.0):
        self._cv = threading.Condition()
        self._q: dict[str, list[dict]] = {r: [] for r in ROLES}
        self._seq = 0
        self.aging = float(aging)
        self.counters = {"granted": {r: 0 for r in ROLES},
                         "waited": {r: 0 for r in ROLES}}

    def run(self, role: str, fn):
        if role not in self._q:
            role = "solve"
        ticket = self._enqueue(role)
        try:
            return fn()
        finally:
            self._release()

    def _enqueue(self, role: str) -> dict:
        with self._cv:
            self._seq += 1
            ticket = {"seq": self._seq, "ts": time.time()}
            self._q[role].append(ticket)
            waited = False
            while not self._can_go(role, ticket):
                waited = True
                self.counters["waited"][role] += 1
                self._cv.wait(0.05)
            self._q[role].remove(ticket)
            self.counters["granted"][role] += 1
            if waited:
                log(f"请求排队后放行：{role}", "sched")
            return ticket

    def _can_go(self, role: str, ticket: dict) -> bool:
        q = self._q[role]
        if not q or q[0] is not ticket:
            return False
        if time.time() - ticket["ts"] >= self.aging:
            return True
        idx = ROLES.index(role)
        now = time.time()
        for higher in ROLES[:idx]:
            for t in self._q[higher]:
                if now - t["ts"] < self.aging:
                    return False
        return True

    def _release(self) -> None:
        with self._cv:
            self._cv.notify_all()

    def snapshot(self) -> dict:
        with self._cv:
            return {
                "waiting": {r: len(self._q[r]) for r in ROLES},
                **self.counters,
            }


class RoleClient:
    """绑定某个角色的客户端视图，接口与 LLM 一致，供 judge / pipeline 直接使用。"""

    def __init__(self, pool: "ModelPool", role: str):
        self._pool = pool
        self.role = role

    def chat(self, messages, **kw):
        return self._pool.chat(self.role, messages, **kw)

    def chat_stream(self, messages, **kw):
        return self._pool.chat_stream(self.role, messages, **kw)

    def ask(self, system, user, **kw):
        return self._pool.chat(
            self.role,
            [{"role": "system", "content": system}, {"role": "user", "content": user}], **kw
        )["content"]

    def ask_json(self, system, user, *, retries: int = 2, **kw):
        return self._pool.ask_json(self.role, system, user, retries=retries, **kw)

    @property
    def stats(self) -> dict:
        return self._pool.snapshot()["stats"]

    def close(self):
        self._pool.close()


class ModelPool:
    def __init__(self, api_cfg: dict, *, aging: float = 3.0, schedule: str = "role"):
        self.scheduler = Scheduler(aging=aging)
        self.schedule = (schedule or "role").lower()
        self._lock = threading.Lock()
        self._rr = {"all": itertools.count(), **{role: itertools.count() for role in ROLES}}
        self._capacity: dict[str, int] = {}
        self.clients: dict[str, list[LLM]] = {role: [] for role in ROLES}
        self.all_clients: list[LLM] = []

        if self.schedule == "pool":
            self._build_pool(api_cfg)
        else:
            # "role"（老）/ "agent"（按 agent 指定线程）都走角色模式
            self._build_roles(api_cfg)

        if not self.clients["ask"]:
            raise ValueError("api.ask 至少要配一条模型")
        for role in ROLES:
            if not self.clients[role]:
                log(f"api.{role} 未配置，复用 ask 模型", "pool")
                self.clients[role] = list(self.clients["ask"])

    # ------------------------------------------------------------ 构建
    def _build_roles(self, api_cfg: dict) -> None:
        """角色模式：每条配置一个独立实例，各自 thread 限流。"""
        for role in ROLES:
            items = api_cfg.get(role) or []
            self.clients[role] = [LLM(item, tag=role) for item in items]

    def _build_pool(self, api_cfg: dict) -> None:
        """轮转模式：每个上游端点只建一个实例，所有角色共用。

        同一个 model 被 ask / solve / judge 引用时不再各建一份信号量
        （那等于各自以为还有额度，合起来打穿上游），而是共用 concurrency。
        角色不再锁模型：请求按"当前最闲"分配到任意端点。
        """
        by_key: dict[str, LLM] = {}
        for role in ROLES:
            for item in api_cfg.get(role) or []:
                key = f"{item.get('base_url')}|{item.get('model')}"
                if key not in by_key:
                    conc = max(1, int(item.get("concurrency") or item.get("thread") or 1))
                    cfg = dict(item)
                    cfg["thread"] = conc
                    by_key[key] = LLM(cfg, tag=str(item.get("model") or key),
                                      sem=threading.BoundedSemaphore(conc))
                    self._capacity[key] = conc
                if by_key[key] not in self.clients[role]:
                    self.clients[role].append(by_key[key])
        self.all_clients = list(by_key.values())

    @property
    def slots(self) -> int:
        """任务槽数。

        pool：= 所有被 api 引用到的上游端点 concurrency 之和（例如 ds 8 + qwen 5 + inkling 1 = 14）。
              不另设终端数；api 里的 count / thread 在 pool 模式下不参与终端数计算。
        role：= 出题模型条数（老行为）。
        """
        if self.schedule == "pool":
            return max(1, sum(self._capacity.values()))
        return max(1, len(self.clients["ask"]))

    def role(self, role: str) -> RoleClient:
        return RoleClient(self, role)

    def _next(self, role: str) -> LLM:
        """挑当前最闲的端点（用户确认：谁空闲谁跑，不改成严格 round-robin）。

        pool 模式下不看角色：ask 也可能落到 deepseek，谁空谁跑。
        一个端点的 concurrency 是它在「出题 + 解题 + 评审」三个角色之间
        共享的并发上限（共用 semaphore，避免合起来打穿上游），
        不是"这个端点更优先"的意思。按 inflight / capacity 比选，而不是绝对数，
        否则 8 容量的端点跑 4 个（50%）会被判定成比 5 容量跑 3 个（60%）更忙。
        任务槽 = 各端点 capacity 之和（10+2+5+2=19），全开榨干，出题解题不停歇。
        """
        pool = self.all_clients if (self.schedule == "pool" and self.all_clients) else self.clients[role]
        if len(pool) == 1:
            return pool[0]
        with self._lock:
            start = next(self._rr["all" if self.schedule == "pool" else role])
        n = len(pool)
        order = [pool[(start + i) % n] for i in range(n)]
        # 同空闲比例时按轮转起点分散（start 每次 +1），保证四个端点都被启用，
        # 而不是永远把请求压给容量最大的 ds 导致 qwen/inkling 闲置。
        # 比例不同时仍然"谁空闲谁跑"（inflight/capacity 小的优先）。
        return min(order, key=lambda c: (c.inflight / max(1, c.capacity), order.index(c)))

    # ------------------------------------------------------------ 调用
    def chat(self, role: str, messages, **kw) -> dict:
        client = self._next(role)
        return self.scheduler.run(role, lambda: client.chat(messages, **kw))

    def chat_stream(self, role: str, messages, **kw) -> dict:
        client = self._next(role)
        return self.scheduler.run(role, lambda: client.chat_stream(messages, **kw))

    def ask_json(self, role: str, system: str, user: str, *, retries: int = 2, **kw) -> dict:
        from .utils import extract_json
        from .llm import LLMError

        msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        last = ""
        for _ in range(retries + 1):
            res = self.chat(role, msgs, **kw)
            last = res["content"]
            obj = extract_json(last)
            if isinstance(obj, dict):
                return obj
            msgs = msgs + [
                {"role": "assistant", "content": last or ""},
                {"role": "user", "content": "这不是合法 JSON。只输出一个 JSON 对象，不要解释，不要 markdown 代码块。"},
            ]
        raise LLMError(f"无法解析 JSON：{clip(last, 300)}")

    # ------------------------------------------------------------ 观测
    def snapshot(self) -> dict:
        stats = {"calls": 0, "errors": 0, "in_tokens": 0, "out_tokens": 0}
        detail = {}
        for role in ROLES:
            role_stats = {"calls": 0, "errors": 0}
            for c in self.clients[role]:
                for k in stats:
                    stats[k] += int(c.stats.get(k) or 0)
                role_stats["calls"] += int(c.stats.get("calls") or 0)
                role_stats["errors"] += int(c.stats.get("errors") or 0)
            detail[role] = role_stats
        endpoints = {}
        for c in self.all_clients or [x for role in ROLES for x in self.clients[role]]:
            key = getattr(c, "tag", "") or getattr(c, "base_url", "?")
            prev = endpoints.setdefault(key, {"calls": 0, "errors": 0, "in_tokens": 0, "out_tokens": 0})
            for k in prev:
                prev[k] += int((c.stats or {}).get(k) or 0)
        return {"stats": stats, "roles": detail, "slots": self.slots,
                "schedule": self.schedule,
                "capacity": dict(self._capacity),
                "endpoints": endpoints,
                "scheduler": self.scheduler.snapshot()}

    def close(self):
        for role in ROLES:
            for c in self.clients[role]:
                try:
                    c.close()
                except Exception:
                    pass
