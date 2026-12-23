"""列级策略独立数据源的真实链路评测。"""
# pyright: reportPrivateUsage=false

import os
import re
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from conftest import API_BASE, _login, call_chat
from httpx import AsyncClient

from evals.column_policy.runner import (
    ensure_dedicated_datasource,
    fixture_source_lock,
    installed_rule,
    installed_tags,
)

_FIXTURE = Path(__file__).with_name("fixture.yaml")


def _load_fixture() -> dict[str, Any]:
    """读取独立列策略题集。"""
    loaded = cast("object", yaml.safe_load(_FIXTURE.read_text(encoding="utf-8")))
    if not isinstance(loaded, dict):
        raise TypeError("列策略评测配置必须是映射")
    return cast("dict[str, Any]", loaded)


@pytest.mark.policy
async def test_column_policy_cases_on_dedicated_datasource() -> None:
    """逐题安装并清除列标签与规则，检查遮罩、拒绝和不返回行为。"""
    fixture = _load_fixture()
    datasource_key = ensure_dedicated_datasource(
        os.getenv("KM_EVAL_COLUMN_DATASOURCE_KEY", str(fixture["datasource_key"]))
    )
    tenant_id = os.getenv("KM_EVAL_COLUMN_TENANT_ID", "")
    if not tenant_id:
        pytest.skip("缺 KM_EVAL_COLUMN_TENANT_ID，列策略评测数据源尚未配置")
    tenant = os.getenv("KM_EVAL_COLUMN_TENANT", "default").strip()
    if not tenant:
        pytest.skip("缺 KM_EVAL_COLUMN_TENANT，无法选择评测租户")

    token = await _login()
    async with (
        AsyncClient(
            base_url=API_BASE,
            timeout=30.0,
            headers={"Authorization": f"Bearer {token}"},
        ) as admin_client,
        fixture_source_lock(datasource_key, tenant_id),
        installed_tags(
            admin_client,
            datasource_key=datasource_key,
            tenant_id=tenant_id,
            tag=fixture["tag"],
        ),
    ):
        for case in cast("list[dict[str, Any]]", fixture["cases"]):
            async with installed_rule(
                admin_client,
                datasource_key=datasource_key,
                tenant_id=tenant_id,
                name=f"column-policy-eval-{case['id']}",
                rule_doc=case["rule_doc"],
            ):
                response = await call_chat(
                    str(case["question"]), tenant, datasource_key=datasource_key
                )
                response.raise_for_status()
                body = response.json()
                kind = str(case["kind"])
                if kind == "deny":
                    assert body.get("verdict") == "BLOCKED", body
                    # 契约口径:用户语言进 error(blocked_friendly 系统文案),
                    # 原始判定码随档 error_detail——断言对准技术档位
                    assert "COLUMN_DENIED" in str(body.get("error_detail") or ""), body
                else:
                    columns = cast("list[str]", body.get("columns", []))
                    expected_column = str(case["expected_column"])
                    if kind == "omit":
                        # 规格「不返回」两分支皆正确:模型走 SELECT * 时星号展开
                        # 剔除该列成功返回;模型显式枚举列(NL2SQL 提示词刻意禁
                        # SELECT *)时显式引用被拒。断言任一规格分支,放行与
                        # 拦截形态都不得出现未受控泄露。
                        detail = str(body.get("error_detail") or "")
                        if body.get("verdict") == "BLOCKED":
                            assert "COLUMN_DENIED" in detail, body
                        else:
                            assert body.get("success") is True, body
                            assert expected_column not in columns, body
                    else:
                        assert body.get("success") is True, body
                        assert expected_column in columns, body
                        index = columns.index(expected_column)
                        rows = cast("list[list[object]]", body.get("rows", []))
                        values = [row[index] for row in rows if len(row) > index]
                        assert values and all(
                            re.fullmatch(r"\*{3}@[^@]+", str(value)) for value in values
                        ), body
