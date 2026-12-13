"""控制面跨仓契约对拍:固件=锦官 X-01 harness 产出的 v1 冻结契约
(tests/control_contracts/,来源与同步纪律见该目录 README)。

两个方向:
- 注册/心跳/健康事件:孔明生产、锦官消费——真实 ControlPlaneClient 构造的
  载荷按锦官 schema 校验,能力/权益键按单一来源元组逐字 pin(防线,防仓内
  静默漂移;键空间是锦官权益/策略包引用的事实源)。
- 快照:锦官生产、孔明消费——金样例反验合 schema,并走孔明 parse_snapshot
  完整验签解析,证明 envelope 一致、消费端可解析。
"""

import base64
import json
from pathlib import Path
from typing import cast

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from jsonschema import FormatChecker, validate

from kongming.control.capabilities import ADMIN_CAPABILITIES, CAPABILITIES, ENTITLEMENT_KEYS
from kongming.control.client import ControlPlaneClient
from kongming.control.identity import StaticTokenProvider
from kongming.control.models import HealthStatus
from kongming.control.payload import parse_snapshot

_CONTRACTS = Path(__file__).parent / "control_contracts" / "v1"

_SCHEMA_FILES = (
    "service-registration.schema.json",
    "service-heartbeat.schema.json",
    "health-event.schema.json",
    "snapshot.schema.json",
)


def _contract(name: str) -> dict[str, object]:
    """读取 vendor 的锦官契约固件。"""
    return cast("dict[str, object]", json.loads((_CONTRACTS / name).read_text()))


def _assert_conforms(payload: object, schema_name: str) -> None:
    """按锦官 schema 校验载荷(structure/required/enum/additionalProperties)。

    date-time format 校验器未随依赖安装,此处不生效;observed_at 的合法性
    由消费端 parse_snapshot 的 _parse_observed_at 兜底。
    """
    validate(payload, _contract(schema_name), format_checker=FormatChecker())


def _client(captured: list[tuple[str, object]]) -> ControlPlaneClient:
    """捕获上报载荷的 client(MockTransport 记录请求体,不发起真实网络)。"""

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={})

    return ControlPlaneClient(
        base_url="http://control.local",
        service_id="kongming",
        environment="local",
        token_provider=StaticTokenProvider("tok"),
        transport=httpx.MockTransport(handler),
    )


def _sent(captured: list[tuple[str, object]], path: str) -> dict[str, object]:
    """取指定路径的上报载荷(每路径一次上报,缺失即契约场景未触发)。"""
    hits = [payload for hit_path, payload in captured if hit_path == path]
    assert len(hits) == 1, f"预期 {path} 恰好上报一次,实际 {len(hits)} 次"
    return cast("dict[str, object]", hits[0])


def test_capability_keys_are_pinned() -> None:
    """能力/权益键集断言(防线):增删键须显式裁决并同步锦官能力目录口径,
    防止单一来源元组被静默漂移——注册上报与只读投影共用此清单。"""
    assert CAPABILITIES == (
        "chat",
        "nl2sql",
        "rag",
        "documents",
        "tools",
        "mcp",
        "connectors",
        "workflows",
        "triggers",
        "bots",
        "reports",
        "tasks",
        "voice",
        "admin-api",
        "service-read-api",
    )
    assert ADMIN_CAPABILITIES == (
        "datasource.manage",
        "rag.manage",
        "semantic.manage",
        "tool.manage",
        "mcp.manage",
        "connector.manage",
        "workflow.manage",
        "trigger.manage",
        "bot.manage",
        "guardrail.manage",
        "role.manage",
        "dept.manage",
        "team.manage",
        "command.local",
        "command.control",
    )
    assert ENTITLEMENT_KEYS == (
        "chat.calls",
        "bot.runs",
        "tool.calls",
        "report.generation",
        "task.execution",
    )


