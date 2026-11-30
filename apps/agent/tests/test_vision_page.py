"""单页视觉抽取:结构校验、页号/失败关闭、内部令牌与图片上限。"""

import base64
import json

import pytest
from fastapi.testclient import TestClient

from kongming_agent import deps
from kongming_agent.llm import LlmError
from kongming_agent.main import app
from kongming_agent.vision_page import (
    VisionPageError,
    build_vision_page_prompt,
    parse_vision_page,
)

TOKEN = {"X-Internal-Token": "test-internal-token"}
IMAGE = base64.b64encode(b"fake-image-bytes").decode()


class StubLlm:
    """脚本化 vision 客户端;记录 task/images,按需抛错。"""

    def __init__(
        self,
        reply: str = "",
        *,
        boom: bool = False,
        limit_mb: float = 10.0,
        route: bool = True,
    ) -> None:
        self.reply = reply
        self.boom = boom
        self.limit_mb = limit_mb
        self.route = route
        self.calls: list[dict[str, object]] = []

    async def chat_vision(self, system: str, user: str, **kwargs: object) -> str:
        self.calls.append({"system": system, "user": user, **kwargs})
        if self.boom:
            raise LlmError("vision down")
        return self.reply

    def image_limit_mb(self, task: str) -> float:
        return self.limit_mb

    def routed_model(self, task: str) -> str:
        return "qwen3.8-flash"

    def has_route(self, task: str) -> bool:
        return self.route


def _page(**overrides: object) -> str:
    data: dict[str, object] = {
        "page_no": 1,
        "blocks": [
            {"type": "title", "text": "标题"},
            {"type": "table", "rows": [["列1", "列2"]], "caption": "表一"},
        ],
        "confidence": 0.9,
    }
    data.update(overrides)
    return json.dumps(data, ensure_ascii=False)


def test_parse_page_ok() -> None:
    page = parse_vision_page(_page(), expected_page_no=1)
    assert page.page_no == 1
    assert page.blocks[1].type == "table"
    assert page.blocks[1].rows == [["列1", "列2"]]
    assert page.confidence == 0.9
    assert "page_no" in build_vision_page_prompt(1)[1]


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ("not json", "INVALID_JSON"),
        (
            json.dumps({"page_no": 2, "blocks": [{"type": "title", "text": "x"}]}),
            "PAGE_NO_MISMATCH",
        ),
        (json.dumps({"page_no": 1, "blocks": []}), "SCHEMA_INVALID"),
        (
            json.dumps({"page_no": 1, "blocks": [{"type": "paragraph", "text": ""}]}),
            "SCHEMA_INVALID",
        ),
        (json.dumps({"page_no": 1, "blocks": [{"type": "table", "rows": []}]}), "SCHEMA_INVALID"),
        (
            json.dumps(
                {"page_no": 1, "blocks": [{"type": "table", "text": "拍平", "rows": [["a"]]}]}
            ),
            "SCHEMA_INVALID",
        ),
        (
            json.dumps(
                {"page_no": 1, "blocks": [{"type": "figure", "text": "图片描述", "caption": "图1"}]}
            ),
            "SCHEMA_INVALID",
        ),
        (
            json.dumps(
                {"page_no": 1, "blocks": [{"type": "figure", "rows": [["x"]], "caption": "图1"}]}
            ),
            "SCHEMA_INVALID",
        ),
    ],
)
def test_parse_rejects_invalid_structures(raw: str, code: str) -> None:
    with pytest.raises(VisionPageError) as ei:
        parse_vision_page(raw, expected_page_no=1)
    assert ei.value.code == code


def test_endpoint_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    stub = StubLlm(_page())
    monkeypatch.setattr(deps, "get_llm", lambda: stub)
    r = TestClient(app).post(
        "/internal/document/vision-page",
        json={"page_no": 1, "mime": "image/png", "image_base64": IMAGE},
        headers=TOKEN,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["page_no"] == 1
    assert body["blocks"][0]["text"] == "标题"
    assert body["model"] == "qwen3.8-flash"
    assert stub.calls[0]["task"] == "vision"
    assert stub.calls[0]["images"] == [("image/png", IMAGE)]


def test_endpoint_requires_token() -> None:
    r = TestClient(app).post(
        "/internal/document/vision-page",
        json={"page_no": 1, "mime": "image/png", "image_base64": IMAGE},
    )
    assert r.status_code == 403


def test_endpoint_requires_configured_vision_route(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deps, "get_llm", lambda: StubLlm(_page(), route=False))
    r = TestClient(app).post(
        "/internal/document/vision-page",
        json={"page_no": 1, "mime": "image/png", "image_base64": IMAGE},
        headers=TOKEN,
    )
    assert r.status_code == 503
    assert r.json()["detail"] == "VISION_NOT_CONFIGURED"


def test_endpoint_llm_failure_is_502(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deps, "get_llm", lambda: StubLlm(boom=True))
    r = TestClient(app).post(
        "/internal/document/vision-page",
        json={"page_no": 1, "mime": "image/png", "image_base64": IMAGE},
        headers=TOKEN,
    )
    assert r.status_code == 502
    assert r.json()["detail"] == "VISION_UNAVAILABLE"


def test_endpoint_invalid_json_is_422(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deps, "get_llm", lambda: StubLlm("抱歉,无法识别"))
    r = TestClient(app).post(
        "/internal/document/vision-page",
        json={"page_no": 1, "mime": "image/png", "image_base64": IMAGE},
        headers=TOKEN,
    )
    assert r.status_code == 422
    assert r.json()["detail"] == "INVALID_JSON"


def test_endpoint_page_mismatch_is_422(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deps, "get_llm", lambda: StubLlm(_page(page_no=2)))
    r = TestClient(app).post(
        "/internal/document/vision-page",
        json={"page_no": 1, "mime": "image/png", "image_base64": IMAGE},
        headers=TOKEN,
    )
    assert r.status_code == 422
    assert r.json()["detail"] == "PAGE_NO_MISMATCH"


def test_endpoint_image_too_large_is_413(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deps, "get_llm", lambda: StubLlm(_page(), limit_mb=0.000001))
    r = TestClient(app).post(
        "/internal/document/vision-page",
        json={"page_no": 1, "mime": "image/png", "image_base64": IMAGE},
        headers=TOKEN,
    )
    assert r.status_code == 413
    assert r.json()["detail"] == "IMAGE_TOO_LARGE"
