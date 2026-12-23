// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

const { get, post, put, del } = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  del: vi.fn(),
}));

vi.mock("@kongming/api-client/api", () => ({ api: { get, post, put, delete: del } }));

import { ColumnPolicyDialog } from "@/pages/ColumnPolicyDialog";
import { ColumnRuleEditor } from "@/pages/column-rule-editor";
import { AuditDetailDialog } from "@/pages/audit-detail-dialog";
import { DatasourcesTable } from "@/pages/datasources-table";
import WorkloadPage from "@/pages/WorkloadPage";
import type { SqlItem } from "@/pages/audit-tables";

function withQueryClient(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

function pendingRequest() {
  return new Promise<never>(() => undefined);
}

const datasource = {
  datasource_key: "default",
  tenant_id: "tenant-id",
  name: "默认数据源",
  tenant_name: "租户",
};

const auditItem: SqlItem = {
  id: "audit-id",
  trace_id: "trace-id",
  user_id: null,
  user_nickname: null,
  user_username: null,
  tenant_id: "tenant-id",
  tenant_key: "tenant",
  datasource_key: "default",
  question: null,
  sql_text: "SELECT 1",
  verdict: "PASS",
  block_reason: null,
  row_count: 1,
  duration_ms: 1,
  created_at: "2026-12-22T00:00:00Z",
};

afterEach(() => {
  vi.clearAllMocks();
});

describe("新增管理页面的加载与表单可访问性", () => {
  it("列规则编辑器为每个输入提供可访问名称", () => {
    render(
      <ColumnRuleEditor
        name=""
        setName={vi.fn()}
        json="{}"
        setJson={vi.fn()}
        complexity=""
        setComplexity={vi.fn()}
        inLimit=""
        setInLimit={vi.fn()}
        editing={false}
        pending={false}
        onSave={vi.fn()}
        onCancel={vi.fn()}
      />,
    );

    expect(screen.getByRole("textbox", { name: "规则名称" })).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "引擎规则 JSON" })).toBeInTheDocument();
    const complexity = screen.getByRole("spinbutton", { name: "SQL 复杂度上限（可留空）" });
    const inLimit = screen.getByRole("spinbutton", { name: "IN 列表上限（可留空）" });
    expect(complexity).toHaveAttribute("max", "2147483647");
    expect(inLimit).toHaveAttribute("max", "2147483647");
  });

  it("列标签与规则加载时显示进度，不显示空清单", () => {
    get.mockReturnValue(pendingRequest());
    withQueryClient(<ColumnPolicyDialog datasource={datasource} onClose={vi.fn()} />);

    const statuses = screen.getAllByRole("status");
    expect(statuses).toHaveLength(2);
    expect(statuses[0]).toHaveTextContent("正在加载列标签…");
    expect(statuses[1]).toHaveTextContent("正在加载列规则…");
    expect(screen.queryByText("暂无列标签。")).not.toBeInTheDocument();
    expect(screen.queryByText("暂无列规则。")).not.toBeInTheDocument();
  });

  it("列标签加载失败时不显示空清单", async () => {
    get.mockRejectedValue(new Error("offline"));
    withQueryClient(<ColumnPolicyDialog datasource={datasource} onClose={vi.fn()} />);

    expect(await screen.findByText("标签加载失败：offline")).toBeInTheDocument();
    expect(await screen.findByText("规则加载失败：offline")).toBeInTheDocument();
    expect(screen.queryByText("暂无列标签。")).not.toBeInTheDocument();
    expect(screen.queryByText("暂无列规则。")).not.toBeInTheDocument();
  });

  it("清除已恢复的列标签保存错误", async () => {
    get.mockResolvedValue([]);
    put.mockRejectedValueOnce(new Error("write failed")).mockResolvedValueOnce(undefined);
    withQueryClient(<ColumnPolicyDialog datasource={datasource} onClose={vi.fn()} />);

    fireEvent.change(screen.getByRole("textbox", { name: "Schema" }), {
      target: { value: "tenant_default" },
    });
    fireEvent.change(screen.getByRole("textbox", { name: "表" }), {
      target: { value: "users" },
    });
    fireEvent.change(screen.getByRole("textbox", { name: "列" }), {
      target: { value: "email" },
    });
    fireEvent.change(screen.getByRole("textbox", { name: "标签（逗号分隔）" }), {
      target: { value: "pii" },
    });
    const save = screen.getByRole("button", { name: "保存标签" });
    fireEvent.click(save);
    await screen.findByText("标签操作失败：write failed");
    fireEvent.click(save);
    await waitFor(() =>
      expect(screen.queryByText("标签操作失败：write failed")).not.toBeInTheDocument(),
    );
  });
});

