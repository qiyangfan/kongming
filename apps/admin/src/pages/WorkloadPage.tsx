import { useState } from "react";
import { useQuery, useMutation } from "@tanstack/react-query";

import { analyzeWorkload } from "@kongming/api-client/audit-api";
import { datasourceApi } from "@kongming/api-client/datasource-api";
import { systemApi } from "@kongming/api-client/system-api";
import type { components } from "@kongming/api-client/api-types.gen";
import { Badge } from "@kongming/ui/badge";
import { Button } from "@kongming/ui/button";
import { EmptyState } from "@kongming/ui/empty-state";
import { ErrorAlert } from "@kongming/ui/error-alert";
import { FormRow } from "@kongming/ui/form-row";
import { Input } from "@kongming/ui/input";
import { PageHeader } from "@kongming/ui/page-header";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@kongming/ui/select";

type WorkloadInput = components["schemas"]["WorkloadAnalysisIn"];
type JsonObject = Record<string, unknown>;

function objectValue(value: unknown): JsonObject | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as JsonObject)
    : null;
}

function displayText(value: unknown): string {
  return typeof value === "string" || typeof value === "number" ? String(value) : "—";
}

function workloadStatus(value: unknown): string {
  if (value === "PASS") return "未命中阈值";
  if (value === "BLOCKED") return "需性能复核";
  if (value === "ERROR") return "分析错误";
  return displayText(value);
}

function jsonText(value: unknown): string {
  return JSON.stringify(value, null, 2);
}

export default function WorkloadPage() {
  const [datasourceKey, setDatasourceKey] = useState("default");
  const [tenantId, setTenantId] = useState("");
  const [startTime, setStartTime] = useState("");
  const [endTime, setEndTime] = useState("");
  const [threshold, setThreshold] = useState("");
  const [thresholdError, setThresholdError] = useState("");
  const [ranking, setRanking] = useState<WorkloadInput["ranking"]>("sum");
  const analysis = useMutation({ mutationFn: (input: WorkloadInput) => analyzeWorkload(input) });
  const sources = useQuery({
    queryKey: ["admin", "datasource-options"],
    queryFn: datasourceApi.options,
  });
  const tenants = useQuery({
    queryKey: ["admin", "tenants"],
    queryFn: systemApi.listTenants,
    retry: false,
  });

  const submit = () => {
    if (!startTime || !endTime || !datasourceKey.trim()) return;
    const thresholdMs = threshold.trim() ? Number(threshold) : undefined;
    if (thresholdMs !== undefined && (!Number.isSafeInteger(thresholdMs) || thresholdMs < 0)) {
      setThresholdError("耗时阈值必须是非负整数，你也可以留空。");
      return;
    }
    const start = new Date(startTime);
    const end = new Date(endTime);
    if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime()) || start >= end) {
      setThresholdError("开始时间必须早于结束时间，且时间有效。");
      return;
    }
    setThresholdError("");
    analysis.mutate({
      datasource_key: datasourceKey.trim(),
      ...(tenantId ? { tenant_id: tenantId } : {}),
      start_time: start.toISOString(),
      end_time: end.toISOString(),
      ...(thresholdMs !== undefined ? { threshold_ms: thresholdMs } : {}),
      ranking,
    });
  };
  return (
    <div className="space-y-4">
      <PageHeader
        title="负载分析"
        description="按数据库执行耗时分析审计样本；统计不代表端到端响应时间。"
      />
      {sources.isError && <ErrorAlert text="数据源列表加载失败，请重试。" />}
      <WorkloadForm
        datasourceOptions={sources.data ?? []}
        datasourcePending={sources.isPending}
        tenantOptions={tenants.data ?? []}
        tenantPending={tenants.isPending}
        tenantError={tenants.isError}
        tenantId={tenantId}
        setTenantId={setTenantId}
        datasourceKey={datasourceKey}
        setDatasourceKey={setDatasourceKey}
        startTime={startTime}
        setStartTime={setStartTime}
        endTime={endTime}
        setEndTime={setEndTime}
        threshold={threshold}
        setThreshold={(value) => {
          setThreshold(value);
          setThresholdError("");
        }}
        thresholdError={thresholdError}
        ranking={ranking}
        setRanking={setRanking}
        pending={analysis.isPending}
        onSubmit={submit}
      />
      <WorkloadResults data={analysis.data} pending={analysis.isPending} error={analysis.isError} />
    </div>
  );
}

function WorkloadResults({
  data,
  pending,
  error,
}: {
  data: unknown;
  pending: boolean;
  error: boolean;
}) {
  const report = objectValue(data);
  if (error) {
    return (
      <ErrorAlert text="分析失败。请确认时间范围和数据源后重试；引擎不可用时不会显示成空报告。" />
    );
  }
  if (!report) {
    return pending ? null : <EmptyState>尚未生成报告。选择数据源和时间范围后开始分析。</EmptyState>;
  }
  const findings = Array.isArray(report.findings) ? report.findings : [];
  const groups = Array.isArray(report.ranking) ? report.ranking : [];
  const skipped = Array.isArray(report.skipped) ? report.skipped : [];
  const completeness = Array.isArray(report.completeness) ? report.completeness : [];
  return (
    <section className="space-y-3 rounded-lg border border-border bg-card p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-lg font-semibold">分析报告</h2>
        <Badge variant="outline">{workloadStatus(report.status)}</Badge>
        <span className="text-sm text-muted-foreground">
          {displayText(report.record_count)} 条样本 ·{" "}
          {completeness.map(String).join("、") || "无缺口"}
        </span>
      </div>
      <div className="grid gap-3 lg:grid-cols-2">
        <ReportSection title="阈值发现" items={findings} empty="没有命中阈值的样本。" />
        <ReportSection title="按查询指纹排序" items={groups} empty="没有可排序的查询组。" />
      </div>
      {skipped.length > 0 && <ReportSection title="未纳入项目" items={skipped} empty="无" />}
    </section>
  );
}

