"""文档格式回归:真实上传/导入、检索/问答,覆盖表格、文本层 PDF、扫描件导入与长文档。"""

# pyright: reportPrivateUsage=false

import httpx
import pytest
from conftest import API_BASE, _login

from evals.retrieval.format_qa import run_format_qa

pytestmark = [pytest.mark.retrieval]


async def test_document_format_qa() -> None:
    token = await _login()
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=API_BASE, timeout=180.0, trust_env=False) as c:
        failures = await run_format_qa(c, headers)
    assert not failures, "\n".join(failures)
