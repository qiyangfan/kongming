// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { SessionMessageOut } from "@kongming/api-client/api";

const { renderAssistantCard } = vi.hoisted(() => ({ renderAssistantCard: vi.fn() }));

vi.mock("@/components/assistant-card", () => ({
  AssistantCard: ({
    msg,
    onAsk,
  }: {
    msg: SessionMessageOut;
    onAsk?: (question: string) => void;
  }) => {
    renderAssistantCard(msg.id);
    return <button onClick={() => onAsk?.("按事件时间统计")}>测试澄清选项</button>;
  },
}));

import { ChatThread } from "./chat-thread";

const MESSAGES: SessionMessageOut[] = [
  {
    id: "message-1",
    role: "ASSISTANT",
    status: "NO_DATA",
    summary: "请选择统计口径",
    attachments: [],
  },
];

function thread(onAsk: (question: string) => void) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={queryClient}>
      <ChatThread
        sessionId="session-1"
        messagesLoading={false}
        messages={MESSAGES}
        suggestions={{ items: [], loading: false }}
        streaming={null}
        finalized={null}
        finalizedMsg={null}
        clarifyOptionsByMessageId={{}}
        pendingConfirm={null}
        stoppedNotice={null}
        askError={null}
        onAsk={onAsk}
        onTraceId={vi.fn()}
        onResult={vi.fn()}
        onError={vi.fn()}
        onAllResolved={vi.fn()}
      />
    </QueryClientProvider>
  );
}

describe("ChatThread 历史消息回调", () => {
  beforeEach(() => {
    renderAssistantCard.mockClear();
  });

  it("父级刷新时不重渲染历史卡片，点击仍调用最新的提问回调", () => {
    const firstAsk = vi.fn();
    const latestAsk = vi.fn();
    const view = render(thread(firstAsk));
    expect(renderAssistantCard).toHaveBeenCalledTimes(1);

    view.rerender(thread(latestAsk));

    expect(renderAssistantCard).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "测试澄清选项" }));
    expect(latestAsk).toHaveBeenCalledWith("按事件时间统计");
    expect(firstAsk).not.toHaveBeenCalled();
  });
});
