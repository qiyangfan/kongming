import { MoreHorizontal } from "lucide-react";
import * as React from "react";

import { EmptyState } from "@/components/empty-state";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { cn } from "@/lib/utils";

export interface DataListColumn<T> {
  key: string;
  header: React.ReactNode;
  cardHeader?: (row: T) => React.ReactNode;
  render?: (row: T) => React.ReactNode;
  cardPriority?: number;
  numeric?: boolean;
  headClassName?: string;
  cellClassName?: string;
}

export interface DataListAction<T> {
  label: string | ((row: T) => string);
  onSelect: (row: T) => void;
  destructive?: boolean;
  isVisible?: (row: T) => boolean;
  isDisabled?: (row: T) => boolean;
  disabledReason?: string;
}

export interface DataListProps<T> {
  columns: DataListColumn<T>[];
  rows: T[];
  rowKey: (row: T) => string;
  actions?: DataListAction<T>[];
  isLoading?: boolean;
  isEmpty?: boolean;
  loadingText?: string;
  emptyText?: string;
  tableClassName?: string;
}

function displayValue(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "object") return JSON.stringify(value) ?? "";
  if (
    typeof value === "string" ||
    typeof value === "number" ||
    typeof value === "boolean" ||
    typeof value === "bigint"
  ) {
    return String(value);
  }
  return "";
}

function renderCell<T>(column: DataListColumn<T>, row: T): React.ReactElement {
  const value = (row as Record<string, unknown>)[column.key];
  return <>{column.render ? column.render(row) : displayValue(value)}</>;
}

function visibleActions<T>(actions: DataListAction<T>[] | undefined, row: T): DataListAction<T>[] {
  return (actions ?? []).filter((action) => !action.isVisible || action.isVisible(row));
}

function actionLabel<T>(action: DataListAction<T>, row: T): string {
  return typeof action.label === "function" ? action.label(row) : action.label;
}

function DataListTable<T>({
  columns,
  rows,
  rowKey,
  actions,
  isLoading = false,
  isEmpty = false,
  loadingText = "加载中…",
  emptyText = "无匹配数据",
  tableClassName,
}: DataListProps<T>) {
  const hasActions = (actions?.length ?? 0) > 0;
  const colSpan = columns.length + (hasActions ? 1 : 0);

  return (
    <div className="hidden md:block">
      <Table className={tableClassName}>
        <TableHeader>
          <TableRow>
            {columns.map((column) => (
              <TableHead
                key={column.key}
                className={cn(column.headClassName, column.numeric && "text-right")}
              >
                {column.header}
              </TableHead>
            ))}
            {hasActions && <TableHead className="text-right">操作</TableHead>}
          </TableRow>
        </TableHeader>
        <TableBody>
          {isLoading && (
            <TableRow>
              <TableCell colSpan={colSpan} className="p-0">
                <EmptyState>{loadingText}</EmptyState>
              </TableCell>
            </TableRow>
          )}
          {rows.map((row) => {
            const key = rowKey(row);
            return (
              <TableRow key={key} data-row-key={key}>
                {columns.map((column) => (
                  <TableCell
                    key={column.key}
                    className={cn(
                      column.cellClassName,
                      column.numeric && "text-right tabular-nums",
                    )}
                  >
                    {renderCell(column, row)}
                  </TableCell>
                ))}
                {hasActions && (
                  <TableCell className="text-right">
                    <div className="flex justify-end gap-1">
                      {visibleActions(actions, row).map((action, index) => (
                        <Button
                          key={`${key}-${index}`}
                          variant={action.destructive ? "ghost-destructive" : "ghost"}
                          size="sm"
                          disabled={action.isDisabled?.(row)}
                          title={action.isDisabled?.(row) ? action.disabledReason : undefined}
                          onClick={() => action.onSelect(row)}
                        >
                          {actionLabel(action, row)}
                        </Button>
                      ))}
                    </div>
                  </TableCell>
                )}
              </TableRow>
            );
          })}
          {isEmpty && !isLoading && (
            <TableRow>
              <TableCell colSpan={colSpan} className="p-0">
                <EmptyState>{emptyText}</EmptyState>
              </TableCell>
            </TableRow>
          )}
        </TableBody>
      </Table>
    </div>
  );
}

function DataListCards<T>({
  columns,
  rows,
  rowKey,
  actions,
  isLoading = false,
  isEmpty = false,
  loadingText = "加载中…",
  emptyText = "无匹配数据",
}: DataListProps<T>) {
  const cardColumns = columns
    .filter((column) => typeof column.cardPriority === "number")
    .sort((left, right) => (left.cardPriority ?? 0) - (right.cardPriority ?? 0));
  const [titleColumn, ...detailColumns] = cardColumns;

  return (
    <div
      className="space-y-2 md:hidden"
      data-slot="data-list-cards"
      aria-live={isLoading ? "polite" : undefined}
    >
      {isLoading && <EmptyState>{loadingText}</EmptyState>}
      {rows.map((row) => {
        const key = rowKey(row);
        const rowActions = visibleActions(actions, row);

        return (
          <div key={key} className="rounded-lg border border-border bg-card p-3" data-row-key={key}>
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0 flex-1">
                {titleColumn ? renderCell(titleColumn, row) : null}
              </div>
              {rowActions.length > 0 && (
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <Button variant="ghost" size="icon-sm" aria-label="行操作">
                      <MoreHorizontal aria-hidden />
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    {rowActions.map((action, index) => (
                      <DropdownMenuItem
                        key={`${key}-${index}`}
                        variant={action.destructive ? "destructive" : "default"}
                        disabled={action.isDisabled?.(row)}
                        onSelect={() => action.onSelect(row)}
                      >
                        {actionLabel(action, row)}
                      </DropdownMenuItem>
                    ))}
                  </DropdownMenuContent>
                </DropdownMenu>
              )}
            </div>
            {detailColumns.length > 0 && (
              <dl className="mt-2 space-y-2">
                {detailColumns.map((column) => (
                  <div key={column.key} className="space-y-1">
                    <dt className="text-xs text-muted-foreground">
                      {column.cardHeader?.(row) ?? column.header}
                    </dt>
                    <dd
                      className={cn(
                        "min-w-0 break-words text-left text-sm",
                        column.cellClassName,
                        column.numeric && "tabular-nums text-left",
                      )}
                    >
                      {renderCell(column, row)}
                    </dd>
                  </div>
                ))}
              </dl>
            )}
          </div>
        );
      })}
      {isEmpty && !isLoading && <EmptyState>{emptyText}</EmptyState>}
    </div>
  );
}

export function DataList<T>(props: DataListProps<T>) {
  return (
    <>
      <DataListTable {...props} />
      <DataListCards {...props} />
    </>
  );
}
