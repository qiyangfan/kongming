/* 对话页的会话侧数据与副作用:消息/建议查询、删除收敛、上下文取消闸、贴底跟随与中断恢复回查。 */

import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router";

import { api, type SessionMessageOut } from "@kongming/api-client/api";
import { getSuggestions } from "@kongming/api-client/chat-api";
import {
  RECOVERY_POLL_BUDGET_MS,
  RECOVERY_POLL_INTERVAL_MS,
  recoveryExpired,
  needsTurnRecovery,
} from "@kongming/api-client/recovery-poll";

import { toSyntheticMessage } from "./message-row";
import { useFollowBottom, type ChatScrollApi } from "./use-chat-scroll";
import type { ChatStreamApi } from "./chat-stream-types";

/** 判断请求错误是否带指定 HTTP 状态码。 */
function isStatus(err: unknown, status: number): boolean {
  return (err as Error & { status?: number }).status === status;
}

interface ChatSessionParams {
  sessionId: string | undefined;
  current: string | null;
  datasource: string | null;
  askError: string | null;
  stream: ChatStreamApi;
}

type RetainedClarifyOptions = {
  contextKey: string;
  byMessageId: Record<string, string[]>;
};

/** 切换上下文后清空仅保存在当前页面的澄清选项。 */
export function retainedClarifyOptionsForContext(
  retained: RetainedClarifyOptions,
  contextKey: string,
): RetainedClarifyOptions {
  return retained.contextKey === contextKey ? retained : { contextKey, byMessageId: {} };
}

/** 订阅会话消息与冷启动建议，并驱动与流状态联动的副作用（删除收敛、取消闸、恢复回查、快照退位）。 */
export function useChatSession(
  params: ChatSessionParams & {
    scroll: Pick<ChatScrollApi, "viewportRef" | "followBottom" | "setFollowBottom">;
  },
) {
  const { sessionId, current, datasource, askError, stream, scroll } = params;
  const qc = useQueryClient();
  const navigate = useNavigate();
  const contextKey = JSON.stringify([sessionId, current, datasource]);
  const [retainedOptions, setRetainedOptions] = useState<RetainedClarifyOptions>({
    contextKey,
    byMessageId: {},
  });
  useEffect(() => {
    // 切换会话时清除临时选项，避免返回旧会话后再次显示。
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setRetainedOptions((retained) => retainedClarifyOptionsForContext(retained, contextKey));
  }, [contextKey]);

  const messages = useQuery({
    // 键含租户+数据源双维度:切换即换档,不跨上下文残留
    queryKey: ["messages", sessionId ?? "-", current, datasource],
    queryFn: () => api.get<SessionMessageOut[]>(`/chat/sessions/${sessionId}/messages`),
    enabled: sessionId !== undefined,
  });

  // 冷启动建议:仅新建态干净分支启用;键含租户+数据源双维度,切换即换档
  const suggestions = useQuery({
    queryKey: ["chat-suggestions", current, datasource],
    // 新建态下数据源可能尚未选定,此时不发起建议请求
    queryFn: () => getSuggestions(datasource!),
    enabled: !sessionId && !stream.streaming && !stream.finalized && !askError,
  });

  // 会话已被删除(他端/本端竞态):提示并收敛回新建态,不留空白死态
  useEffect(() => {
    if (messages.isError && isStatus(messages.error, 404)) {
      void qc.invalidateQueries({ queryKey: ["sessions", current] });
      void navigate("/chat", { replace: true });
    }
  }, [messages.isError, messages.error, qc, navigate, current]);

  useContextReset(params);
  useRouteShutdown(stream);
  // 重看优先:刷新后末条 USER 无应答时先补看当前轮(过程帧+续读);
  // 失败静默回落既有有界回查,回查行为不变
  useRecoveryResume({ sessionId, messagesData: messages.data, stream });
  useRecoveryPoll({ sessionId, messagesData: messages.data, refetch: messages.refetch });
  // 停止收口后刷新一次列表:服务端该轮已落定终态(已取消/已结束),而在途态与
  // 快照都不含该行——不回查则已取消卡片不出现(实测:列表末条仍是上一轮答句,
  // 不满足 078 回查条件)。取消失效(仍在后台跑)时刷新后末条即问句,交由
  // 078 回查继续跟到终态;会话列表一并刷新,新会话得以出现在侧栏。
  useEffect(() => {
    const notice = stream.stoppedNotice;
    if (!notice || notice.kind === "pending") return;
    void qc.invalidateQueries({ queryKey: ["messages", sessionId ?? "-", current, datasource] });
    void qc.invalidateQueries({ queryKey: ["sessions", current] });
  }, [stream.stoppedNotice, qc, sessionId, current, datasource]);
  useSnapshotRetire(stream, messages.data, {
    contextKey,
    stateContextKey: retainedOptions.contextKey,
    setRetainedOptions,
  });
  // ScrollArea 视口仅在挂载后可用，内容变化后由该 hook 跟随贴底
  useFollowBottom({
    viewportRef: scroll.viewportRef,
    followBottom: scroll.followBottom,
    takeForceBottom: stream.takeForceBottom,
    deps: [messages.data, stream.streaming, scroll.followBottom, sessionId],
  });

  // 快照消息 useMemo 稳定引用(finalized 对象仅在轮次边界变)
  const finalizedMsg = useMemo(
    () => (stream.finalized ? toSyntheticMessage(stream.finalized.out) : null),
    [stream.finalized],
  );

  return {
    messages,
    suggestions,
    finalizedMsg,
    clarifyOptionsByMessageId:
      retainedOptions.contextKey === contextKey ? retainedOptions.byMessageId : {},
  };
}

