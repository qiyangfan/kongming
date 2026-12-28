/** 日期工具(共享单源) */

/**
 * 结束日期 → 排他上界(次日零点)。后端 `created_at < :end` 为排他语义,
 * 直接取当日零点会把结束日全天排除(off-by-one)。
 */
export function startInclusive(date: string): string {
  const [year = 0, month = 1, day = 1] = date.split("-").map(Number);
  return new Date(year, month - 1, day).toISOString();
}

export function endExclusive(date: string): string {
  const [year = 0, month = 1, day = 1] = date.split("-").map(Number);
  return new Date(year, month - 1, day + 1).toISOString();
}