async def test_registration_payload_conforms_to_jinguan_schema() -> None:
    """注册载荷对拍:camelCase 六键、能力键=服务能力+权益键合并去重(与
    单一来源元组逐字一致)、健康事件独立成报。"""
    captured: list[tuple[str, object]] = []
    client = _client(captured)
    await client.register(
        service_id="kongming",
        instance_id="i-1",
        version="1.2.3",
        health=HealthStatus(ready=True, database=True, redis=True),
    )
    payload = _sent(captured, "/control/v1/registry/register")
    _assert_conforms(payload, "service-registration.schema.json")
    assert payload["serviceId"] == "kongming"
    # 字面期望与客户端实现解耦:拼接逻辑(漏拼/改序)变化时断言仍按契约红线拦截
    assert payload["capabilities"] == [
        "chat",
        "nl2sql",
        "rag",
        "documents",
        "tools",
        "mcp",
        "connectors",
        "workflows",
        "triggers",
        "bots",
        "reports",
        "tasks",
        "voice",
        "admin-api",
        "service-read-api",
        "chat.calls",
        "bot.runs",
        "tool.calls",
        "report.generation",
        "task.execution",
    ]
    assert payload["adminCapabilities"] == [
        "datasource.manage",
        "rag.manage",
        "semantic.manage",
        "tool.manage",
        "mcp.manage",
        "connector.manage",
        "workflow.manage",
        "trigger.manage",
        "bot.manage",
        "guardrail.manage",
        "role.manage",
        "dept.manage",
        "team.manage",
        "command.local",
        "command.control",
    ]
    health = _sent(captured, "/ingest/health")
    _assert_conforms(health, "health-event.schema.json")
    assert health["status"] == "UP"


async def test_heartbeat_payload_conforms_to_jinguan_schema() -> None:
    """心跳载荷对拍:仅 serviceId/instanceId 两键,健康另行独立上报。"""
    captured: list[tuple[str, object]] = []
    client = _client(captured)
    await client.heartbeat(
        service_id="kongming",
        instance_id="i-1",
        version="1.2.3",
        health=HealthStatus(ready=False, database=True, redis=False, detail="redis down"),
    )
    payload = _sent(captured, "/control/v1/registry/heartbeat")
    _assert_conforms(payload, "service-heartbeat.schema.json")
    assert payload == {"serviceId": "kongming", "instanceId": "i-1"}
    health = _sent(captured, "/ingest/health")
    _assert_conforms(health, "health-event.schema.json")
    assert health["status"] == "DEGRADED"


def test_snapshot_golden_example_conforms_and_parses() -> None:
    """快照金样例双向对拍:样例合锦官 snapshot schema(生产方形状未漂移),
    孔明 parse_snapshot 验签解析出一致的租户/权益/策略包/目录记录(消费方
    envelope 一致)。"""
    raw = (_CONTRACTS / "examples" / "snapshot-kongming.json").read_bytes()
    payload = json.loads(raw)
    _assert_conforms(payload, "snapshot.schema.json")

    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    signature = base64.b64encode(priv.sign(raw, padding.PKCS1v15(), hashes.SHA256())).decode()
    snapshot = parse_snapshot(
        raw,
        payload,
        expected_service_id="kongming",
        signature=signature,
        public_key=priv.public_key(),
    )
    assert snapshot.version == 7
    assert snapshot.etag == '"7f3c2a9d4b6e1f08"'
    assert [t.tenant_key for t in snapshot.sections.tenants] == ["t1"]
    assert [e.tenant_key for e in snapshot.sections.entitlements] == ["t1"]
    assert snapshot.sections.entitlements[0].entitlement_keys == ("bot.basic",)
    assert [p.package_key for p in snapshot.sections.policy_packages] == ["shared-guard"]
    assert [c.bot_key for c in snapshot.sections.catalog] == ["bot-1"]
    assert [c.visibility for c in snapshot.sections.catalog] == ["ALL"]
    assert [c.listing for c in snapshot.sections.catalog] == ["LISTED"]
    assert snapshot.sections.catalog[0].entitlement_key == "bot.basic"


def test_vendored_contracts_pinned_to_v1() -> None:
    """版本 pin:固件明确绑定锦官 v1;锦官升版(v2)时此处失败,提醒按
    README 同步纪律有意重对拍,禁止静默跟随。"""
    for name in _SCHEMA_FILES:
        schema = _contract(name)
        assert str(schema["$id"]).endswith("/v1"), f"{name} 已非 v1: {schema['$id']}"
