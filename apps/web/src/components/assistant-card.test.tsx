// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { AssistantCard } from "@/components/assistant-card";
import { toSyntheticMessage } from "@/pages/chat/message-row";
import type { SessionMessageOut } from "@kongming/api-client/api";

const SQL = "SELECT count(*) FROM film";

function renderMessage(
  msg: SessionMessageOut,
  clarifyOptions: string[] = [],
  onAsk?: (question: string) => void,
): void {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <AssistantCard msg={msg} clarifyOptions={clarifyOptions} onAsk={onAsk} />
    </QueryClientProvider>,
  );
}

describe("AssistantCard SQL 回退", () => {
  it("无 sql 产物时仍走只读高亮+编辑卡,不渲染裸 pre", async () => {
    renderMessage({
      id: "m-1",
      role: "assistant",
      status: "OK",
      sql: SQL,
      attachments: [],
    });
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /SQL/ }));
    expect(document.querySelector("code.language-sql")?.textContent).toContain("SELECT count");
    expect(screen.getByRole("button", { name: "编辑" })).toBeTruthy();
  });

  it("澄清选项作为独立按钮触发新一轮提问", async () => {
    const onAsk = vi.fn();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <AssistantCard
          msg={{
            id: "m-clarify",
            role: "assistant",
            status: "NO_DATA",
            summary: "请选择口径",
            attachments: [],
          }}
          clarifyOptions={["按租借时间统计", "按支付时间统计"]}
          onAsk={onAsk}
        />
      </QueryClientProvider>,
    );
    await userEvent.setup().click(screen.getByRole("button", { name: "按支付时间统计" }));
    expect(onAsk).toHaveBeenCalledWith("按支付时间统计");
  });
});

it("澄清标记优先于成功状态并渲染可点选项", () => {
  const summary = "不可以。文档未提及会员积分能否兑换机票。";
  const snapshot = toSyntheticMessage({
    session_id: "s-1",
    success: true,
    verdict: "PASS",
    summary,
    insights: [],
    stats: {},
    columns: [],
    rows: [],
    sql: "",
    chart: { type: "none" },
    chart_candidates: [],
    retry_count: 0,
    error: null,
    fallback_type: "CLARIFY",
    clarify_options: ["按事件时间统计", "按金额时间统计"],
    datasource_key: "default",
    pending_tool_calls: [],
    artifacts: [{ type: "document", content: summary, metadata: {} }],
    attachments: [],
    column_labels: [],
    metric_hits: [],
    related_references: [
      { citation_key: "会员规则-ABCD", source_ref: "会员规则.md §2", doc_name: "会员规则.md" },
    ],
  });
  renderMessage(snapshot, snapshot.clarifyOptions, vi.fn());

  expect(snapshot.clarifyOptions).toEqual(["按事件时间统计", "按金额时间统计"]);
  expect(screen.getByText(summary)).toBeTruthy();
  expect(screen.getByRole("button", { name: "按事件时间统计" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "按金额时间统计" })).toBeTruthy();
});

it("普通回答把相关参考显示为独立的小字", () => {
  const summary = "不可以。文档未提及会员积分能否兑换机票。";
  const snapshot = toSyntheticMessage({
    session_id: "s-1",
    success: true,
    verdict: "PASS",
    summary,
    insights: [],
    stats: {},
    columns: [],
    rows: [],
    sql: "",
    chart: { type: "none" },
    chart_candidates: [],
    retry_count: 0,
    error: null,
    fallback_type: null,
    clarify_options: [],
    datasource_key: "default",
    pending_tool_calls: [],
    artifacts: [{ type: "document", content: summary, metadata: {} }],
    attachments: [],
    column_labels: [],
    metric_hits: [],
    related_references: [
      { citation_key: "会员规则-ABCD", source_ref: "会员规则.md §2", doc_name: "会员规则.md" },
    ],
  });
  renderMessage(snapshot);

  expect(snapshot.clarifyOptions).toEqual([]);
  const reference = screen.getByText("相关参考：会员规则.md §2");
  expect(reference.tagName).toBe("P");
  expect(screen.queryByRole("button", { name: /来源/ })).toBeNull();
});
