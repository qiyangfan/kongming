import { describe, expect, it } from "vitest";

import { formatDateTime, formatSessionDateTime } from "@kongming/api-client/datetime";

describe("统一时间格式", () => {
  it("完整时间不受浏览器地区格式影响", () => {
    const date = new Date(2026, 11, 28, 9, 5, 7);
    expect(formatDateTime(date)).toBe("2026-12-28 09:05");
    expect(formatDateTime(date, { seconds: true })).toBe("2026-12-28 09:05:07");
  });

  it("按时间偏移解析 RFC 3339 字符串", () => {
    const value = "2026-12-28T09:05:07+02:00";
    expect(formatDateTime(value, { seconds: true })).toBe(
      formatDateTime(new Date(value), { seconds: true }),
    );
  });

  it("会话侧栏保留当天时间和较早日期两种紧凑显示", () => {
    const today = new Date(2026, 11, 28, 12, 0);
    expect(formatSessionDateTime(new Date(2026, 11, 28, 9, 5), today)).toBe("09:05");
    expect(formatSessionDateTime(new Date(2026, 11, 7, 9, 5), today)).toBe("12/7");
  });

  it("空值和无效时间统一显示占位符", () => {
    expect(formatDateTime("invalid")).toBe("—");
    expect(formatSessionDateTime("invalid")).toBe("—");
  });
});
