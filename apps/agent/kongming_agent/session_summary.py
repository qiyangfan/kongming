"""会话前情摘要生成提示与输出收口(内部回调 /internal/summarize-session)。

摘要只压缩已落库的问答要点,不执行工具、不推断数据;输出为纯文本正文,
由控制面按会话版本 CAS 落库。
"""

_MAX_INPUT_CHARS = 12_000  # 送模型的素材总长上限(按消息顺序保留)
_MAX_OUTPUT_CHARS = 2_000  # 摘要正文入库上限(与 api 侧同值)

SESSION_SUMMARY_SYSTEM = """你是「孔明」的会话前情摘要器。
把已有摘要与新增对话合并为一份更早轮次概要,供后续问答理解指代与约束。
要求:
- 保留用户给出的限定条件、统计口径、时间范围、数据结论与未完成事项;
- 不推断、不补造、不评价,不把未出现的数字写进摘要;
- 不输出表格、SQL、链接或 Markdown 标题,只输出简体中文摘要正文;
- 尽量简短,合并重复内容,总长不超过 2000 字。"""

SESSION_SUMMARY_USER_TEMPLATE = """已有摘要:
{previous}

新增对话:
{transcript}

请输出更新后的摘要正文:"""


def build_summary_prompt(previous_summary: str, messages: list[dict[str, str]]) -> tuple[str, str]:
    """摘要提示装配:已有摘要 + 新增对话(按时间顺序,超长截尾)。"""
    lines: list[str] = []
    used = 0
    for message in messages:
        role = "用户" if str(message.get("role") or "") == "USER" else "助手"
        text = str(message.get("text") or "").strip()
        if not text:
            continue
        line = f"{role}: {text}"
        remaining = _MAX_INPUT_CHARS - used
        if remaining <= 0:
            break
        lines.append(line[:remaining])
        used += len(lines[-1]) + 1
    previous = previous_summary.strip() or "(无)"
    return (
        SESSION_SUMMARY_SYSTEM,
        SESSION_SUMMARY_USER_TEMPLATE.format(
            previous=previous[:_MAX_INPUT_CHARS], transcript="\n".join(lines)
        ),
    )


def clean_summary(raw: str) -> str:
    """剥代码围栏/首尾空白并限长;空输出由调用方按未生成处理。"""
    text = raw.strip().strip("`").strip()
    if text.lower().startswith("text\n"):
        text = text[5:].strip()
    return text[:_MAX_OUTPUT_CHARS]
