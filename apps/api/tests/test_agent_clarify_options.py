import pytest
from pydantic import ValidationError

from kongming.chat.agent_client import parse_agent_reply
from kongming.chat.schemas import ChatQueryOut


def test_parse_agent_reply_does_not_scan_past_raw_option_limit() -> None:
    raw_options = [""] * 16 + ["第一个有效选项", "第二个有效选项"]

    reply = parse_agent_reply(
        {
            "success": False,
            "verdict": "NO_DATA",
            "fallback_type": "CLARIFY",
            "clarify_options": raw_options,
        }
    )

    assert reply.clarify_options == []


def test_parse_agent_reply_normalizes_control_characters() -> None:
    reply = parse_agent_reply(
        {
            "success": False,
            "verdict": "NO_DATA",
            "fallback_type": "CLARIFY",
            "clarify_options": ["按月\n统计租赁数", "按年\x00统计租赁数"],
        }
    )

    assert reply.clarify_options == ["按月 统计租赁数", "按年 统计租赁数"]


@pytest.mark.parametrize("options", [["a"] * 5, ["a" * 241, "b"]])
def test_chat_query_out_rejects_oversized_clarify_options(options: list[str]) -> None:
    with pytest.raises(ValidationError):
        ChatQueryOut.model_validate(
            {
                "session_id": None,
                "success": False,
                "verdict": None,
                "summary": "",
                "insights": [],
                "stats": {},
                "columns": [],
                "rows": [],
                "sql": "",
                "chart": {"type": "bar"},
                "retry_count": 0,
                "error": None,
                "clarify_options": options,
            }
        )