/** 切换会话强制贴底(用户主动进入,从最新开始读)。 */
export function useForceBottomOnSessionChange(
  sessionId: string | undefined,
  stream: ChatStreamApi,
  scroll: Pick<ChatScrollApi, "setFollowBottom">,
): void {
  useEffect(() => {
    stream.markForceBottom();
    scroll.setFollowBottom(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId]);
}

/**
 * 取消闸:上下文变化(切会话/新建/切租户/切数据源)即中止在途流并清残留呈现。
 * 豁免:本流自建会话的 navigate 也会触发 sessionId 变化——该导航
 * 是终态接管的一部分,不得清快照(否则接管间隙以骨架屏闪变复活)。
 */
function useContextReset({ sessionId, current, datasource, stream }: ChatSessionParams): void {
  useEffect(() => {
    if (!stream.consumeSelfNavigated(sessionId)) {
      stream.resetStream();
    }
    // 只随上下文键触发；resetStream 内部的 ref/state 不参与判定
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId, current, datasource]);
}

/** 路由离开页面:释放麦克风 track(泄漏面),不触发状态更新。 */
function useRouteShutdown(stream: ChatStreamApi): void {
  useEffect(() => {
    const s = stream;
    return () => s.shutdown();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
}

/** 终态快照退位:消息历史 refetch 已含该轮(message_id 命中)即撤快照。 */
function useSnapshotRetire(
  stream: ChatStreamApi,
  messagesData: SessionMessageOut[] | undefined,
  retained: {
    contextKey: string;
    stateContextKey: string;
    setRetainedOptions: React.Dispatch<React.SetStateAction<RetainedClarifyOptions>>;
  },
): void {
  useEffect(() => {
    const snap = stream.finalized;
    if (!snap) return;
    const mid = snap.out.message_id;
    if (mid && messagesData?.some((m) => m.id === mid)) {
      const options = snap.out.fallback_type === "CLARIFY" ? (snap.out.clarify_options ?? []) : [];
      if (options.length > 0 && retained.stateContextKey === retained.contextKey) {
        retained.setRetainedOptions((current) => ({
          contextKey: retained.contextKey,
          byMessageId: {
            ...retainedClarifyOptionsForContext(current, retained.contextKey).byMessageId,
            [mid]: options,
          },
        }));
      }
      stream.setFinalized(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [messagesData, retained, stream.finalized]);
}

interface RecoveryResumeParams {
  sessionId: string | undefined;
  messagesData: SessionMessageOut[] | undefined;
  stream: ChatStreamApi;
}

/**
 * 重看尝试——每次「末条 USER 无应答」只发起一次(按会话+问句 id 去重);
 * 重看不可用由 StreamingTurn 调 cancelReplay 清态,回查继续兜底。
 */
function useRecoveryResume({ sessionId, messagesData, stream }: RecoveryResumeParams): void {
  const attemptedRef = useRef<string | null>(null);
  useEffect(() => {
    if (!sessionId || !needsTurnRecovery(messagesData)) {
      attemptedRef.current = null;
      return;
    }
    if (stream.streaming) return;
    const lastUser = [...(messagesData ?? [])].reverse().find((m) => m.role === "USER");
    if (!lastUser) return;
    const key = `${sessionId}:${lastUser.id}`;
    if (attemptedRef.current === key) return;
    attemptedRef.current = key;
    stream.resumeSession(sessionId, lastUser.question ?? "");
    // 只随数据/会话变化触发;stream 方法引用不参与判定
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId, messagesData, stream.streaming]);
}

interface RecoveryParams {
  sessionId: string | undefined;
  messagesData: SessionMessageOut[] | undefined;
  refetch: () => unknown;
}

/**
 * 有界恢复回查——末条 USER 且无 ASSISTANT(中流刷新/停止接收)
 * 即服务端有轮次在收尾;budget 跨数据变更累计(防每次 refetch 重置变无限轮询),
 * 终态出现或超时即停;离开路由由 cleanup 兜底(无残留轮询)。
 */
function useRecoveryPoll({ sessionId, messagesData, refetch }: RecoveryParams): void {
  const recoveryDeadlineRef = useRef(0);
  useEffect(() => {
    if (!sessionId) return;
    if (!needsTurnRecovery(messagesData)) {
      recoveryDeadlineRef.current = 0;
      return;
    }
    if (recoveryDeadlineRef.current === 0) {
      recoveryDeadlineRef.current = Date.now() + RECOVERY_POLL_BUDGET_MS;
    }
    const timer = window.setInterval(() => {
      refetch();
      if (recoveryExpired(recoveryDeadlineRef.current, Date.now())) {
        window.clearInterval(timer);
        recoveryDeadlineRef.current = 0;
      }
    }, RECOVERY_POLL_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [sessionId, messagesData, refetch]);
}
