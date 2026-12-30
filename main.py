"""Run the pipeline selected by config/config.json with python main.py."""

from __future__ import annotations

import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from datapipe.core.settings import LINES, load_config  # noqa: E402
from datapipe.pipeline.base import RunContext  # noqa: E402


def _add_run_args(p: argparse.ArgumentParser):
    p.add_argument("-n", type=int, default=None, help="题目数量")
    p.add_argument("--mode", choices=["sft", "grpo"], default=None, help="采样模式")
    p.add_argument("--slots", type=int, default=None,
                   help="终端数（默认=出题模型条数；临时调试可覆盖）")
    p.add_argument("--config", default=None, help="配置文件路径")
    p.add_argument("--output", default=None, help="输出根目录")
    p.add_argument("--no-open", action="store_true", help="不自动打开浏览器（看板仍会启动）")
    p.add_argument("--port", type=int, default=0, help="看板端口，0=随机（WSL 远程访问时建议固定）")
    p.add_argument("--ratio", default=None,
                   help="mix 专用：三管线比重 chat:toolcall:agent，如 6:1:3（默认取 config.mix_ratio）")


def _run(line: str, args, cfg: dict) -> int:
    # 平台环境在启动时一次定死：Windows → Git Bash / cmd，Linux → /bin/bash。
    # 只做路径判断、不执行命令，运行期不再探测，也就不会把探测混进 agent 轨迹。
    from datapipe.core import shellenv
    env = shellenv.resolve()
    print(f"[env] {env['platform']} · shell={env['kind']} ({env['path']})", flush=True)
    print(f"[env] python={env['python']}", flush=True)
    if not env.get("posix"):
        print("[env] 注意：未找到 Git Bash，shell 走 cmd，&& / | / $VAR 不可用", flush=True)

    ctx = RunContext(line, cfg, mode=args.mode, n=args.n,
                     slots=args.slots, output=args.output)
    print(f"[run] {ctx.run_id}  ->  {ctx.run_dir}", flush=True)
    cap = ctx.pool.snapshot().get("capacity") or {}
    cap_txt = " + ".join(f"{k.split('|')[-1]} {v}" for k, v in cap.items())
    print(f"[run] 调度 {ctx.schedule} · 任务槽 {ctx.slots}"
          + (f"（{cap_txt}）" if cap_txt else ""), flush=True)

    # 看板和 CLI 日志同时存在：浏览器看实时面板，终端看逐条流程
    from datapipe.server.app import serve
    url, _ = serve(run_id=ctx.run_id, open_browser=not args.no_open, port=args.port,
                   output=os.path.dirname(ctx.run_dir))
    print(f"[ui ] {url}", flush=True)

    from datapipe.pipeline import agent as agent_line
    from datapipe.pipeline import chat as chat_line
    from datapipe.pipeline import toolcall as toolcall_line

    module = {"chat": chat_line, "chatcode": chat_line,
              "toolcall": toolcall_line, "agent": agent_line}[line]
    try:
        stats = module.run(ctx)
    except KeyboardInterrupt:
        print("\n[run] 中断", flush=True)
        return 130

    print(f"[done] {stats}", flush=True)
    print(f"[out ] 通过  {ctx.accepted_path}", flush=True)
    print(f"[out ] 驳回  {ctx.rejected_path}", flush=True)
    print(f"[out ] 报告  {ctx.report_path}", flush=True)
    print("[ui ] 看板继续运行，Ctrl+C 退出", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[ui ] bye", flush=True)
    return 0


def _serve(args) -> int:
    from datapipe.server.app import serve
    url, _ = serve(host=args.host, port=args.port, open_browser=not args.no_open)
    print(f"[ui ] {url}", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[ui ] bye", flush=True)
    return 0


def _list(_args) -> int:
    from datapipe.server.runs import counts, list_runs, status_of
    items = list_runs()
    if not items:
        print("(没有运行记录)")
        return 0
    print(f"{'run':32s} {'line':9s} {'mode':5s} {'状态':6s} {'通过':>5s} {'驳回':>5s} {'均分':>6s}")
    for m in items:
        st = m.get("stats") or {}
        c = counts(m.get("dir") or "")
        status = {"running": "运行中", "finished": "已结束", "stale": "无响应"}.get(status_of(m), "?")
        print(f"{m.get('run'):32s} {str(m.get('line')):9s} {str(m.get('mode')):5s} {status:6s} "
              f"{st.get('accepted', c['accepted']):>5} {st.get('rejected', c['rejected']):>5} "
              f"{st.get('avg_score', 0):>6}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="main.py", description="VR 数据合成管线")
    sub = ap.add_subparsers(dest="cmd")
    _add_run_args(ap)

    for line in (*LINES, "mix"):
        p = sub.add_parser(line, help=f"{line} 管线")
        _add_run_args(p)

    ps = sub.add_parser("serve", help="只启看板")
    ps.add_argument("--host", default="127.0.0.1")
    ps.add_argument("--port", type=int, default=0)
    ps.add_argument("--no-open", action="store_true")

    sub.add_parser("list", help="列出运行记录")
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "serve":
        return _serve(args)
    if args.cmd == "list":
        return _list(args)
    cfg = load_config(args.config)
    options = cfg.get("run") or {}
    line = args.cmd or options.get("pipeline", "chat")
    args.mode = args.mode or options.get("mode")
    if line == "mix":
        from datapipe.pipeline.mix import run
        return run(cfg, args)
    if line in LINES:
        return _run(line, args, cfg)
    raise SystemExit(f"Invalid run.pipeline: {line}")


if __name__ == "__main__":
    sys.exit(main())
