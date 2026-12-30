"""chat 的 judge 入口（薄封装，实现共享在 datapipe.judge）。

两条路径：
- chat     纯文本，没有可执行产物 → 直接 LLM as judge（1 次调用，快）
- chatcode 有代码产物 → judge agent 写测试真跑，跑不了再 transfer
"""

from __future__ import annotations

from html.parser import HTMLParser

import io
import os
import re
import shutil
import subprocess
import sys
import tempfile

from ....judge.agent import judge_and_score, judge_direct
from ....judge.reward import compute_reward


class PageStructure(HTMLParser):
    def __init__(self):
        super().__init__()
        self.raw_elements = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.raw_elements.append(tag)

    def handle_endtag(self, tag):
        if self.raw_elements and tag == self.raw_elements[-1]:
            self.raw_elements.pop()


def page_source(submission: str) -> str:
    blocks = re.findall(r"```(?:html|htm)?[ \t]*\r?\n(.*?)```",
                        submission, flags=re.I | re.S)
    pages = [block for block in blocks if re.search(r"<(?:html\b|!doctype\s+html\b)", block, re.I)]
    if pages:
        return pages[-1]
    if not blocks and re.match(r"\s*<(?:html\b|!doctype\s+html\b)", submission, re.I):
        return submission
    return ""


def render_gate(source: str) -> tuple[bool, str]:
    """Check page structure and leave behavior and visuals to the reviewer."""
    if not source.strip():
        return False, "Empty HTML delivery"
    parser = PageStructure()
    parser.feed(source)
    parser.close()
    if parser.raw_elements:
        return False, f"Unclosed HTML element: {parser.raw_elements[-1]}"
    return True, "HTML structure checked"


_CODE_LANG = re.compile(r"```(py|python|java|go|golang|c|cpp|c\+\+|rust|sh|bash)[ \t]*\n(.*?)```", re.S)


def compile_gate(artifact_text: str) -> tuple[bool, str, bool]:
    """编译/语法闸门：返回 (ok, reason, skipped)。

    ok=True   编译通过 → 交给 LLM 细评
    ok=False  编译报错 → 直接不过，不再花 LLM 的钱
    skipped=True 没有代码块或本机没编译器 → 转 LLM judge
    """
    blocks = list(_CODE_LANG.finditer(artifact_text or ""))
    if not blocks:
        return False, "没有可执行代码块", True
    lang, code = blocks[-1].group(1).lower(), blocks[-1].group(2)
    if lang == "python":
        lang = "py"
    if lang in ("golang",):
        lang = "go"
    if lang in ("c++",):
        lang = "cpp"

    with tempfile.TemporaryDirectory() as td:
        if lang == "py":
            path = os.path.join(td, "a.py")
            io.open(path, "w", encoding="utf-8").write(code)
            cmd = [sys.executable, "-m", "py_compile", path]
        elif lang == "java":
            cls = re.search(r"(?:class|interface)\s+([A-Za-z_]\w*)", code)
            path = os.path.join(td, (cls.group(1) if cls else "Main") + ".java")
            io.open(path, "w", encoding="utf-8").write(code)
            cmd = ["javac", "-d", td, path]
        elif lang == "go":
            path = os.path.join(td, "main.go")
            io.open(path, "w", encoding="utf-8").write(code)
            cmd = ["go", "vet", path]
        elif lang in ("c", "cpp"):
            ext = ".c" if lang == "c" else ".cpp"
            path = os.path.join(td, "a" + ext)
            io.open(path, "w", encoding="utf-8").write(code)
            cc = "gcc" if lang == "c" else "g++"
            cmd = [cc, "-fsyntax-only", path]
        elif lang == "rust":
            path = os.path.join(td, "a.rs")
            io.open(path, "w", encoding="utf-8").write(code)
            cmd = ["rustc", "--emit=metadata", "-o", os.path.join(td, "a.rmeta"), path]
        elif lang == "bash":
            path = os.path.join(td, "a.sh")
            io.open(path, "w", encoding="utf-8").write(code)
            cmd = ["bash", "-n", path]
        else:
            return False, f"不支持的语言 {lang}", True

        if not shutil.which(cmd[0]):
            return False, f"本机没有 {cmd[0]}", True
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
        except Exception as exc:  # noqa: BLE001
            return False, f"编译超时/异常：{exc}", True
        if r.returncode == 0:
            return True, f"{lang} 编译通过", False
        err = (r.stderr or r.stdout or "").strip().splitlines()
        return False, f"{lang} 编译报错：{err[-1][:120] if err else '未知'}", False


