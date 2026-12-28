"""文档实体抽取(api 面 openai 兼容 chat 出站;部署级注册,缺省关)。

SAG 对照借鉴的单库化形态:实体=轻量词法索引(非语义载体),按父块批量
抽取、子块粒度落库;抽取失败降级为该文档无实体(与能力未开启不可区分),
每次出站留痕 sys_llm_usage(任务 doc_entity,凭证不落任何列)。
出口纪律与精排级同源:https 端点、私网/本机需显式豁免、不采环境代理。
"""

import ipaddress
import json
import logging
import re
import socket
import time
import unicodedata
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Protocol, cast
from urllib.parse import urlsplit

import httpx
from sqlalchemy import text

from kongming.config import Settings, get_settings
from kongming.db import get_sessionmaker, uuid7
from kongming.llmusage.events import enqueue_direct_llm_events
from kongming.rag.entity_roles import (
    ANCHOR_ROLES as ANCHOR_ROLES,
)
from kongming.rag.entity_roles import (
    ENTITY_ROLES as ENTITY_ROLES,
)
from kongming.rag.entity_roles import (
    is_bridgeable_anchor as is_bridgeable_anchor,
)
from kongming.rag.entity_roles import (
    normalize_entity_role as normalize_entity_role,
)
from kongming.trace import get_trace_id

log = logging.getLogger(__name__)

_REASON_UNAVAILABLE = "unavailable"
_REASON_TIMEOUT = "timeout"
_REASON_RATELIMIT = "ratelimit"

_SYSTEM_PROMPT = (
    "你是文档实体抽取器。给定一个父块文本与其切分出的子块列表,"
    "为每个子块抽取带类型的实体。要求:\n"
    "1. 只抽确定性指称,不抽泛词(如 系统、用户、内容、信息、规则)\n"
    "2. 实体名使用原文写法,每子块最多 8 个\n"
    "3. type 只能是:OPERATOR(运营商/机构主体)、REGISTRATION(注册号/登记号/牌照)、"
    "MODEL(型号)、PRODUCT(产品名)、CONTRACT_ID(合同号/工单号/单据号)、"
    "LOCATION(地点)、PERSON(人名)、ORG(组织)、EVENT(事件)、OTHER(其他)\n"
    '4. 输出严格 JSON:{"entities": [[{"name":"实体1","type":"OPERATOR"}, ...],'
    " [子块2的实体...]]},数组与子块一一对应,不输出任何其他文本"
)

# 响应族未完整取得(拒连在 macOS anyio 后端以 ReadError 浮现,按语义归纳)
_UNDELIVERED = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.RemoteProtocolError,
    httpx.ReadError,
    httpx.WriteError,
    httpx.CloseError,
)

# 响应字节闸(父块批量抽取的 JSON 量级远小于此)
_EXTRACT_RESPONSE_CAP = 1024 * 1024


class EntityExtractError(Exception):
    """实体抽取服务不可用/超时/报文畸形——调用方按降级处理(无实体)。

    retryable=False 表示重试无意义(上游 4xx 这类请求本身有问题),后台作业应
    直接落失败终态,不再浪费重试次数。"""

    def __init__(self, reason: str, detail: str, *, retryable: bool = True) -> None:
        super().__init__(detail)
        self.reason = reason
        self.retryable = retryable


def normalize_entity_name(name: str) -> str:
    """实体规范化 join 键:NFKC + casefold + 空白折叠(纯函数)。"""
    collapsed = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", name)).strip()
    return collapsed.casefold()


# 法律实体后缀:只在词尾、且前面有空白/逗号时剥离,避免误伤普通词尾。
# 覆盖常见公司/机构形态;不做同义词表,不按租户/文档名特判。
_LEGAL_SUFFIX_RE = re.compile(
    r"(?:[,\s]+)(?:inc|incorporated|llc|ltd|limited|corp|corporation|co|company|"
    r"plc|gmbh|ag|sa|bv|nv|pty|llp|lp|pc|pllc|srl|kk|oyj|ab)\.?$",
    re.IGNORECASE,
)
_LEGAL_SUFFIX_MAX_STRIP = 3  # 兼容 "Co., Ltd." 这类叠加后缀


