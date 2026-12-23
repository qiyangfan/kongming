/* audit 域 API 封装。类型契约由 ADR-005 管线生成(禁手写)。 */

import type { components, paths } from "./api-types.gen";
import { api } from "./api";

type SqlAuditPageOut = components["schemas"]["SqlAuditPageOut"];
type OperLogPageOut = components["schemas"]["OperLogPageOut"];
type WorkloadAnalysisIn = components["schemas"]["WorkloadAnalysisIn"];
type InterpretationOut =
  paths["/audit/sql/{audit_id}/interpretation"]["get"]["responses"][200]["content"]["application/json"];
type AdvisoryOut =
  paths["/audit/sql/{audit_id}/advisory"]["get"]["responses"][200]["content"]["application/json"];
type WorkloadOut = paths["/audit/workload"]["post"]["responses"][200]["content"]["application/json"];

interface SqlAuditParams {
  page?: number;
  size?: number;
  trace_id?: string;
  user_id?: string;
  tenant_id?: string;
  verdict?: "PASS" | "BLOCKED" | "ERROR";
  start_time?: string;
  end_time?: string;
}

/** SQL 审计分页 */
export function sqlAuditPage(params: SqlAuditParams): Promise<SqlAuditPageOut> {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === "" || v === null) continue;
    qs.set(k, String(v));
  }
  const suffix = qs.size > 0 ? `?${qs}` : "";
  return api.get<SqlAuditPageOut>(`/audit/sql/page${suffix}`);
}

interface OperLogParams {
  page?: number;
  size?: number;
  action?: string;
  user_id?: string;
  start_time?: string;
  end_time?: string;
}

/** 操作日志分页 */
export function operLogPage(params: OperLogParams): Promise<OperLogPageOut> {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === "" || v === null) continue;
    qs.set(k, String(v));
  }
  const suffix = qs.size > 0 ? `?${qs}` : "";
  return api.get<OperLogPageOut>(`/audit/oper/page${suffix}`);
}

/** SQL 解释按需加载。 */
export function sqlInterpretation(auditId: string): Promise<InterpretationOut> {
  return api.get<InterpretationOut>(`/audit/sql/${encodeURIComponent(auditId)}/interpretation`);
}

/** SQL 审核发现按需加载。 */
export function sqlAdvisory(auditId: string): Promise<AdvisoryOut> {
  return api.get<AdvisoryOut>(`/audit/sql/${encodeURIComponent(auditId)}/advisory`);
}

/** 按筛选条件分析可见的 SQL 执行负载。 */
export function analyzeWorkload(input: WorkloadAnalysisIn): Promise<WorkloadOut> {
  return api.post<WorkloadOut>("/audit/workload", input);
}
