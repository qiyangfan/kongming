/** 把误以 JSON 返回的下载错误转换成普通错误,避免浏览器下载错误正文。 */
export async function throwIfJsonError(resp: Response): Promise<void> {
  if (resp.headers.get("content-type")?.includes("application/json")) {
    const body: unknown = await resp.json();
    const detail =
      body && typeof body === "object" && "detail" in body
        ? String(body.detail)
        : "导出失败";
    throw new Error(detail);
  }
}
