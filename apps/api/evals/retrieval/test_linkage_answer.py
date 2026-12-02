"""答案级二次取证验收集:真实 /chat/query 的 gold 文档来源覆盖。

前置:语料已由检索评测幂等上传(k8s 语料);评估栈已启动。
"""

from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from conftest import call_chat

pytestmark = [pytest.mark.retrieval]

_FILE = Path(__file__).parent / "retrieval_linkage_answer.yaml"


async def test_answer_sources_cover_gold_documents() -> None:
    data = cast("dict[str, Any]", yaml.safe_load(_FILE.read_text(encoding="utf-8")))
    rows = cast("list[dict[str, Any]]", data["questions"])
    misses: list[str] = []
    for item in rows:
        response = await call_chat(str(item["question"]), "default")
        assert response.status_code == 200, f"{item['id']}: HTTP {response.status_code}"
        body = cast("dict[str, Any]", response.json())
        sources = cast("list[dict[str, Any]]", body.get("sources") or [])
        docs = {str(s.get("doc_name") or s.get("source_ref") or "").split(" §")[0] for s in sources}
        gold_docs = {str(g["doc"]) for g in cast("list[dict[str, Any]]", item.get("gold") or [])}
        missing = {doc for doc in gold_docs if doc not in docs}
        if missing:
            misses.append(f"{item['id']}: missing={sorted(missing)} sources={sorted(docs)}")
        assert body.get("summary"), f"{item['id']}: 无回答正文"
    assert not misses, "答案级来源覆盖未过:\n" + "\n".join(misses)