def canonical_entity_name(name: str) -> str:
    """实体 join 键:规范化 + 去首尾标点 + 法律后缀收敛(纯函数)。

    只剥离确定性的机构后缀(Inc/LLC/Ltd 等,后缀前须为空白或逗号);
    不做同义词表或向量聚类,避免把不同实体误并。"""
    norm = normalize_entity_name(name).strip(" \t\r\n.,;:，。；：、()（）[]【】")
    for _ in range(_LEGAL_SUFFIX_MAX_STRIP):
        stripped = _LEGAL_SUFFIX_RE.sub("", norm).strip(" \t\r\n.,;:，。；：、")
        if stripped == norm or len(stripped) < 2:
            break
        norm = stripped
    return norm


class EntityExtractorPort(Protocol):
    """实体抽取窄端口(父块批量抽取 + 问句实体识别)。

    实现=DocEntityExtractor(api 面 openai 兼容出站);检索/上传编排与
    测试脚本假体都按端口消费(端口纪律,同 RerankPort 形态)。"""

    async def extract(
        self, parent_text: str, child_texts: list[str]
    ) -> Sequence[Sequence[tuple[str, str] | str]]: ...

    async def query_entities(self, question: str, *, max_entities: int = 8) -> list[str]: ...


def _strip_code_fence(body: str) -> str:
    """剥离 LLM 响应常见的代码栅栏包裹(容忍不完整栅栏形态)。"""
    body = body.strip()
    if body.startswith("```"):
        body = re.sub(r"^```[a-zA-Z]*\n?", "", body)
        body = re.sub(r"\n?```$", "", body).strip()
    return body


def _json_dict(raw: str, detail: str) -> dict[str, object]:
    """响应 JSON 装载并校验顶层对象(代码栅栏与前后缀噪声容忍)。

    抽取器偶发在 JSON 前后带解释文字:先按原样解析,失败再截取最外层 {...}
    重试一次;仍失败才判报文畸形(被截断的报文救不回来,照实判失败)。
    """
    body = _strip_code_fence(raw)
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        start, end = body.find("{"), body.rfind("}")
        if start < 0 or end <= start:
            raise EntityExtractError(_REASON_UNAVAILABLE, "响应报文畸形(JSONDecodeError)") from None
        try:
            data = json.loads(body[start : end + 1])
        except (ValueError, TypeError) as e:
            raise EntityExtractError(
                _REASON_UNAVAILABLE, f"响应报文畸形({type(e).__name__})"
            ) from e
    if not isinstance(data, dict):
        raise EntityExtractError(_REASON_UNAVAILABLE, detail)
    return cast("dict[str, object]", data)


def _obj_list(value: object, detail: str) -> list[object]:
    """object → list[object] 校验窄化(非数组即畸形)。"""
    if not isinstance(value, list):
        raise EntityExtractError(_REASON_UNAVAILABLE, detail)
    return cast("list[object]", value)


def _usage_tokens(payload: dict[str, object]) -> tuple[int, int, int]:
    """响应 usage → (prompt, completion, total);缺失/畸形按 0,不阻断抽取。"""
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return (0, 0, 0)
    body = cast("dict[str, object]", usage)

    def _int(key: str) -> int:
        value = body.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
        return 0

    return (_int("prompt_tokens"), _int("completion_tokens"), _int("total_tokens"))


def _parse_chat_reply(raw: str) -> tuple[str, tuple[int, int, int]]:
    """chat 响应取首条 message.content 与 usage;结构/内容缺失均按畸形上抛。"""
    payload = _json_dict(raw, "响应报文畸形(对象缺失)")
    choices = _obj_list(payload.get("choices"), "响应缺 choices")
    if not choices or not isinstance(choices[0], dict):
        raise EntityExtractError(_REASON_UNAVAILABLE, "响应缺 choices")
    message = cast("dict[str, object]", choices[0]).get("message")
    message_dict = cast("dict[str, object]", message) if isinstance(message, dict) else None
    content = message_dict.get("content") if message_dict is not None else None
    if not isinstance(content, str):
        raise EntityExtractError(_REASON_UNAVAILABLE, "响应缺 message.content")
    return content, _usage_tokens(payload)


