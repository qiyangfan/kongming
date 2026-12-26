import { Button } from "@kongming/ui/button";
import { cn } from "@kongming/api-client/utils";

/** 统一分页控件；无 total 时只显示页码和导航按钮。 */
export function Pagination({
  page,
  pageCount,
  total,
  onPageChange,
  size = "sm",
  className,
}: {
  page: number;
  pageCount: number;
  total?: number | undefined;
  onPageChange: (page: number) => void;
  /** xs：对话框内紧凑档。 */
  size?: "sm" | "xs";
  className?: string;
}) {
  const navBtnClass =
    size === "xs"
      ? "h-6 px-3"
      : /* sm 档按钮高度与 Button size="sm" 对齐 */
        "h-11 px-5 md:h-8 md:px-3";
  return (
    <div
      className={cn(
        "flex items-center justify-between text-sm text-muted-foreground",
        size === "xs" && "text-xs",
        className,
      )}
    >
      <span className="tabular-nums">
        {total !== undefined ? `共 ${total} 条` : ""}
      </span>
      <div className="flex items-center gap-2">
        <Button
          variant="outline"
          size={size}
          className={navBtnClass}
          disabled={page <= 1}
          onClick={() => onPageChange(page - 1)}
        >
          上一页
        </Button>
        <span className="tabular-nums">
          {page} / {pageCount}
        </span>
        <Button
          variant="outline"
          size={size}
          className={navBtnClass}
          disabled={page >= pageCount}
          onClick={() => onPageChange(page + 1)}
        >
          下一页
        </Button>
      </div>
    </div>
  );
}
