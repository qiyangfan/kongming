# pyright: reportPrivateUsage=false
"""实体链接负例:语料外问题不得产生目标文档链接。"""

from pathlib import Path
from typing import Any, cast

import httpx
import pytest
import yaml
from conftest import API_BASE, _login

pytestmark = [pytest.mark.retrieval]

_FILE = Path(__file__).parent / "retrieval_linkage_negative.yaml"


async def test_negative_questions_do_not_link() -> None:
    data = cast("dict[str, Any]", yaml.safe_load(_FILE.read_text(encoding="utf-8")))
    token = await _login()
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=API_BASE, timeout=60.0) as c:
        for item in cast("list[dict[str, str]]", data["questions"]):
            r = await c.get(
                "/system/document/retrieval-probe",
                headers=headers,
                params={"datasource_key": "default", "question": item["question"]},
            )
            assert r.status_code == 200, f"{item['id']}: HTTP {r.status_code}"
            plan = cast("dict[str, Any]", r.json().get("doc_plan") or {})
            clauses = cast("list[dict[str, Any]]", plan.get("clauses") or [])
            assert not [clause for clause in clauses if str(clause.get("document_id") or "")], (
                f"{item['id']} 产生了语料外链接: {clauses}"
            )
