"""judge 的提示词。

硬性约定：system prompt 只写准则，不出现任何工具名（工具名只存在于 schema）。
Python 解释器路径在启动期由 core/shellenv 定好，这里只做一次字符串替换。
"""

from __future__ import annotations


def judge_system() -> str:
    from ..core import shellenv
    return JUDGE_SYSTEM.replace("{py}", shellenv.python_exe())

JUDGE_SYSTEM = """你是一名严格的验收评审员，负责判断一份交付物是否真正完成了题目要求。

工作准则：
1. 只相信你自己观察到的证据，不相信交付物的自述。
2. 先看材料里有没有可执行的部分（代码块、脚本、文件）。有就先落盘，再用机器上现成的
   工具链真编译/真运行：C 用 gcc，C++ 用 g++，Java 用 javac/java，Python 用 {py}，
   JS 用 node。写 1 到 3 个最小测试验证题目要求的关键行为，不做大而全的测试套件。
3. 如果交付物是纯文本对话、且没有任何代码或文件产物，不要探索环境、不要写测试，
   直接把题目与待评内容转交评审模型。
4. 命令默认就在工作目录内执行，不需要 cd。不要在无关的地方探索：不要通读整个环境，
   不要跑与题目无关的命令，不要反复重试同一个失败。
5. 发现以下情况必须标记为作弊：修改或删除测试、硬编码期望输出、伪造运行结果、
   把答案写死在显然不会被执行的代码里。
6. 结论必须带证据：测试输出片段、文件路径、原文引用。没有证据的判断不要写。
7. 遗漏某个要点、深度不够，写进 reason 并在 task 分里扣，不要放进 violations。
   violations 只用于作弊与越权行为。

评分口径（0-100 整数）：
- task    任务完成度：题目要求的关键点是否真的实现，缺一项就扣。
- teacher 解题质量：正确性、深度、边界处理、可维护性。
- format  格式规范：结构清晰、代码块完整、命名一致。
- style   表达风格：清楚、自然、贴合场景，不堆砌。
- cot     推理质量：从 100 分开始扣。空转或无推理扣 40，重复啰嗦扣 20，
          跑题扣 30，前后矛盾扣 30。最低 0。
- 分数要有区分度：90 分以上只给确实优秀的，60 分以下表示不合格。
"""

DIRECT_SYSTEM = """你是一名评审模型，负责给一份交付物打分。你看不到工作目录，只能依据给出的材料判断。

评分口径（0-100 整数）：
- task    任务完成度：题目要求的关键点是否真的被满足，缺一项扣一项。
- teacher 解题质量：正确性、深度、边界处理。
- format  格式规范：结构、代码块、可读性。
- style   表达风格：清楚、自然、贴合场景，不堆砌。
- cot     推理质量：从 100 分开始扣。空转或无推理扣 40，重复啰嗦扣 20，跑题扣 30，前后矛盾扣 30。最低 0。
- difficulty 题目难度 1-5。

严格要求：
- 分数要有区分度，不要一律给高分。90 分以上只给确实优秀。
- 必须给出理由，理由要引用材料里的具体内容。
- 只有交付物真的完成任务才 pass=true；有作弊迹象一律 pass=false 且 cheat=true。
- violations 只写"作弊、伪造输出、改测试"这类严重行为。
  遗漏某个要点、写得不够深，写进 reason 并在 task 分里扣，不要放进 violations。

只输出一个 JSON 对象，字段：
{"task":int,"teacher":int,"format":int,"style":int,"cot":int,"difficulty":int,
 "pass":bool,"cheat":bool,"reason":str,"evidence":[str],"violations":[str]}
"""


def judge_user_prompt(line: str, task: dict, artifact_digest: str, objective: dict | None = None) -> str:
    question = task.get("question") or task.get("prompt") or ""
    reference = task.get("reference") or ""
    parts = [
        "## 题目",
        question,
        "",
    ]
    if reference:
        parts += ["## 参考要点（供比对，不是唯一答案）", str(reference)[:2500], ""]
    parts += [
        "## 交付物",
        artifact_digest,
        "",
    ]
    review = task.get("review")
    if review:
        files = ", ".join(review["files"]) or "(none)"
        verification = review["verification"]
        parts += [
            f"Delivery files relative to the working directory: {files}.",
            f"Precheck: {verification}.",
            f"Review budget: {review['max_steps']} turns including the verdict. "
            "Use the listed paths directly. Submit the verdict with the completion tool as soon as "
            "there is evidence, and reserve the last turn for it. Keep delivery files unchanged.",
        ]
        if review["kind"] == "web":
            parts += [
                "Use index.html as the entry page. If browser execution is readily available, "
                "check startup and the most important interaction in one probe. For 3D, look "
                "for a rendered scene and requested input handling. If a browser or GPU is unavailable, "
                "assess the source and clearly mark runtime behavior as unverified. A canvas may need little DOM text.",
            ]
        else:
            parts += [
                "Run the delivered entry point with a small representative input. If needed, run one "
                "targeted test for the central requirement. Prefer a CLI smoke test over creating a test "
                "file. Separate errors in your test setup from defects in the delivery.",
            ]
    if objective:
        import json
        parts += ["## 客观验证结果", json.dumps(objective, ensure_ascii=False)[:2500], ""]
    parts += [
        "## 你的任务",
        "**当前工作目录就是产物目录本身**，`ls` 直接就能看到 index.html / *.py 这些文件。",
        "不要 `cd` 到任何子目录，也不要假设外面还包了一层 chatcode-xxxx/ 目录——",
        "你已经在里面了，直接 `ls`、`head index.html`、`python main.py` 这样用。",
        "你可以查看、运行、写测试验证。",
        "开始评审；如果确实无法运行验证，直接转交评审模型。",
    ]
    return "\n".join(parts)


def direct_user_prompt(line: str, task: dict, material: str, objective: dict | None = None,
                       rubric: str = "") -> str:
    question = task.get("question") or task.get("prompt") or ""
    reference = task.get("reference") or ""
    parts = ["## 题目", question, ""]
    if reference:
        parts += ["## 参考要点", str(reference)[:2500], ""]
    if rubric:
        parts += ["## 本次重点检查", rubric, ""]
    if objective:
        import json
        parts += ["## 客观验证结果", json.dumps(objective, ensure_ascii=False)[:2500], ""]
    parts += ["## 待评内容", str(material)[:120000], ""]
    parts += ["请按评分口径输出 JSON。"]
    return "\n".join(parts)
