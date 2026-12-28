"""审计负载分析用例:可见范围内取样、限额检查、负载构造与分析器调用。"""

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol, cast

from kongming.audit.ports import AuditRepo


@dataclass(frozen=True)
class WorkloadRequest:
    tenant_id: str | None
    datasource_key: str
    start_time: datetime
    end_time: datetime
    threshold_ms: int | None
    ranking: Literal["sum", "mean", "max"]


class WorkloadEngine(Protocol):
    """执行负载报告的分析器接口。"""

    def workload(self, payload: dict[str, Any]) -> dict[str, Any]: ...


class WorkloadSampleLimitExceeded(Exception):
    """样本数量超过分析上限。"""


class WorkloadPayloadLimitExceeded(Exception):
    """分析输入的编码体积超过上限。"""


class WorkloadSampleChanged(Exception):
    """元数据检查与完整 SQL 读取之间样本发生变化。"""


class WorkloadEngineUnavailable(Exception):
    """分析器未配置或调用失败。"""


class WorkloadAnalysisService:
    def __init__(self, repo: AuditRepo) -> None:
        """创建负载分析用例并绑定审计查询端口。"""
        self._repo = repo

    async def analyze(
        self,
        *,
        actor_id: str,
        request: WorkloadRequest,
        engine: WorkloadEngine | None,
    ) -> dict[str, Any]:
        """按账号可见范围取样,构造受限输入并调用分析器。"""
        all_scope = await self._repo.user_has_scope_all(user_id=actor_id)
        if all_scope:
            tenant_ids = [request.tenant_id] if request.tenant_id is not None else None
        else:
            tenant_ids = await self._repo.workload_tenant_ids(user_id=actor_id)
        if engine is None:
            raise WorkloadEngineUnavailable("LIANNU_ENGINE_UNAVAILABLE")
        metadata = await self._repo.workload_sample_metadata(
            datasource_key=request.datasource_key,
            start_time=request.start_time,
            end_time=request.end_time,
            all_tenants=all_scope,
            tenant_ids=tenant_ids,
        )
        if len(metadata) > 1000:
            raise WorkloadSampleLimitExceeded("WORKLOAD_SAMPLE_LIMIT_EXCEEDED")
        self._check_payload_size(request, metadata)

        if not metadata:
            rows: list[dict[str, object]] = []
        else:
            selected_ids = [str(row["id"]) for row in metadata]
            rows = await self._repo.workload_samples(
                ids=selected_ids,
                datasource_key=request.datasource_key,
                start_time=request.start_time,
                end_time=request.end_time,
                all_tenants=all_scope,
                tenant_ids=tenant_ids,
            )
            if [str(row["id"]) for row in rows] != selected_ids:
                raise WorkloadSampleChanged("WORKLOAD_SAMPLE_CHANGED")

        payload = self._payload(request, rows)
        try:
            return engine.workload(payload)
        except Exception as exc:
            raise WorkloadEngineUnavailable("LIANNU_WORKLOAD_UNAVAILABLE") from exc

    def _check_payload_size(
        self, request: WorkloadRequest, metadata: list[dict[str, object]]
    ) -> None:
        """仅凭样本元数据预估输入体积,超限时不读取 SQL 原文。"""
        empty_rows = [{**row, "sql_text": ""} for row in metadata]
        base_size = self._payload_bytes(
            self._document(request, [self._observation(request, row) for row in empty_rows])
        )
        sql_bytes = sum(cast(int, row["sql_json_bytes"]) - 2 for row in metadata)
        if base_size + sql_bytes > 16 * 1024 * 1024:
            raise WorkloadPayloadLimitExceeded("WORKLOAD_PAYLOAD_LIMIT_EXCEEDED")

    def _payload(self, request: WorkloadRequest, rows: list[dict[str, object]]) -> dict[str, Any]:
        """按审计样本构造分析输入并核对最终字节数。"""
        payload = self._document(request, [self._observation(request, row) for row in rows])
        if self._payload_bytes(payload) > 16 * 1024 * 1024:
            raise WorkloadPayloadLimitExceeded("WORKLOAD_PAYLOAD_LIMIT_EXCEEDED")
        return payload

    @staticmethod
    def _observation(request: WorkloadRequest, row: dict[str, object]) -> dict[str, Any]:
        """把一条通过的审计记录转换成单次执行样本。"""
        return {
            "kind": "execution_sample",
            "identity": {
                "namespace": "kongming.audit",
                "scope": {
                    "tenant_id": str(row["tenant_id"]),
                    "datasource_key": request.datasource_key,
                },
                "native_id": str(row["id"]),
            },
            "sql": str(row.get("sql_text") or ""),
            "metrics": [
                {
                    "metric_id": "duration.execution",
                    "value": {"coefficient": cast(int, row["duration_ms"]), "scale": 0},
                    "unit": "ms",
                    "statistic": "sample",
                    "temporality": "single",
                    "source_field": "sys_sql_audit.duration_ms",
                }
            ],
        }

    @staticmethod
    def _document(request: WorkloadRequest, observations: list[dict[str, Any]]) -> dict[str, Any]:
        """组装分析器要求的方言、样本和排序阈值。"""
        policy: dict[str, Any] = {
            "ranking": {
                "metric_id": "duration.execution",
                "statistic": request.ranking,
                "unit": "ms",
                "temporality": "single",
            }
        }
        if request.threshold_ms is not None:
            policy["thresholds"] = [
                {
                    "metric_id": "duration.execution",
                    "statistic": "sample",
                    "temporality": "single",
                    "unit": "ms",
                    "op": ">",
                    "value": {"coefficient": request.threshold_ms, "scale": 0},
                }
            ]
        return {"dialect": "postgres", "observations": observations, "policy": policy}

    @staticmethod
    def _payload_bytes(payload: dict[str, Any]) -> int:
        """计算紧凑 JSON 输入的 UTF-8 字节数。"""
        return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