function WorkloadForm({
  datasourceOptions,
  datasourcePending,
  tenantOptions,
  tenantPending,
  tenantError,
  tenantId,
  setTenantId,
  datasourceKey,
  setDatasourceKey,
  startTime,
  setStartTime,
  endTime,
  setEndTime,
  threshold,
  setThreshold,
  thresholdError,
  ranking,
  setRanking,
  pending,
  onSubmit,
}: {
  datasourceOptions: { datasource_key: string; name: string }[];
  datasourcePending: boolean;
  tenantOptions: { id: string; tenant_key: string }[];
  tenantPending: boolean;
  tenantError: boolean;
  tenantId: string;
  setTenantId: (value: string) => void;
  datasourceKey: string;
  setDatasourceKey: (value: string) => void;
  startTime: string;
  setStartTime: (value: string) => void;
  endTime: string;
  setEndTime: (value: string) => void;
  threshold: string;
  setThreshold: (value: string) => void;
  thresholdError: string;
  ranking: WorkloadInput["ranking"];
  setRanking: (value: WorkloadInput["ranking"]) => void;
  pending: boolean;
  onSubmit: () => void;
}) {
  return (
    <section className="space-y-3 rounded-lg border border-border bg-card p-4">
      <h2 className="text-lg font-semibold">分析条件</h2>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-6">
        <FormRow label="租户" htmlFor="workload-tenant">
          <Select
            value={tenantId || "ALL"}
            onValueChange={(value) => setTenantId(value === "ALL" ? "" : value)}
            disabled={tenantPending || tenantError}
          >
            <SelectTrigger id="workload-tenant">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="ALL">全部</SelectItem>
              {tenantOptions.map((tenant) => (
                <SelectItem key={tenant.id} value={tenant.id}>
                  {tenant.tenant_key}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {tenantError && (
            <p role="alert" className="text-xs text-destructive">
              租户筛选不可用
            </p>
          )}
        </FormRow>
        <FormRow label="数据源" htmlFor="workload-datasource">
          <Select
            value={datasourceKey}
            onValueChange={setDatasourceKey}
            disabled={datasourcePending}
          >
            <SelectTrigger id="workload-datasource">
              <SelectValue placeholder="选择数据源" />
            </SelectTrigger>
            <SelectContent>
              {datasourceOptions.map((source) => (
                <SelectItem key={source.datasource_key} value={source.datasource_key}>
                  {source.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </FormRow>
        <FormRow label="开始时间" htmlFor="workload-start-time">
          <Input
            id="workload-start-time"
            type="datetime-local"
            value={startTime}
            onChange={(event) => setStartTime(event.target.value)}
          />
        </FormRow>
        <FormRow label="结束时间" htmlFor="workload-end-time">
          <Input
            id="workload-end-time"
            type="datetime-local"
            value={endTime}
            onChange={(event) => setEndTime(event.target.value)}
          />
        </FormRow>
        <FormRow label="耗时阈值（毫秒，可留空）" htmlFor="workload-threshold">
          <Input
            id="workload-threshold"
            type="number"
            min="0"
            step="1"
            value={threshold}
            onChange={(event) => setThreshold(event.target.value)}
          />
          {thresholdError && (
            <p role="alert" className="text-xs text-destructive">
              {thresholdError}
            </p>
          )}
        </FormRow>
        <FormRow label="排序统计" htmlFor="workload-ranking">
          <Select
            value={ranking}
            onValueChange={(value) => setRanking(value as WorkloadInput["ranking"])}
          >
            <SelectTrigger id="workload-ranking">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="sum">总耗时</SelectItem>
              <SelectItem value="mean">平均耗时</SelectItem>
              <SelectItem value="max">最大耗时</SelectItem>
            </SelectContent>
          </Select>
        </FormRow>
      </div>
      <Button onClick={onSubmit} disabled={pending || !startTime || !endTime}>
        {pending ? "分析中…" : "开始分析"}
      </Button>
    </section>
  );
}

function ReportSection({
  title,
  items,
  empty,
}: {
  title: string;
  items: unknown[];
  empty: string;
}) {
  return (
    <section className="min-w-0 space-y-2 rounded-md border border-border p-3">
      <h3 className="text-sm font-semibold">{title}</h3>
      {items.length === 0 ? (
        <p className="text-sm text-muted-foreground">{empty}</p>
      ) : (
        <div className="space-y-2">
          {items.map((item, index) => (
            <pre
              key={index}
              className="overflow-x-auto rounded-md bg-muted/60 p-3 text-xs leading-relaxed"
            >
              {jsonText(item)}
            </pre>
          ))}
        </div>
      )}
    </section>
  );
}
