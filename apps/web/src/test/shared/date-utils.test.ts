import { describe, expect, it } from "vitest";

import { endExclusive, startInclusive } from "@kongming/api-client/date-utils";

/* endExclusive off-by-one 锚:结束日当天记录须可见 — 直接取当日零点会把 结束日全天排除;须进到次日零点(后端 created_at < :end 排他语义)。 */
describe("日期边界", () => {
  it("startInclusive 使用本地零点", () => {
    expect(startInclusive("2026-09-12")).toBe(new Date(2026, 8, 12).toISOString());
  });
});

describe("endExclusive", () => {
  it("普通日期进到次日零点(UTC ISO)", () => {
    expect(endExclusive("2026-09-12")).toBe(new Date(2026, 8, 13).toISOString());
  });

  it("跨月日界", () => {
    expect(endExclusive("2026-01-31")).toBe(new Date(2026, 1, 1).toISOString());
    expect(endExclusive("2026-08-31")).toBe(new Date(2026, 8, 1).toISOString());
  });

  it("跨年日界", () => {
    expect(endExclusive("2026-12-31")).toBe(new Date(2027, 0, 1).toISOString());
  });

  it("闰年二月末尾(2028 闰):进到 3 月 1 日", () => {
    expect(endExclusive("2028-02-29")).toBe(new Date(2028, 2, 1).toISOString());
  });
});