def _entity_pair(item: object) -> tuple[str, str] | None:
    """单条实体项 → (原文名, 角色);空名/畸形返回 None。

    兼容旧形态纯字符串(type=OTHER)与 {"name","type"} 对象。返回原文名,
    由服务层再算规范化 join 键(索引同时保留原文名与规范化名)。"""
    if isinstance(item, dict):
        body = cast("dict[str, object]", item)
        name = body.get("name") or body.get("entity") or body.get("text")
        role = body.get("type") or body.get("role") or "OTHER"
        text = str(name or "")
    else:
        text, role = str(item), "OTHER"
    if not normalize_entity_name(text):
        return None
    return text.strip(), normalize_entity_role(role)


def _parse_entities(raw: str, child_count: int) -> list[list[tuple[str, str]]]:
    """父块批量抽取响应解析:返回与子块一一对应的 (实体名, 角色) 列表。

    长度不符按子块数截断/补空(抽多不惩罚);格子非数组按空处理。"""
    data = _json_dict(raw, "响应报文畸形(对象缺失)")
    entities = _obj_list(data.get("entities"), "响应缺 entities 数组")
    out: list[list[tuple[str, str]]] = []
    for i in range(child_count):
        cell: object = entities[i] if i < len(entities) else []
        cell_list = cast("list[object]", cell) if isinstance(cell, list) else []
        pairs = {pair for item in cell_list if (pair := _entity_pair(item)) is not None}
        out.append(sorted(pairs))
    return out


