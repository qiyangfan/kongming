"""检查控制面回调客户端的响应降级与路径构造。"""

import httpx
import pytest

from kongming_agent.apiclient import ApiClient
from kongming_agent.settings import Settings


async def test_rag_retrieve_non_json_200_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """200 但报文非 JSON(网关回 HTML 错误页等)→ None,不裸抛。"""
    client = ApiClient(Settings())

    async def fake_post(self: ApiClient, path: str, payload: dict[str, object]) -> httpx.Response:
        return httpx.Response(200, content=b"<html>Bad Gateway</html>")

    monkeypatch.setattr(ApiClient, "_post", fake_post)
    result = await client.rag_retrieve(tenant_key="t", datasource_key="default", question="q")
    assert result is None


async def test_rag_retrieve_valid_json_still_parsed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """对照组:正常 JSON 报文解析不受影响(防收敛误伤主路径)。"""
    client = ApiClient(Settings())

    async def fake_post(self: ApiClient, path: str, payload: dict[str, object]) -> httpx.Response:
        return httpx.Response(200, json={"schema_hint": "film 表:电影", "history_sql": "SELECT 1"})

    monkeypatch.setattr(ApiClient, "_post", fake_post)
    result = await client.rag_retrieve(tenant_key="t", datasource_key="default", question="q")
    assert result is not None
    assert result.schema_hint == "film 表:电影"
    assert result.history_sql == "SELECT 1"


async def test_rag_retrieve_doc_hints_citation_key_passthrough(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """将 API 返回的 citation_key 透传到 RagContext。"""
    client = ApiClient(Settings())

    async def fake_post(self: ApiClient, path: str, payload: dict[str, object]) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "schema_hint": "",
                "history_sql": "",
                "doc_hints": [
                    {
                        "source_ref": "退货政策.md §2",
                        "content": "7 天内可退",
                        "citation_key": "policy-A1B2",
                    },
                    {"source_ref": "旧版 api.md §1", "content": "无键命中"},
                ],
            },
        )

    monkeypatch.setattr(ApiClient, "_post", fake_post)
    result = await client.rag_retrieve(tenant_key="t", datasource_key="default", question="q")
    assert result is not None
    assert result.doc_hints[0]["citation_key"] == "policy-A1B2"
    # 键缺失(旧版 api)=空串:注入段表头与合法键集按既有空值语义回退 source_ref
    assert result.doc_hints[1]["citation_key"] == ""


async def test_rag_retrieve_user_id_payload_wiring(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """接线:user_id 携带时进回调负载;缺省(含 None/空串)不携带该键
    ——负载与既有形态逐字节同形(可见集合缺省=纯公共,api 侧)。"""
    client = ApiClient(Settings())
    captured: list[dict[str, object]] = []

    async def fake_post(self: ApiClient, path: str, payload: dict[str, object]) -> httpx.Response:
        captured.append(dict(payload))
        return httpx.Response(200, json={"schema_hint": "", "history_sql": ""})

    monkeypatch.setattr(ApiClient, "_post", fake_post)
    await client.rag_retrieve(
        tenant_key="t",
        datasource_key="default",
        question="q",
        user_id="01913b2e-7f2a-7cc2-9a4e-1c50f3e0c9d1",
    )
    assert captured[0]["user_id"] == "01913b2e-7f2a-7cc2-9a4e-1c50f3e0c9d1"
    await client.rag_retrieve(tenant_key="t", datasource_key="default", question="q")
    assert "user_id" not in captured[1]
    await client.rag_retrieve(tenant_key="t", datasource_key="default", question="q", user_id=None)
    assert "user_id" not in captured[2]


async def test_attachment_content_substitutes_attachment_id_in_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """附件 ID 必须进入 API 路径，查询参数继续携带用户与租户。"""
    client = ApiClient(Settings())
    captured: list[tuple[str, dict[str, str]]] = []

    async def fake_get(self: ApiClient, path: str, params: dict[str, str]) -> httpx.Response:
        captured.append((path, params))
        return httpx.Response(200, headers={"Content-Type": "image/jpeg"}, content=b"image bytes")

    monkeypatch.setattr(ApiClient, "_get_once", fake_get)
    attachment_id = "01913b2e-7f2a-7cc2-9a4e-1c50f3e0c9d1"

    result = await client.attachment_content(
        attachment_id, tenant_key="tenant-1", user_id="01913b2e-7f2a-7cc2-9a4e-1c50f3e0c9d2"
    )

    assert result == ("image/jpeg", b"image bytes")
    assert captured == [
        (
            f"/internal/attachment/{attachment_id}/content",
            {"tenant_key": "tenant-1", "user_id": "01913b2e-7f2a-7cc2-9a4e-1c50f3e0c9d2"},
        )
    ]


async def test_graph_checkpoint_put_uses_put_and_reports_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """检查点写入走 PUT;非 200 返回 False 触发降级,不误走 POST 得 405。"""
    client = ApiClient(Settings())
    calls: list[tuple[str, dict[str, object]]] = []

    async def fake_put(self: ApiClient, path: str, payload: dict[str, object]) -> httpx.Response:
        calls.append((path, dict(payload)))
        return httpx.Response(200 if len(calls) == 1 else 405, json={"ok": True})

    monkeypatch.setattr(ApiClient, "_put_once", fake_put)
    kwargs: dict[str, object] = {
        "tenant_key": "default",
        "thread_id": "task:t:step:s",
        "checkpoint_ns": "",
        "kind": "checkpoint",
        "checkpoint_id": "cp-1",
        "task_id": "t",
        "step_id": "s",
        "payload_type": "msgpack",
        "payload": b"abc",
    }
    assert await client.graph_checkpoint_put(**kwargs) is True  # type: ignore[arg-type]
    assert await client.graph_checkpoint_put(**kwargs) is False  # type: ignore[arg-type]
    assert calls[0][0] == "/internal/task/graph-checkpoint"


async def test_task_step_suspended_conflict_keeps_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """409 状态冲突必须把后端 detail 带出,供编排区分「未落地」与幂等重挂。"""
    client = ApiClient(Settings())

    async def fake_post(self: ApiClient, path: str, payload: dict[str, object]) -> httpx.Response:
        return httpx.Response(409, json={"detail": "步骤状态已变更,挂起未落地"})

    monkeypatch.setattr(ApiClient, "_post_once", fake_post)
    result = await client.task_step_suspended(
        task_id="t",
        tenant_key="default",
        step_id="s",
        epoch=1,
        confirm_id="cf-1",
        tool_name="create_system_announcement",
        summary="发布公告",
        thread_id="task:t:step:s",
    )
    assert result == {"status": "conflict", "detail": "步骤状态已变更,挂起未落地"}


async def test_attachment_content_encodes_path_segment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """附件 ID 进入路径前做路径段编码,避免斜杠/问号改变请求路径。"""
    client = ApiClient(Settings())
    captured: list[str] = []

    async def fake_get(self: ApiClient, path: str, params: dict[str, str]) -> httpx.Response:
        captured.append(path)
        return httpx.Response(200, headers={"Content-Type": "image/jpeg"}, content=b"x")

    monkeypatch.setattr(ApiClient, "_get_once", fake_get)
    await client.attachment_content("../a/b?x=1", tenant_key="t", user_id="u")
    assert captured == ["/internal/attachment/..%2Fa%2Fb%3Fx%3D1/content"]
