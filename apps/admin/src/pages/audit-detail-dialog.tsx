/* 审计行详情对话框:SQL 原文与引擎解释/审核结果,或操作日志原始 JSON。 */

import { useQuery } from "@tanstack/react-query";

import { sqlAdvisory, sqlInterpretation } from "@kongming/api-client/audit-api";
import { Button } from "@kongming/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@kongming/ui/dialog";
import { EmptyState } from "@kongming/ui/empty-state";
import { ErrorAlert } from "@kongming/ui/error-alert";
import { StatusBadge } from "@kongming/ui/status-badge";

import { VERDICT_META, type OperItem, type SqlItem } from "./audit-tables";

export type AuditDetail = { kind: "sql"; item: SqlItem } | { kind: "oper"; item: OperItem } | null;

function objectValue(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function displayText(value: unknown): string {
  return typeof value === "string" || typeof value === "number" ? String(value) : "—";
}

function ValueBlock({ title, value }: { title: string; value: unknown }) {
  if (
    value === undefined ||
    value === null ||
    value === "" ||
    (Array.isArray(value) && !value.length)
  ) {
    return <EmptyState>{title}暂无内容</EmptyState>;
  }
  return (
    <section className="space-y-1 rounded-md border border-border p-3">
      <h4 className="text-sm font-medium">{title}</h4>
      <pre className="overflow-x-auto rounded-md bg-muted/60 p-3 text-xs leading-relaxed">
        {typeof value === "string" ? value : JSON.stringify(value, null, 2)}
      </pre>
    </section>
  );
}

function SqlReports({ auditId }: { auditId: string }) {
  const interpretation = useQuery({
    queryKey: ["audit-interpretation", auditId],
    queryFn: () => sqlInterpretation(auditId),
  });
  const advisory = useQuery({
    queryKey: ["audit-advisory", auditId],
    queryFn: () => sqlAdvisory(auditId),
  });
  const interpreted = objectValue(interpretation.data);
  const reviewed = objectValue(advisory.data);
  const advisories = Array.isArray(reviewed?.advisories) ? reviewed.advisories : [];
  const skipped = Array.isArray(reviewed?.skipped_rules) ? reviewed.skipped_rules : [];
  const groups = [
    { level: "error", label: "严重" },
    { level: "warning", label: "警告" },
    { level: "hint", label: "提示" },
  ].map(({ level, label }) => ({
    label,
    items: advisories.filter((item) => objectValue(item)?.level === level),
  }));
  const ungrouped = advisories.filter(
    (item) => !["error", "warning", "hint"].includes(displayText(objectValue(item)?.level)),
  );

  return (
    <div className="space-y-3 border-t border-border pt-3">
      <h3 className="text-sm font-semibold">SQL 解释</h3>
      {interpretation.isPending && (
        <p role="status" className="text-sm text-muted-foreground">
          正在加载 SQL 解释…
        </p>
      )}
      {interpretation.isError && (
        <div className="space-y-2">
          <ErrorAlert text="SQL 解释加载失败。" />
          <Button size="sm" variant="outline" onClick={() => void interpretation.refetch()}>
            重试解释
          </Button>
        </div>
      )}
      {interpreted && (
        <div className="grid gap-2 md:grid-cols-2">
          <ValueBlock
            title="当前规则下的解释结论"
            value={{
              verdict: interpreted.verdict,
              code: interpreted.code,
              reason: interpreted.reason,
            }}
          />
          <ValueBlock title="安全检查" value={interpreted.findings} />
          <ValueBlock title="语义检查" value={interpreted.semantic} />
          <ValueBlock title="画像" value={interpreted.profile_summary} />
          <ValueBlock title="血缘" value={interpreted.lineage_mermaid} />
          <ValueBlock title="未解析引用" value={interpreted.unresolved} />
        </div>
      )}
      <h3 className="pt-2 text-sm font-semibold">审核发现</h3>
      {advisory.isPending && (
        <p role="status" className="text-sm text-muted-foreground">
          正在加载审核发现…
        </p>
      )}
      {advisory.isError && (
        <div className="space-y-2">
          <ErrorAlert text="审核发现加载失败。" />
          <Button size="sm" variant="outline" onClick={() => void advisory.refetch()}>
            重试审核
          </Button>
        </div>
      )}
      {reviewed && (
        <div className="space-y-2">
          {groups.every((group) => group.items.length === 0) && ungrouped.length === 0 ? (
            <EmptyState>暂无审核发现</EmptyState>
          ) : (
            <div className="space-y-3">
              {groups.map(
                (group) =>
                  group.items.length > 0 && (
                    <section key={group.label} className="space-y-2">
                      <h4 className="text-sm font-medium">{group.label}</h4>
                      {group.items.map((item, index) => {
                        const finding = objectValue(item);
                        return (
                          <article
                            key={`${group.label}-${index}`}
                            className="space-y-1 rounded-md border border-border p-3 text-sm"
                          >
                            <p className="font-medium">{displayText(finding?.rule)}</p>
                            <p>{displayText(finding?.message)}</p>
                            {finding?.location !== undefined && (
                              <ValueBlock title="位置" value={finding.location} />
                            )}
                            {finding?.suggestion !== undefined && (
                              <ValueBlock title="建议" value={finding.suggestion} />
                            )}
                          </article>
                        );
                      })}
                    </section>
                  ),
              )}
              {ungrouped.length > 0 && <ValueBlock title="其他级别" value={ungrouped} />}
            </div>
          )}
          {skipped.length > 0 && <ValueBlock title="未检查规则" value={skipped} />}
        </div>
      )}
    </div>
  );
}

/** SQL 详情:原文、执行判定原因、链路 ID 与按需加载的引擎报告。 */
function SqlDetail({ item }: { item: SqlItem }) {
  return (
    <div className="space-y-3">
      <pre className="overflow-x-auto rounded-md bg-muted/60 p-3 text-xs leading-relaxed">
        {item.sql_text}
      </pre>
      <div className="space-y-1 rounded-md border border-border p-3">
        <h3 className="text-sm font-medium">执行时判定</h3>
        <StatusBadge meta={VERDICT_META} value={item.verdict} />
        {item.block_reason && (
          <p className="text-xs text-muted-foreground">判定原因:{item.block_reason}</p>
        )}
      </div>
      <p
        className="mt-1 max-w-full truncate font-mono text-xs text-muted-foreground"
        title={item.trace_id ?? undefined}
      >
        链路 ID:{item.trace_id ?? "—"}
      </p>
      <SqlReports auditId={item.id} />
    </div>
  );
}

/** 操作详情:管理排查场景需要原始 JSON。 */
function OperDetail({ item }: { item: OperItem }) {
  return (
    <div>
      <p className="mb-1 text-xs font-medium text-muted-foreground">原始数据(JSON)</p>
      <pre className="overflow-x-auto rounded-md bg-muted/60 p-3 text-xs leading-relaxed">
        {JSON.stringify(item.detail ?? {}, null, 2)}
      </pre>
    </div>
  );
}

/** 行详情对话框(DataView 不承载行内展开内容)。 */
export function AuditDetailDialog({
  detail,
  onClose,
}: {
  detail: AuditDetail;
  onClose: () => void;
}) {
  return (
    <Dialog open={detail !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent aria-describedby={undefined} className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{detail?.kind === "sql" ? "SQL 详情" : "操作详情"}</DialogTitle>
        </DialogHeader>
        {detail?.kind === "sql" && <SqlDetail item={detail.item} />}
        {detail?.kind === "oper" && <OperDetail item={detail.item} />}
      </DialogContent>
    </Dialog>
  );
}
