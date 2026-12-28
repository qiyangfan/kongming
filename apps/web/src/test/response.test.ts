import { describe, expect, it } from "vitest";

import { throwIfJsonError } from "@kongming/api-client/response";

describe("下载响应错误检查", () => {
  it("成功状态却返回 JSON 时抛出 detail", async () => {
    const response = new Response(JSON.stringify({ detail: "导出不可用" }), {
      headers: { "content-type": "application/json" },
    });

    await expect(throwIfJsonError(response)).rejects.toThrow("导出不可用");
  });

  it("文件响应保持可继续读取", async () => {
    const response = new Response("report", {
      headers: { "content-type": "text/markdown" },
    });

    await expect(throwIfJsonError(response)).resolves.toBeUndefined();
    await expect(response.text()).resolves.toBe("report");
  });
});
