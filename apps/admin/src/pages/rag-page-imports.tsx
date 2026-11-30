/* 知识文档异步导入:候选/页进度/取消/重试;终态停止轮询并刷新文档列表。 */

import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileUp, Loader2 as LoaderIcon, RefreshCw, X } from "lucide-react";

import { Button } from "@kongming/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@kongming/ui/select";
import { StatusBadge, type StatusMeta } from "@kongming/ui/status-badge";
import { api } from "@kongming/api-client/api";
import type { components } from "@kongming/api-client/api-types.gen";

type ImportJob = components["schemas"]["ImportJobOut"];
type ImportCreated = components["schemas"]["ImportCreatedOut"];

const IMPORT_STATUS: StatusMeta = {
  QUEUED: { label: "排队中", variant: "secondary" },
  RUNNING: { label: "处理中", variant: "default" },
  SUCCEEDED: { label: "已入库", variant: "default" },
  FAILED: { label: "失败", variant: "destructive" },
  CANCELLED: { label: "已取消", variant: "outline" },
};

const ACTIVE = new Set(["QUEUED", "RUNNING"]);

function jobSummary(job: ImportJob): string {
  if (job.status === "RUNNING") return `${job.pages_done}/${job.pages_total || "?"} 页`;
  if (job.status === "FAILED") return job.error_message || job.error_code || "处理失败";
  if (job.status === "SUCCEEDED") {
    return job.parser_version
      ? `${job.pages_total} 页 · ${job.parser_version}`
      : `${job.pages_total} 页`;
  }
  return "";
}

function importDisabled(err: unknown): boolean {
  return err instanceof Error && (err as Error & { raw?: string }).raw === "DOC_IMPORT_DISABLED";
}

function ImportJobRow({
  job,
  cancelPending,
  retryPending,
  onCancel,
  onRetry,
}: {
  job: ImportJob;
  cancelPending: boolean;
  retryPending: boolean;
  onCancel: (id: string) => void;
  onRetry: (id: string) => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-2 py-2 text-sm">
      <StatusBadge meta={IMPORT_STATUS} value={job.status} fallbackVariant="outline" />
      <span className="min-w-0 flex-1 truncate">{job.doc_name}</span>
      <span className="text-xs text-muted-foreground">{jobSummary(job)}</span>
      {ACTIVE.has(job.status) && (
        <Button
          size="icon"
          variant="ghost"
          aria-label="取消导入"
          disabled={cancelPending}
          onClick={() => onCancel(job.id)}
        >
          <X className="size-3.5" aria-hidden />
        </Button>
      )}
      {(job.status === "FAILED" || job.status === "CANCELLED") && (
        <Button
          size="icon"
          variant="ghost"
          aria-label="重试导入"
          disabled={retryPending}
          onClick={() => onRetry(job.id)}
        >
          <RefreshCw className="size-3.5" aria-hidden />
        </Button>
      )}
    </div>
  );
}

export function ImportJobsPanel({ datasource }: { datasource: string }) {
  const qc = useQueryClient();
  const fileRef = useRef<HTMLInputElement>(null);
  const seenSuccess = useRef<Set<string>>(new Set());
  const [profile, setProfile] = useState("auto");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const jobs = useQuery({
    queryKey: ["rag-imports", datasource],
    queryFn: () => api.get<ImportJob[]>(`/system/document/imports?datasource_key=${datasource}`),
    refetchInterval: (query) => {
      const data = query.state.data;
      return data?.some((j) => ACTIVE.has(j.status)) ? 2000 : false;
    },
  });
  const disabled = importDisabled(jobs.error);
  useEffect(() => {
    let changed = false;
    for (const job of jobs.data ?? []) {
      if (job.status === "SUCCEEDED" && !seenSuccess.current.has(job.id)) {
        seenSuccess.current.add(job.id);
        changed = true;
      }
    }
    if (changed) void qc.invalidateQueries({ queryKey: ["rag-docs", datasource] });
  }, [jobs.data, datasource, qc]);

  const create = useMutation({
    mutationFn: async (file: File) => {
      const form = new FormData();
      form.append("file", file);
      form.append("datasource_key", datasource);
      form.append("parse_profile", profile);
      return api.postForm<ImportCreated>("/system/document/imports", form);
    },
    onSuccess: () => {
      setErr(null);
      void qc.invalidateQueries({ queryKey: ["rag-imports", datasource] });
    },
    onError: (e) => setErr(e instanceof Error ? e.message : "创建导入失败"),
  });
  const cancel = useMutation({
    mutationFn: (id: string) =>
      api.post(`/system/document/imports/${id}/cancel?datasource_key=${datasource}`, {}),
    onSuccess: () => setErr(null),
    onError: (e) => setErr(e instanceof Error ? e.message : "取消失败"),
    onSettled: () => void qc.invalidateQueries({ queryKey: ["rag-imports", datasource] }),
  });
  const retry = useMutation({
    mutationFn: (id: string) =>
      api.post<ImportCreated>(
        `/system/document/imports/${id}/retry?datasource_key=${datasource}`,
        {},
      ),
    onSuccess: () => setErr(null),
    onError: (e) => setErr(e instanceof Error ? e.message : "重试失败"),
    onSettled: () => void qc.invalidateQueries({ queryKey: ["rag-imports", datasource] }),
  });

  async function pick(file: File) {
    setBusy(true);
    setErr(null);
    try {
      await create.mutateAsync(file);
    } finally {
      setBusy(false);
    }
  }

  if (disabled) return null;

  return (
    <div className="space-y-2 border-t pt-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="flex-1 text-xs text-muted-foreground">
          扫描件/复杂版式走异步导入;数字文本仍可直接上传。
        </span>
        <Select value={profile} onValueChange={setProfile}>
          <SelectTrigger className="w-28" aria-label="解析档">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="auto">auto</SelectItem>
            <SelectItem value="visual">visual</SelectItem>
          </SelectContent>
        </Select>
        <Button
          size="sm"
          variant="outline"
          disabled={busy}
          onClick={() => fileRef.current?.click()}
        >
          {busy ? (
            <LoaderIcon className="animate-spin" aria-hidden />
          ) : (
            <FileUp className="size-3.5" aria-hidden />
          )}
          异步导入
        </Button>
        <input
          ref={fileRef}
          type="file"
          accept=".pdf,.md,.txt,.docx"
          className="hidden"
          onChange={(e) => {
            const f = e.target.files?.[0];
            if (f) void pick(f);
            e.target.value = "";
          }}
        />
      </div>
      {err && (
        <p className="text-xs text-destructive" role="alert">
          {err}
        </p>
      )}
      {jobs.isError && !disabled && (
        <p className="text-xs text-destructive" role="alert">
          {jobs.error instanceof Error ? jobs.error.message : "导入作业加载失败"}
        </p>
      )}
      {(jobs.data?.length ?? 0) === 0 ? (
        <p className="text-xs text-muted-foreground">暂无导入作业。</p>
      ) : (
        <div className="divide-y">
          {jobs.data?.map((job) => (
            <ImportJobRow
              key={job.id}
              job={job}
              cancelPending={cancel.isPending}
              retryPending={retry.isPending}
              onCancel={(id) => cancel.mutate(id)}
              onRetry={(id) => retry.mutate(id)}
            />
          ))}
        </div>
      )}
    </div>
  );
}
