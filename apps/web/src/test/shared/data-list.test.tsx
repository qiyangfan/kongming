// @vitest-environment jsdom
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { DataList, type DataListAction, type DataListColumn } from "@/components/data-list";

interface Row {
  id: string;
  name: string;
  amount: number;
  status: string;
  internalCode: string;
}

const COLUMNS: DataListColumn<Row>[] = [
  {
    key: "name",
    header: "名称",
    cardPriority: 1,
    render: (row) => <span>账单 {row.name}</span>,
  },
  {
    key: "amount",
    header: "金额",
    numeric: true,
    cardPriority: 2,
    render: (row) => <span>¥{row.amount.toFixed(2)}</span>,
  },
  {
    key: "status",
    header: "状态",
    cardPriority: 3,
  },
  {
    key: "internalCode",
    header: "内部编号",
  },
];

const ROWS: Row[] = [
  {
    id: "bill-1",
    name: "A-1",
    amount: 12.3,
    status: "待处理",
    internalCode: "secret-1",
  },
];

describe("DataList", () => {
  it("桌面和移动视图共用字段、格式化结果与行键", () => {
    const { container } = render(
      <DataList columns={COLUMNS} rows={ROWS} rowKey={(row) => row.id} />,
    );
    const table = screen.getByRole("table");
    const cards = container.querySelector<HTMLElement>('[data-slot="data-list-cards"]');

    expect(cards).not.toBeNull();
    expect(within(table).getByText("账单 A-1")).toBeInTheDocument();
    expect(within(table).getByText("¥12.30")).toBeInTheDocument();
    expect(within(table).getByText("secret-1")).toBeInTheDocument();
    expect(within(cards!).getByText("账单 A-1")).toBeInTheDocument();
    expect(within(cards!).getByText("¥12.30")).toBeInTheDocument();
    expect(within(cards!).queryByText("secret-1")).not.toBeInTheDocument();
    expect(cards?.querySelector('[data-row-key="bill-1"]')).not.toBeNull();
  });

  it("数值列桌面对齐、移动端标签在上且数字等宽", () => {
    const { container } = render(
      <DataList columns={COLUMNS} rows={ROWS} rowKey={(row) => row.id} />,
    );
    const table = screen.getByRole("table");
    const cards = container.querySelector<HTMLElement>('[data-slot="data-list-cards"]');
    const header = within(table).getByRole("columnheader", { name: "金额" });
    const tableValue = within(table).getByText("¥12.30");
    const mobileValue = within(cards!).getByText("¥12.30");
    const tableContainer = table.closest('[data-slot="table-container"]');
    const mobileCard = cards?.querySelector('[data-row-key="bill-1"]');

    expect(header).toHaveClass("text-right");
    expect(tableValue.closest("td")).toHaveClass("text-right", "tabular-nums");
    expect(mobileValue.closest("dd")).toHaveClass("text-left", "tabular-nums");
    expect(within(cards!).getByText("金额").tagName).toBe("DT");
    expect(tableContainer).toHaveClass("overflow-x-auto");
    expect(tableContainer?.parentElement).toHaveClass("hidden", "md:block");
    expect(cards).toHaveClass("md:hidden");
    expect(mobileCard).toHaveClass("border-border", "bg-card");
    expect([...mobileCard!.classList].some((className) => className.startsWith("dark:"))).toBe(
      false,
    );
  });

  it("移动端列标签可按行变化而桌面表头保持固定", () => {
    const rows: Row[] = [
      { ...ROWS[0]!, status: "已支付" },
      { ...ROWS[0]!, id: "bill-2", status: "待支付" },
    ];
    const columns: DataListColumn<Row>[] = [
      ...COLUMNS.slice(0, 1),
      {
        key: "status",
        header: "过期 / 支付时间",
        cardPriority: 2,
        cardHeader: (row) => (row.status === "已支付" ? "支付时间" : "关单截止"),
      },
    ];
    const { container } = render(
      <DataList columns={columns} rows={rows} rowKey={(row) => row.id} />,
    );
    const table = screen.getByRole("table");
    const cards = container.querySelector<HTMLElement>('[data-slot="data-list-cards"]');

    expect(
      within(table).getByRole("columnheader", { name: "过期 / 支付时间" }),
    ).toBeInTheDocument();
    expect(within(cards!).getByText("支付时间").tagName).toBe("DT");
    expect(within(cards!).getByText("关单截止").tagName).toBe("DT");
  });

  it("桌面按钮与移动溢出菜单调用同一行操作", async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    const actions: DataListAction<Row>[] = [
      {
        label: (row: Row) => (row.status === "待处理" ? "处理" : "查看"),
        onSelect,
      },
    ];
    const { container } = render(
      <DataList columns={COLUMNS} rows={ROWS} rowKey={(row) => row.id} actions={actions} />,
    );
    const cards = container.querySelector<HTMLElement>('[data-slot="data-list-cards"]');

    await user.click(within(screen.getByRole("table")).getByRole("button", { name: "处理" }));
    expect(onSelect).toHaveBeenLastCalledWith(ROWS[0]);

    await user.click(within(cards!).getByRole("button", { name: "行操作" }));
    await user.click(await screen.findByRole("menuitem", { name: "处理" }));
    expect(onSelect).toHaveBeenCalledTimes(2);
  });

  it("加载时不显示空态，结束后显示空态文案", () => {
    const { rerender } = render(
      <DataList
        columns={COLUMNS}
        rows={[]}
        rowKey={(row) => row.id}
        isLoading
        isEmpty
        loadingText="正在读取"
        emptyText="没有记录"
      />,
    );

    expect(screen.getAllByText("正在读取").length).toBeGreaterThan(0);
    expect(screen.queryByText("没有记录")).not.toBeInTheDocument();

    rerender(
      <DataList
        columns={COLUMNS}
        rows={[]}
        rowKey={(row) => row.id}
        isEmpty
        loadingText="正在读取"
        emptyText="没有记录"
      />,
    );
    expect(screen.getAllByText("没有记录").length).toBeGreaterThan(0);
  });
});