class DocEntityExtractor:
    """openai 兼容 chat 实体抽取器(凭证仅进程内,repr 不回显)。

    失败在执行器内收敛为 EntityExtractError(三类 reason);降级决策与
    落库编排由消费方(documents_ingest)承担。transport 仅测试注入。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_s: float,
        via: str = "unknown",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.model = model
        self._via = via
        self._endpoint = base_url.rstrip("/") + "/chat/completions"
        self._api_key = api_key
        self._timeout_s = timeout_s
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    def __repr__(self) -> str:  # 凭证不进 repr
        return f"DocEntityExtractor(model={self.model})"

    def _get_client(self) -> httpx.AsyncClient:
        """实例内复用单个客户端:并发抽取下每个父块一次 TLS 握手代价可观。"""
        if self._client is None:
            self._client = httpx.AsyncClient(
                trust_env=False,  # 出站受控:不采环境代理(与精排级同源)
                timeout=httpx.Timeout(self._timeout_s),
                transport=self._transport,
            )
        return self._client

    async def aclose(self) -> None:
        """关闭复用客户端(调用方生命周期结束时调用)。"""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _post_chat(self, system: str, user_content: str) -> str:
        """单次流式 POST 并按字节闸读满响应正文(不解析)。"""
        async with self._get_client().stream(
            "POST",
            self._endpoint,
            json={
                "model": self.model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user_content},
                ],
                "temperature": 0,
            },
            headers={"Authorization": f"Bearer {self._api_key}"},
        ) as resp:
            resp.raise_for_status()
            buf = bytearray()
            async for chunk in resp.aiter_bytes(65536):
                buf.extend(chunk)
                if len(buf) > _EXTRACT_RESPONSE_CAP:
                    raise EntityExtractError(_REASON_UNAVAILABLE, "响应超字节闸")
            return buf.decode("utf-8", errors="replace")

    async def _chat(self, system: str, user_content: str) -> tuple[str, tuple[int, int, int]]:
        """单次 chat 出站(字节闸内读响应+响应归一);错误归一为 EntityExtractError。"""
        try:
            raw = await self._post_chat(system, user_content)
            content, tokens = _parse_chat_reply(raw)
        except _UNDELIVERED as e:
            raise EntityExtractError(_REASON_UNAVAILABLE, f"拒连({type(e).__name__})") from e
        except EntityExtractError:
            raise
        except httpx.TimeoutException as e:
            raise EntityExtractError(_REASON_TIMEOUT, f"读超时({type(e).__name__})") from e
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            reason = _REASON_RATELIMIT if code == 429 else _REASON_UNAVAILABLE
            # 4xx(除 429 限流)是请求本身的问题,重试只会重复失败
            retryable = code in (408, 425, 429) or code >= 500
            raise EntityExtractError(reason, f"上游 HTTP {code}", retryable=retryable) from e
        except httpx.TransportError as e:
            raise EntityExtractError(_REASON_UNAVAILABLE, f"传输失败({type(e).__name__})") from e
        else:
            return content, tokens

    async def _record_usage(
        self,
        latency_ms: int,
        status: str,
        tokens: tuple[int, int, int] = (0, 0, 0),
    ) -> None:
        """出站留痕(sys_llm_usage;独立短事务,失败只告警不阻断)。

        token 取自响应 usage(缺失记 0);status=结果态口径:SUCCESS 仅在响应
        解析完整成功后,报文畸形/出站失败均 ERROR。trace_id 取请求级单源;
        tenant 置空:抽取器端口不带租户上下文,用量面按 task=doc_entity 聚合。
        成功且 via=direct 时按非计费 LLM 事件口径入控制 outbox(缺省关闭)。"""
        usage_id = str(uuid7())
        try:
            async with get_sessionmaker()() as s:
                await s.execute(
                    text(
                        "INSERT INTO public.sys_llm_usage"
                        " (id, trace_id, tenant_id, model, task, prompt_tokens,"
                        "  completion_tokens, total_tokens, latency_ms, status, via)"
                        " VALUES (:id, :trace_id, NULL, :model, :task, :pt, :ct, :tt,"
                        "         :latency_ms, :status, :via)"
                    ),
                    {
                        "id": usage_id,
                        "trace_id": get_trace_id(),
                        "model": self.model,
                        "task": "doc_entity",
                        "pt": tokens[0],
                        "ct": tokens[1],
                        "tt": tokens[2],
                        "latency_ms": latency_ms,
                        "status": status,
                        "via": self._via,
                    },
                )
                await s.commit()
        except Exception:
            log.warning("实体抽取留痕失败(不阻断)", exc_info=True)
            return
        try:
            enqueue_direct_llm_events(
                [
                    {
                        "id": usage_id,
                        "tenant_key": None,
                        "model": self.model,
                        "total_tokens": tokens[2],
                        "via": self._via,
                        "status": status,
                    }
                ],
                {usage_id},
            )
        except Exception:  # 观测入队失败不得掩盖抽取结果(本方法在 finally 中)
            log.warning("实体抽取事件入队失败(不阻断)", exc_info=True)

    async def extract(
        self, parent_text: str, child_texts: list[str]
    ) -> list[list[tuple[str, str]]]:
        """父块批量抽取:返回与 child_texts 一一对应的 (实体名, 角色) 列表。

        子块列表为空或父块无文本时零出站返回空(不留痕);抽多不惩罚
        (截断对齐)。留痕 status=结果态(报文畸形=ERROR)。"""
        if not child_texts or not parent_text.strip():
            return [[] for _ in child_texts]
        started = time.monotonic()
        # 初值 ERROR:只有解析完整成功才改 SUCCESS(取消/未知异常不得记成成功)
        status = "ERROR"
        tokens = (0, 0, 0)
        try:
            numbered = "\n".join(f"[{i}] {t}" for i, t in enumerate(child_texts))
            user_content = f"# 父块\n{parent_text[:2000]}\n\n# 子块\n{numbered}"
            raw, tokens = await self._chat(_SYSTEM_PROMPT, user_content)
            parsed = _parse_entities(raw, len(child_texts))
            status = "SUCCESS"
            return parsed
        finally:
            await self._record_usage(int((time.monotonic() - started) * 1000), status, tokens)

    async def query_entities(self, question: str, *, max_entities: int = 8) -> list[str]:
        """问句实体识别(检索扩展路);失败抛 EntityExtractError 由调用方降级词法。

        留痕 status=结果态(与 extract 同口径);空问句零出站不留痕。"""
        question = question.strip()
        if not question:
            return []
        started = time.monotonic()
        status = "ERROR"
        tokens = (0, 0, 0)
        try:
            raw, tokens = await self._chat(
                "你是问句实体抽取器:抽取问句中的专有名词、别名与关键业务概念,"
                "不抽泛词,实体名用原文写法。"
                '输出严格 JSON:{"entities": ["实体1", ...]},不输出任何其他文本。',
                f"问句:{question[:500]}",
            )
            data = _json_dict(raw, "响应报文畸形(对象缺失)")
            entities = _obj_list(data.get("entities"), "响应缺 entities 数组")
            out: list[str] = []
            seen: set[str] = set()
            for item in entities:
                name = normalize_entity_name(str(item))
                if name and name not in seen:
                    seen.add(name)
                    out.append(name)
            status = "SUCCESS"
            return out[:max_entities]
        finally:
            await self._record_usage(int((time.monotonic() - started) * 1000), status, tokens)


def _is_private_ip(value: str) -> bool:
    """IP 是否落在私网、本机、链路本地或未指定范围。"""
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_unspecified
        or ip.is_multicast
        or ip.is_reserved
    )


def _is_private_host(hostname: str) -> bool:
    """私网/本机主机判定(实体 LLM 端点缺省拒绝,显式豁免才放行)。

    域名先解析全部地址,任一解析结果落在内网即拒绝,避免域名指向内网绕过。"""
    host = hostname.lower().strip(".")
    if not host:
        return True
    if host == "localhost" or host.endswith(".local"):
        return True
    if _is_private_ip(host):
        return True
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    return any(_is_private_ip(str(info[4][0])) for info in infos if info[4])


@asynccontextmanager
async def doc_entity_extractor_scope() -> AsyncGenerator[DocEntityExtractor | None]:
    """按配置建抽取器,退出时关闭其复用连接;调用方不必关心生命周期。"""
    extractor = build_doc_entity_extractor()
    try:
        yield extractor
    finally:
        # 端口协议不强制 aclose(测试替身可能没有),按可选能力收口
        if extractor is not None:
            closer = cast(
                "Callable[[], Awaitable[None]] | None", getattr(extractor, "aclose", None)
            )
            if callable(closer):
                await closer()


def build_doc_entity_extractor(settings: Settings | None = None) -> DocEntityExtractor | None:
    """按 KM_DOC_ENTITY_* 配置创建实体抽取器;未启用/配置残缺/出口非法返回 None。

    未启用=能力从未存在(零行为);出口校验:https 且非私网(私网需
    KM_DOC_ENTITY_ALLOW_PRIVATE_LLM=true 显式豁免,本地 dev 形态)。"""
    s = settings or get_settings()
    if not s.doc_entity_enabled:
        return None
    base_url = (s.doc_entity_llm_base_url or "").strip()
    key = (s.doc_entity_llm_api_key or "").strip()
    model = (s.doc_entity_llm_model or "").strip()
    if not base_url or not key or not model:
        return None
    parsed = urlsplit(base_url)
    hostname = parsed.hostname or ""
    private = _is_private_host(hostname)
    if parsed.scheme != "https" or not hostname:
        # 非 https 仅在私网显式豁免形态放行(本地 dev 本机端点);公网 http 恒拒
        if not (private and s.doc_entity_allow_private_llm):
            log.warning("实体抽取端点须为 https 且含主机名,条目剔除,实体级不生效:%s", base_url)
            return None
    elif private and not s.doc_entity_allow_private_llm:
        log.warning("实体抽取端点为私网/本机地址且未显式豁免,条目剔除,实体级不生效:%s", hostname)
        return None
    return DocEntityExtractor(
        base_url=base_url,
        api_key=key,
        model=model,
        timeout_s=s.doc_entity_timeout_ms / 1000,
        via=s.doc_entity_llm_via,
    )
