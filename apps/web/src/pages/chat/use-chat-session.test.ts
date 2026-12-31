// @vitest-environment jsdom
import { describe, expect, it } from "vitest";

import { retainedClarifyOptionsForContext } from "./use-chat-session";

describe("澄清选项的会话隔离", () => {
  it("离开上下文后再返回时不恢复旧选项", () => {
    const firstContext = {
      contextKey: "session-a",
      byMessageId: { "message-a": ["旧选项"] },
    };

    const afterSwitch = retainedClarifyOptionsForContext(firstContext, "session-b");
    const afterReturn = retainedClarifyOptionsForContext(afterSwitch, "session-a");

    expect(afterSwitch.byMessageId).toEqual({});
    expect(afterReturn.byMessageId).toEqual({});
  });
});