def judge_sample(ctx, *, line: str, task: dict, artifact_text: str,
                 env_dir: str | None, task_id: str,
                 objective: dict | None = None, direct: bool | None = None,
                 submission: str | None = None, files: list[str] | None = None) -> dict:
    use_direct = (line == "chat") if direct is None else bool(direct)

    if use_direct:
        verdict = judge_direct(ctx.judge_llm, line, task, artifact_text,
                               objective=objective)
        verdict["steps"] = 0
        reward = compute_reward(
            line, verdict,
            objective=objective,
            steps=0,
            max_steps=ctx.judge_max_steps,
            weights=(ctx.reward_cfg or {}).get("weights"),
            penalty=(ctx.reward_cfg or {}).get("penalty"),
        )
        return {"judge": verdict, "reward": reward}

    work_dir = env_dir or ctx.task_workdir(task_id.replace("#", "-s"))

    # RGate 按产物类型分流：
    #   HTML → 结构检查（能不能打开）
    #   py/java/go/c/cpp/rust → 编译检查（能不能编过）
    #   编不过是真错，直接判失败；本机没编译器或没代码块才转 LLM
    verification = None
    if line == "chatcode":
        source = submission if submission is not None else artifact_text
        page = page_source(source)
        if page:
            ok, why = render_gate(page)
            verification = {"check": "html_structure", "status": "passed" if ok else "failed", "detail": why}
            ctx.bus.stage("judge", f"RGate · HTML · {why}", task=task_id, line=line,
                          data={"rgate": ok})
            if not ok:
                verdict = {"grade": "fail", "score": 0, "reason": why,
                           "mode": "render_gate_fail", "steps": 0, "verification": verification}
                reward = compute_reward(
                    line, verdict,
                    objective=objective, steps=0, max_steps=ctx.judge_max_steps,
                    weights=(ctx.reward_cfg or {}).get("weights"),
                    penalty=(ctx.reward_cfg or {}).get("penalty"),
                )
                return {"judge": verdict, "reward": reward}
        else:
            ok, why, skipped = compile_gate(source)
            verification = {"check": "compile", "status": "skipped" if skipped else ("passed" if ok else "failed"), "detail": why}
            if not skipped:
                ctx.bus.stage("judge", f"RGate · {why}", task=task_id, line=line,
                              data={"rgate": ok})
                if not ok:
                    verdict = {"grade": "fail", "score": 0, "reason": why,
                               "mode": "compile_gate_fail", "steps": 0, "verification": verification}
                    reward = compute_reward(
                        line, verdict,
                        objective=objective, steps=0, max_steps=ctx.judge_max_steps,
                        weights=(ctx.reward_cfg or {}).get("weights"),
                        penalty=(ctx.reward_cfg or {}).get("penalty"),
                    )
                    return {"judge": verdict, "reward": reward}
            else:
                ctx.bus.stage("judge", f"RGate 跳过 · {why}", task=task_id, line=line,
                              data={"rgate": None})

    max_steps = ctx.judge_max_steps
    if line == "chatcode":
        is_web = bool(page)
        key, default = ("web_judge_steps", 2) if is_web else ("code_judge_steps", 4)
        max_steps = min(max_steps, max(1, int(ctx.sec.get(key, default))))
        task = {**task, "review": {
            "kind": "web" if is_web else "code",
            "files": files or [],
            "verification": verification,
            "max_steps": max_steps,
        }}

    result = judge_and_score(
        ctx.judge_llm, line, task,
        artifact_text=artifact_text,
        objective=objective,
        env_dir=work_dir,
        work_dir=work_dir,
        max_steps=max_steps,
        solve_steps=0,
        bus=ctx.bus,
        task_id=task_id,
        reward_cfg=ctx.reward_cfg,
    )

    if verification is not None:
        result["judge"]["verification"] = verification
    return result


__all__ = ["judge_sample", "judge_and_score", "judge_direct", "compute_reward"]
