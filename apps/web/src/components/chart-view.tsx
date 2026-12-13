/* 图表引擎通过动态导入按需加载；主题切换重挂渲染器时保留用户选择的图表类型。 */

import { lazy, Suspense, useState } from "react";

import { Skeleton } from "@kongming/ui/skeleton";
import { useTheme } from "@kongming/api-client/theme-store";
import type {
  ChartDatum,
  ChartSpec,
  ChartTune,
  ChartType,
} from "@kongming/api-client/chart-shared";
import { normalizeType } from "@kongming/api-client/chart-shared";

export type { ChartDatum, ChartTune } from "@kongming/api-client/chart-shared";

const ChartViewImpl = lazy(() => import("./chart-view-impl"));

export function ChartView({
  candidates,
  data,
  tune,
  labels,
}: {
  candidates: ChartSpec[];
  data: ChartDatum;
  tune?: ChartTune | undefined;
  /** 呈现层列标签(与 data.columns 等长;缺失回退物理列名)——多度量系列名/调参占位用 */
  labels?: string[] | undefined;
}) {
  const { theme } = useTheme();
  // 首候选类型(零候选回落柱状;渲染前已拦截零候选)
  const first = candidates[0];
  const firstType = first ? normalizeType(first.type) : "bar";
  const fingerprint = candidates
    .map((c) => `${c.type}:${c.x ?? ""}:${c.y.join(",")}:${c.series ?? ""}`)
    .join("|");
  // 回落语义(spec):新结果进入/组件实例复用时重置回后端首候选。
  // 渲染期比对信号元组(首候选类型+绑定指纹),数据变化才重置,无关重渲染
  // (如输入框逐键)不误重置;信号取基元,不依赖外层内联包装对象的引用
  const [signal, setSignal] = useState({ firstType, fingerprint });
  const [activeType, setActiveType] = useState<ChartType>(firstType);
  if (signal.firstType !== firstType || signal.fingerprint !== fingerprint) {
    setSignal({ firstType, fingerprint });
    setActiveType(firstType);
  }

  if (candidates.length === 0) return null; // 零候选:表格即答案
  return (
    <Suspense fallback={<Skeleton className="h-72 w-full" />}>
      <ChartViewImpl
        key={theme}
        activeType={activeType}
        onActiveTypeChange={setActiveType}
        candidates={candidates}
        data={data}
        tune={tune}
        labels={labels}
      />
    </Suspense>
  );
}
