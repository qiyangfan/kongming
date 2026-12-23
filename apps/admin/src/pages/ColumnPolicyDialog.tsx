import { useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@kongming/ui/alert-dialog";
import { Badge } from "@kongming/ui/badge";
import { Button } from "@kongming/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@kongming/ui/dialog";
import { EmptyState } from "@kongming/ui/empty-state";
import { ErrorAlert } from "@kongming/ui/error-alert";
import { Input } from "@kongming/ui/input";
import {
  columnPolicyApi,
  type ColumnPolicyRule,
  type ColumnPolicyTag,
} from "@kongming/api-client/column-policy-api";

import { ColumnRuleEditor, Field } from "./column-rule-editor";

type PolicyDatasource = {
  datasource_key: string;
  tenant_id: string;
  name: string;
  tenant_name: string;
};
type DeleteTarget = { id: string; kind: "tag" | "rule" };

export function ColumnPolicyDialog({
  datasource,
  onClose,
}: {
  datasource: PolicyDatasource | null;
  onClose: () => void;
}) {
  const tenantId = datasource?.tenant_id ?? "";
  const datasourceKey = datasource?.datasource_key ?? "";
  const queryClient = useQueryClient();
  const queryKey = ["admin", "column-policy", datasourceKey, tenantId];
  const tags = useQuery({
    queryKey: [...queryKey, "tags"],
    queryFn: () => columnPolicyApi.tags(datasourceKey, tenantId),
    enabled: datasource !== null,
  });
  const rules = useQuery({
    queryKey: [...queryKey, "rules"],
    queryFn: () => columnPolicyApi.rules(datasourceKey, tenantId),
    enabled: datasource !== null,
  });
  const [deleting, setDeleting] = useState<DeleteTarget | null>(null);
  const [error, setError] = useState("");
  const refresh = () => queryClient.invalidateQueries({ queryKey });
  const remove = useMutation({
    mutationFn: (target: DeleteTarget) =>
      target.kind === "tag"
        ? columnPolicyApi.deleteTag(datasourceKey, target.id, tenantId)
        : columnPolicyApi.deleteRule(datasourceKey, target.id, tenantId),
    onSuccess: async () => {
      setDeleting(null);
      setError("");
      await refresh();
    },
    onError: (e: Error) => setError(e.message),
  });
  return (
    <>
      <Dialog open={datasource !== null} onOpenChange={(open) => !open && onClose()}>
        <DialogContent className="overflow-y-auto sm:max-w-3xl">
          <DialogHeader>
            <DialogTitle>列标签与规则</DialogTitle>
            <DialogDescription>
              {datasource?.name}（{datasourceKey}，{datasource?.tenant_name}）
            </DialogDescription>
          </DialogHeader>
          {error && <ErrorAlert text={error} />}
          <TagSection
            datasourceKey={datasourceKey}
            tenantId={tenantId}
            tags={tags.data ?? []}
            loading={tags.isPending}
            loadError={tags.isError ? tags.error.message : ""}
            busy={remove.isPending}
            onDelete={(id) => setDeleting({ id, kind: "tag" })}
            onSaved={refresh}
            onError={(message) => setError(message ? `标签操作失败：${message}` : "")}
          />
          <RuleSection
            datasourceKey={datasourceKey}
            tenantId={tenantId}
            rules={rules.data ?? []}
            loading={rules.isPending}
            loadError={rules.isError ? rules.error.message : ""}
            busy={remove.isPending}
            onDelete={(id) => setDeleting({ id, kind: "rule" })}
            onSaved={refresh}
            onError={(message) => setError(message ? `规则操作失败：${message}` : "")}
          />
        </DialogContent>
      </Dialog>
      <AlertDialog
        open={deleting !== null}
        onOpenChange={(open) => !open && !remove.isPending && setDeleting(null)}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>删除这条配置？</AlertDialogTitle>
            <AlertDialogDescription>
              删除后会立即影响后续 SQL 执行，且无法恢复。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>取消</AlertDialogCancel>
            <Button
              variant="destructive"
              disabled={remove.isPending}
              onClick={() => deleting && remove.mutate(deleting)}
            >
              确认删除
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}

function TagSection({
  datasourceKey,
  tenantId,
  tags,
  loading,
  loadError,
  busy,
  onDelete,
  onSaved,
  onError,
}: {
  datasourceKey: string;
  tenantId: string;
  tags: ColumnPolicyTag[];
  loading: boolean;
  loadError: string;
  busy: boolean;
  onDelete: (id: string) => void;
  onSaved: () => Promise<unknown>;
  onError: (message: string) => void;
}) {
  const [schemaName, setSchemaName] = useState("");
  const [tableName, setTableName] = useState("");
  const [columnName, setColumnName] = useState("");
  const [tagNames, setTagNames] = useState("");
  const save = useMutation({
    mutationFn: () =>
      columnPolicyApi.saveTag(datasourceKey, {
        tenant_id: tenantId,
        schema_name: schemaName,
        table_name: tableName,
        column_name: columnName,
        tags: tagNames
          .split(",")
          .map((tag) => tag.trim())
          .filter(Boolean),
      }),
    onSuccess: async () => {
      setTagNames("");
      onError("");
      await onSaved();
    },
    onError: (e: Error) => onError(e.message),
  });
  let tagContent: ReactNode = null;
  if (loading) {
    tagContent = (
      <p role="status" className="text-sm text-muted-foreground">
        正在加载列标签…
      </p>
    );
  } else if (!loadError && tags.length === 0) {
    tagContent = <EmptyState>暂无列标签。</EmptyState>;
  } else if (!loadError) {
    tagContent = tags.map((item) => (
      <PolicyRow
        key={String(item.id)}
        title={`${String(item.schema_name)}.${String(item.table_name)}.${String(item.column_name)}`}
        detail={Array.isArray(item.tags) ? item.tags.map(String).join("、") : ""}
        onDelete={() => onDelete(String(item.id))}
        disabled={busy}
      />
    ));
  }
  return (
    <section className="space-y-3">
      <h3 className="font-medium">列标签</h3>
      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="Schema">
          <Input value={schemaName} onChange={(e) => setSchemaName(e.target.value)} />
        </Field>
        <Field label="表">
          <Input value={tableName} onChange={(e) => setTableName(e.target.value)} />
        </Field>
        <Field label="列">
          <Input value={columnName} onChange={(e) => setColumnName(e.target.value)} />
        </Field>
      </div>
      <Field label="标签（逗号分隔）">
        <Input
          value={tagNames}
          onChange={(e) => setTagNames(e.target.value)}
          placeholder="personal, sensitive"
        />
      </Field>
      <Button
        disabled={
          busy || save.isPending || !schemaName || !tableName || !columnName || !tagNames.trim()
        }
        onClick={() => save.mutate()}
      >
        保存标签
      </Button>
      {loadError && <ErrorAlert text={`标签加载失败：${loadError}`} />}
      {tagContent}
    </section>
  );
}

function RuleSection({
  datasourceKey,
  tenantId,
  rules,
  loading,
  loadError,
  busy,
  onDelete,
  onSaved,
  onError,
}: {
  datasourceKey: string;
  tenantId: string;
  rules: ColumnPolicyRule[];
  loading: boolean;
  loadError: string;
  busy: boolean;
  onDelete: (id: string) => void;
  onSaved: () => Promise<unknown>;
  onError: (message: string) => void;
}) {
  const [ruleName, setRuleName] = useState("");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [ruleJson, setRuleJson] = useState(
    '{"select":{"kind":"column_pattern","pattern":"*"},"action":{"kind":"deny"}}',
  );
  const [maxComplexity, setMaxComplexity] = useState("");
  const [maxInValues, setMaxInValues] = useState("");
  const save = useMutation({
    mutationFn: async ({
      id,
      name,
      ruleDoc,
      complexityLimit,
      inLimit,
    }: {
      id: string | null;
      name: string;
      ruleDoc: Record<string, unknown>;
      complexityLimit: number | null;
      inLimit: number | null;
    }) => {
      const body = {
        tenant_id: tenantId,
        name,
        rule_doc: ruleDoc,
        max_complexity: complexityLimit,
        max_in_values: inLimit,
      };
      if (id) await columnPolicyApi.updateRule(datasourceKey, id, body);
      else await columnPolicyApi.saveRule(datasourceKey, body);
    },
    onSuccess: async () => {
      setEditingId(null);
      setRuleName("");
      setRuleJson('{"select":{"kind":"column_pattern","pattern":"*"},"action":{"kind":"deny"}}');
      setMaxComplexity("");
      setMaxInValues("");
      onError("");
      await onSaved();
    },
    onError: (e: Error) => onError(e.message),
  });
  const statusChange = useMutation({
    mutationFn: ({ id, status }: { id: string; status: "ACTIVE" | "DISABLED" }) =>
      columnPolicyApi.setRuleStatus(datasourceKey, id, { tenant_id: tenantId, status }),
    onSuccess: async () => {
      onError("");
      await onSaved();
    },
    onError: (e: Error) => onError(e.message),
  });
  let ruleContent: ReactNode = null;
  if (loading) {
    ruleContent = (
      <p role="status" className="text-sm text-muted-foreground">
        正在加载列规则…
      </p>
    );
  } else if (!loadError && rules.length === 0) {
    ruleContent = <EmptyState>暂无列规则。</EmptyState>;
  } else if (!loadError) {
    ruleContent = rules.map((item) => (
      <RuleRow
        key={String(item.id)}
        item={item}
        busy={busy || statusChange.isPending}
        onEdit={(id, item) => {
          setEditingId(id);
          setRuleName(String(item.name));
          setRuleJson(JSON.stringify(item.rule_doc, null, 2));
          setMaxComplexity(item.max_complexity === null ? "" : String(item.max_complexity));
          setMaxInValues(item.max_in_values === null ? "" : String(item.max_in_values));
        }}
        onStatus={(id, status) => statusChange.mutateAsync({ id, status })}
        onDelete={onDelete}
      />
    ));
  }
  const addRule = () => {
    try {
      const ruleDoc: unknown = JSON.parse(ruleJson);
      if (ruleDoc === null || Array.isArray(ruleDoc) || typeof ruleDoc !== "object")
        throw new Error("invalid");
      save.mutate({
        id: editingId,
        name: ruleName,
        ruleDoc: ruleDoc as Record<string, unknown>,
        complexityLimit: maxComplexity.trim() ? Number(maxComplexity) : null,
        inLimit: maxInValues.trim() ? Number(maxInValues) : null,
      });
    } catch {
      onError("规则 JSON 格式无效。");
    }
  };
  return (
    <section className="space-y-3 border-t border-border pt-4">
      <h3 className="font-medium">列规则</h3>
      <ColumnRuleEditor
        name={ruleName}
        setName={setRuleName}
        json={ruleJson}
        setJson={setRuleJson}
        complexity={maxComplexity}
        setComplexity={setMaxComplexity}
        inLimit={maxInValues}
        setInLimit={setMaxInValues}
        editing={editingId !== null}
        pending={busy || save.isPending}
        onSave={addRule}
        onCancel={() => {
          setEditingId(null);
          setRuleName("");
          setRuleJson(
            '{"select":{"kind":"column_pattern","pattern":"*"},"action":{"kind":"deny"}}',
          );
          setMaxComplexity("");
          setMaxInValues("");
        }}
      />
      {loadError && <ErrorAlert text={`规则加载失败：${loadError}`} />}
      {ruleContent}
    </section>
  );
}

function RuleRow({
  item,
  busy,
  onEdit,
  onStatus,
  onDelete,
}: {
  item: ColumnPolicyRule;
  busy: boolean;
  onEdit: (id: string, item: ColumnPolicyRule) => void;
  onStatus: (id: string, status: "ACTIVE" | "DISABLED") => Promise<void>;
  onDelete: (id: string) => void;
}) {
  const id = String(item.id);
  const active = item.status === "ACTIVE";
  const [pending, setPending] = useState(false);
  const toggle = async () => {
    setPending(true);
    try {
      await onStatus(id, active ? "DISABLED" : "ACTIVE");
    } finally {
      setPending(false);
    }
  };
  return (
    <PolicyRow
      title={String(item.name)}
      detail={JSON.stringify(item.rule_doc)}
      badge={active ? "已启用" : "已停用"}
      onEdit={() => onEdit(id, item)}
      onToggle={toggle}
      onDelete={() => onDelete(id)}
      disabled={busy || pending}
    />
  );
}

function PolicyRow({
  title,
  detail,
  badge,
  onEdit,
  onToggle,
  onDelete,
  disabled,
}: {
  title: string;
  detail: string;
  badge?: string;
  onEdit?: () => void;
  onToggle?: () => Promise<void>;
  onDelete: () => void;
  disabled: boolean;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border p-2 text-sm">
      <div className="min-w-0">
        <p className="break-all font-medium">{title}</p>
        <p className="break-all text-xs text-muted-foreground">{detail}</p>
      </div>
      <div className="flex items-center gap-2">
        {badge && <Badge variant="outline">{badge}</Badge>}
        {onEdit && (
          <Button size="sm" variant="outline" disabled={disabled} onClick={onEdit}>
            编辑
          </Button>
        )}
        {onToggle && (
          <Button
            size="sm"
            variant="outline"
            disabled={disabled}
            onClick={() => {
              onToggle().catch(() => undefined);
            }}
          >
            {badge === "已启用" ? "停用" : "启用"}
          </Button>
        )}
        <Button size="sm" variant="destructive" disabled={disabled} onClick={onDelete}>
          删除
        </Button>
      </div>
    </div>
  );
}
