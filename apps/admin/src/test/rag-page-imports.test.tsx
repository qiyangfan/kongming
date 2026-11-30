// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { components } from "@kongming/api-client/api-types.gen";

const { get, post, postForm } = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  postForm: vi.fn(),
}));

vi.mock("@kongming/api-client/api", () => ({ api: { get, post, postForm } }));

import { ImportJobsPanel } from "@/pages/rag-page-imports";

type ImportJob = components["schemas"]["ImportJobOut"];

function renderPanel() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ImportJobsPanel datasource="default" />
    </QueryClientProvider>,
  );
}

afterEach(() => vi.clearAllMocks());

describe("知识文档异步导入面板", () => {
  it("开关关闭时不显示新导入入口", async () => {
    const err = new Error("导入未启用") as Error & { raw?: string };
    err.raw = "DOC_IMPORT_DISABLED";
    get.mockRejectedValue(err);
    const { container } = renderPanel();
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(container).toBeEmptyDOMElement());
  });

  it("成功作业显示页数与解析版本", async () => {
    const job: ImportJob = {
      id: "j1",
      doc_name: "a.pdf",
      status: "SUCCEEDED",
      parser_profile: "auto",
      pages_total: 3,
      pages_done: 3,
      error_code: null,
      error_message: null,
      document_id: "d1",
      provider: "agent",
      model: "qwen3.8-flash",
      parser_version: "page-v1",
      created_at: "2026-11-30T00:00:00Z",
      updated_at: "2026-11-30T00:00:00Z",
      finished_at: "2026-11-30T00:00:00Z",
    };
    get.mockResolvedValue([job]);
    renderPanel();
    expect(await screen.findByText("a.pdf")).toBeInTheDocument();
    expect(screen.getByText("3 页 · page-v1")).toBeInTheDocument();
  });
});