describe("负载分析页面", () => {
  it("负载分析表单使用标准字段标签", () => {
    get.mockResolvedValue([]);
    withQueryClient(<WorkloadPage />);

    for (const label of [
      "租户",
      "数据源",
      "开始时间",
      "结束时间",
      "耗时阈值（毫秒，可留空）",
      "排序统计",
    ]) {
      expect(screen.getByText(label).tagName).toBe("LABEL");
    }
  });

  it("拒绝非整数的负载耗时阈值", async () => {
    get.mockResolvedValue([]);
    post.mockResolvedValue({});
    withQueryClient(<WorkloadPage />);

    fireEvent.change(screen.getByLabelText("开始时间"), {
      target: { value: "2026-12-22T10:00" },
    });
    fireEvent.change(screen.getByLabelText("结束时间"), {
      target: { value: "2026-12-22T11:00" },
    });
    fireEvent.change(screen.getByLabelText("耗时阈值（毫秒，可留空）"), {
      target: { value: "1.5" },
    });
    fireEvent.click(screen.getByRole("button", { name: "开始分析" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "耗时阈值必须是非负整数，你也可以留空。",
    );
    expect(post).not.toHaveBeenCalled();
  });

  it("将负载复核状态显示为性能复核", async () => {
    get.mockResolvedValue([]);
    post.mockResolvedValue({
      status: "BLOCKED",
      record_count: 1,
      completeness: [],
      findings: [],
      ranking: [],
      skipped: [],
    });
    withQueryClient(<WorkloadPage />);

    fireEvent.change(screen.getByLabelText("开始时间"), {
      target: { value: "2026-12-22T10:00" },
    });
    fireEvent.change(screen.getByLabelText("结束时间"), {
      target: { value: "2026-12-22T11:00" },
    });
    fireEvent.click(screen.getByRole("button", { name: "开始分析" }));

    expect(await screen.findByText("需性能复核")).toBeInTheDocument();
    expect(screen.queryByText("BLOCKED")).not.toBeInTheDocument();
  });
});

describe("审计和数据源页面", () => {
  it("停用数据源不能打开列规则管理", () => {
    const onPolicies = vi.fn();
    render(
      <DatasourcesTable
        rows={[
          {
            id: "datasource-id",
            datasource_key: "disabled_source",
            name: "停用数据源",
            tenant_id: "tenant-id",
            tenant_key: "tenant",
            tenant_name: "租户",
            host: "localhost",
            port: 5432,
            database: "test",
            username: "readonly",
            default_schema: "public",
            readonly: true,
            status: "DISABLED",
            created_at: "2026-12-22T00:00:00Z",
          },
        ]}
        isPending={false}
        togglePending={false}
        toggleId={null}
        toggleError=""
        onToggle={vi.fn()}
        onEdit={vi.fn()}
        onPolicies={onPolicies}
        onDelete={vi.fn()}
      />,
    );

    const action = screen.getByRole("button", { name: /列标签与规则/ });
    expect(action).toBeDisabled();
    fireEvent.click(action);
    expect(onPolicies).not.toHaveBeenCalled();
  });

  it("审计详情的错误状态把 reason 标为判定原因", () => {
    get.mockReturnValue(pendingRequest());
    withQueryClient(
      <AuditDetailDialog
        detail={{
          kind: "sql",
          item: { ...auditItem, verdict: "ERROR", block_reason: "LIANNU_ENGINE_UNAVAILABLE" },
        }}
        onClose={vi.fn()}
      />,
    );

    const reason = Array.from(screen.getByRole("dialog").querySelectorAll("p")).find((item) =>
      item.textContent?.includes("LIANNU_ENGINE_UNAVAILABLE"),
    );
    expect(reason?.textContent).toBe("判定原因:LIANNU_ENGINE_UNAVAILABLE");
  });

  it("审计详情的解释和审核请求显示加载进度", () => {
    get.mockReturnValue(pendingRequest());
    withQueryClient(
      <AuditDetailDialog detail={{ kind: "sql", item: auditItem }} onClose={vi.fn()} />,
    );

    const statuses = screen.getAllByRole("status");
    expect(statuses).toHaveLength(2);
    expect(statuses[0]).toHaveTextContent("正在加载 SQL 解释…");
    expect(statuses[1]).toHaveTextContent("正在加载审核发现…");
  });
});
