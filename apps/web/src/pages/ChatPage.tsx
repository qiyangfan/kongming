/* 对话页展示历史消息、接收流式回答，并在新会话时提供建议问题。sessionId 决定当前会话；请求失败时保留输入草稿。 */

import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowDown, AudioLines } from "lucide-react";
import { useParams } from "react-router";

import { Button } from "@kongming/ui/button";
import { ScrollArea } from "@kongming/ui/scroll-area";
import type { ChatQueryOut } from "@kongming/api-client/api";
import { useAgentMode } from "@kongming/api-client/agent-mode-store";
import { useAuth } from "@kongming/api-client/auth-store";
import { hasPerm } from "@kongming/api-client/nav";
import { useDatasource } from "@kongming/api-client/datasource-store";
import { useTenant } from "@kongming/api-client/tenant-store";

import { ChatThread } from "./chat/chat-thread";
import { useChatAttachments } from "./chat/use-chat-attachments";
import { useChatScroll } from "./chat/use-chat-scroll";
import { useChatSession, useForceBottomOnSessionChange } from "./chat/use-chat-session";
import { useChatStream } from "./chat/use-chat-stream";
import { useRecording } from "./chat/use-recording";
import { useReportDialog } from "./chat/use-report-dialog";
import { ComposerSection, MobileHeader } from "./chat/chat-page-shell";
import { useVoiceCallPage } from "./chat/use-voice-call-page";
import { VoiceCallBar } from "./chat/voice-call-bar";

export default function ChatPage() {
  const { sessionId } = useParams<{ sessionId: string }>();
  // 会话内一键生成报告(入口 a:既有问答产物为素材;新会话无 sid=直接指令)
  const canGenerateReport = hasPerm(
    useAuth((s) => s.user),
    "report:generate",
  );

  const { current } = useTenant();
  const datasource = useDatasource((s) => s.current);
  const qc = useQueryClient();
  const [draft, setDraft] = useState("");
  const [askError, setAskError] = useState<string | null>(null);
  const agentMode = useAgentMode((s) => s.mode);
  const setAgentMode = useAgentMode((s) => s.setMode);

  // navigate/invalidate 回调读最新值的稳定引用;sid 归一 null(useParams
  // 无参数时为 undefined,与流发起上下文的 null 归一比对,否则守卫恒 false)
  const sessionIdRef = useRef<string | null>(sessionId ?? null);
  const tenantRef = useRef(current);
  const dsRef = useRef(datasource);
  // 赋值放每渲染 effect 保持渲染纯性;声明序先于消费这些 ref 的下游 hook effect
  useEffect(() => {
    sessionIdRef.current = sessionId ?? null;
    tenantRef.current = current;
    dsRef.current = datasource;
  });

  // 滚动 API 解构消费:渲染期对象属性访问会旗标 refs 规则,本地绑定可静态分析
  const { scrollRootRef, viewportRef, followBottom, setFollowBottom, scrollToBottom } =
    useChatScroll();
  const { attachments, setAttachments, uploading, fileRef, onPickFile } =
    useChatAttachments(setAskError);
  const recorder = useRecording(setDraft, setAskError);
  const stream = useChatStream(
    { sessionIdRef, tenantRef, dsRef, cancelRecording: recorder.cancelRecording },
    qc,
    { setDraft, setAskError, setAttachments, setFollowBottom },
  );
  // 意图函数同理解构(渲染期属性访问会旗标 refs 规则)
  const { markForceBottom, setTraceId } = stream;
  const report = useReportDialog(datasource, sessionIdRef);

  const { messages, suggestions, finalizedMsg, clarifyOptionsByMessageId } = useChatSession({
    sessionId,
    current,
    datasource,
    askError,
    stream,
    scroll: { viewportRef, followBottom, setFollowBottom },
  });
  useForceBottomOnSessionChange(sessionId, stream, { setFollowBottom });

  const streaming = stream.streaming;

  const voice = useVoiceCallPage({
    tenantId: current ?? null,
    submitTurn: (question, voiceTurnToken) =>
      stream.submit(question, { draft, uploading, agentMode, attachments, voiceTurnToken }),
    stopStreaming: (opts) => stream.stopStreaming(opts),
    streaming: stream.streaming !== null,
  });

  return (
    <div className="relative flex h-full min-h-0 flex-col">
      <MobileHeader />
      <ScrollArea ref={scrollRootRef} className="min-h-0 flex-1">
        <ChatThread
          sessionId={sessionId}
          messagesLoading={messages.isLoading}
          messages={messages.data}
          suggestions={{ items: suggestions.data?.items, loading: suggestions.isLoading }}
          streaming={streaming}
          finalized={stream.finalized}
          finalizedMsg={finalizedMsg}
          clarifyOptionsByMessageId={clarifyOptionsByMessageId}
          pendingConfirm={stream.pendingConfirm}
          stoppedNotice={stream.stoppedNotice}
          askError={askError}
          onAsk={(q) => stream.submit(q, { draft, uploading, agentMode, attachments })}
          onResult={(out: ChatQueryOut) => stream.finalizeOk(out, streaming?.question ?? "")}
          onError={(message: string) =>
            stream.finalizeError(message, streaming?.question ?? "", streaming?.attSnapshot)
          }
          onReplayFailed={stream.cancelReplay}
          onAllResolved={() => stream.setPendingConfirm(null)}
          onTraceId={setTraceId}
        />
      </ScrollArea>

      {!followBottom && (
        <ScrollToBottomFab
          onClick={() => {
            markForceBottom();
            setFollowBottom(true);
            scrollToBottom("smooth");
          }}
        />
      )}

      {/* 语音通话(ADR-013):输入框为空时替代发送键;通话中展示声音驱动小球浮层 */}
      {voice.phase !== "idle" && (
        <VoiceCallBar
          phase={voice.phase}
          muted={voice.muted}
          failure={voice.failure}
          sampleAudioLevels={voice.sampleAudioLevels}
          onHangUp={() => voice.hangUp()}
        />
      )}
      <ComposerSection
        voiceEntry={
          <span
            className="inline-flex"
            title={voice.voiceEnabled === false ? "语音通话未启用" : undefined}
          >
            <Button
              variant="ghost"
              size="icon"
              disabled={
                voice.voiceEnabled !== true || (voice.phase !== "idle" && voice.phase !== "failed")
              }
              aria-label="语音通话"
              title="语音通话(与助手语音对话)"
              onClick={() => voice.voiceEnabled && voice.start()}
            >
              <AudioLines aria-hidden />
            </Button>
          </span>
        }
        sessionId={sessionId}
        canGenerateReport={canGenerateReport}
        streaming={streaming}
        uploading={uploading}
        recorder={recorder}
        agentMode={agentMode}
        setAgentMode={setAgentMode}
        draft={draft}
        setDraft={setDraft}
        attachments={attachments}
        setAttachments={setAttachments}
        fileRef={fileRef}
        report={report}
        onPickFile={onPickFile}
        onSubmit={() => stream.submit(undefined, { draft, uploading, agentMode, attachments })}
        onStop={stream.stopStreaming}
      />
    </div>
  );
}

/** 回到底部浮标——非跟随时出现;到达底部或点击回底后消失。 */
function ScrollToBottomFab({ onClick }: { onClick: () => void }) {
  return (
    <div className="pointer-events-none absolute inset-x-0 bottom-28 z-10 flex justify-center">
      <Button
        variant="secondary"
        size="sm"
        className="pointer-events-auto rounded-full shadow-md"
        aria-label="回到底部"
        onClick={onClick}
      >
        <ArrowDown aria-hidden />
        回到底部
      </Button>
    </div>
  );
}
