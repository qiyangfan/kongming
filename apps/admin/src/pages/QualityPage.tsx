/* 展示问答轮次的汇总、趋势、切片和明细；NO_DATA 单独呈现，trace_id 可打开用量时间线。 */

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router";

import { PageHeader } from "@kongming/ui/page-header";
import { useTheme } from "@kongming/api-client/theme-store";
import { api } from "@kongming/api-client/api";
import { useAuth } from "@kongming/api-client/auth-store";
import {
  qualityExportUrl,
  qualityPage,
  qualitySummary,
  type QualityRoundItemOut,
} from "@kongming/api-client/quality-api";
import { downloadCsv, filterParams } from "./quality-page-meta";
import { QualitySummarySection, useDatasourceOptions } from "./quality-page-summary";
import {
  buildRowActions,
  QualityDetailSection,
  type QualityFiltersState,
} from "./quality-page-detail";
import {
  ContextDialog,
  ScoreDetailDialog,
  StageTraceDialog,
  TimelineDialog,
} from "./quality-page-dialogs";

const PAGE_SIZE = 20;

// 导出文件名带本地当日日期,便于按日归档
function exportFilename(): string {
  const d = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  return `问答质量-${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}.csv`;
}

export default function QualityPage() {
  const { theme } = useTheme();
  const navigate = useNavigate();
  const canManageRag = useAuth((s) => Boolean(s.user?.perm_codes.includes("system:rag:manage")));
  const [days, setDays] = useState(30);
  const [status, setStatus] = useState("");
  const [datasourceKey, setDatasourceKey] = useState("");
  const [fallback, setFallback] = useState("");
  const [page, setPage] = useState(1);
  const [timelineTrace, setTimelineTrace] = useState<string | null>(null);
  const [scoreMessageId, setScoreMessageId] = useState<string | null>(null);
  const [contextMessageId, setContextMessageId] = useState<string | null>(null);
  const [stageTraceId, setStageTraceId] = useState<string | null>(null);
  const [copied, setCopied] = useState<string | null>(null);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState(false);

  const filters = { status, datasourceKey, fallback };
  const summary = useQuery({
    queryKey: ["quality", "summary", days],
    queryFn: () => qualitySummary(days),
  });
  const rawList = useQuery({
    queryKey: ["quality", "page", page, status, datasourceKey, fallback],
    queryFn: () => qualityPage({ page, size: PAGE_SIZE, ...filterParams(filters) }),
  });

  // 当前页被清空时钳回最后有效页,避免落在空页(total 为全集口径,与页码无关);
  // 钳制页由补拉查询承载,原始键不随数据变化,避免「键↔total」循环振荡
  const lastPage = rawList.data ? Math.max(1, Math.ceil(rawList.data.total / PAGE_SIZE)) : 1;
  const stepBack =
    !!rawList.data && rawList.data.items.length === 0 && rawList.data.total > 0 && lastPage < page;
  const effectivePage = stepBack ? lastPage : page;
  const fixedList = useQuery({
    queryKey: ["quality", "page", effectivePage, status, datasourceKey, fallback],
    queryFn: () => qualityPage({ page: effectivePage, size: PAGE_SIZE, ...filterParams(filters) }),
    enabled: stepBack,
  });
  const list = stepBack ? fixedList : rawList;

  const dsOptions = useDatasourceOptions(summary);
  const totalPages = Math.max(1, Math.ceil((list.data?.total ?? 0) / PAGE_SIZE));

  const onCopy = (row: QualityRoundItemOut) => {
    void navigator.clipboard
      .writeText(row.question ?? "")
      .then(() => setCopied(row.id))
      .catch(() => setCopied(null));
  };
  const rowActions = buildRowActions({
    onCopy,
    onContext: setContextMessageId,
    onStageTrace: setStageTraceId,
    onRag: () => {
      void navigate("/rag");
    },
    canManageRag,
  });

  async function doExport() {
    setExporting(true);
    setExportError(false);
    try {
      await downloadCsv(qualityExportUrl(filterParams(filters)), exportFilename(), async (url) =>
        (await api.getBlob(url)).blob(),
      );
    } catch {
      setExportError(true);
    } finally {
      setExporting(false);
    }
  }

  // 改任一筛选即回第一页
  const onFilterChange = (key: keyof QualityFiltersState, v: string) => {
    const setters = { status: setStatus, datasourceKey: setDatasourceKey, fallback: setFallback };
    setters[key](v);
    setPage(1);
  };

  return (
    <div className="space-y-4">
      <PageHeader
        title="问答质量"
        description="线上每一轮的四态占比、未覆盖分布与 prompt 版本切片——真实质量,不再靠猜。"
      />

      <QualitySummarySection
        summary={summary}
        theme={theme}
        days={days}
        onDaysChange={setDays}
        exporting={exporting}
        onExport={() => void doExport()}
      />

      <QualityDetailSection
        list={list}
        filters={filters}
        dsOptions={dsOptions}
        onFilterChange={onFilterChange}
        page={effectivePage}
        totalPages={totalPages}
        onPageChange={setPage}
        rowActions={rowActions}
        lowScore={summary.data?.overview.low_score_threshold ?? 60}
        copied={copied}
        exportError={exportError}
        onScore={setScoreMessageId}
        onTimeline={setTimelineTrace}
      />

      <TimelineDialog traceId={timelineTrace} onClose={() => setTimelineTrace(null)} />
      <ScoreDetailDialog messageId={scoreMessageId} onClose={() => setScoreMessageId(null)} />
      <ContextDialog messageId={contextMessageId} onClose={() => setContextMessageId(null)} />
      <StageTraceDialog messageId={stageTraceId} onClose={() => setStageTraceId(null)} />
    </div>
  );
}
