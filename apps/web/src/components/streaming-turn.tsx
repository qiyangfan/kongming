/* 流式事件只更新本组件状态，避免整页随每个事件重渲染；中止或切换上下文后忽略迟到事件。 */

import { useEffect, useRef, useState } from "react";

import { StreamCard, mergeToolCall } from "@kongming/ui/stream-card";
import {
  streamChatQuery,
  streamChatReplay,
  type ChatQueryOut,
  type StreamStageOut,
  type StreamToolCallOut,
} from "@kongming/api-client/api";

interface StreamingTurnProps {
  /** 发起时冻结的请求体(单次生效,不随页面重渲染变更);重看模式下不用 */
  body?: unknown;
  /** 重看模式:补看会话当前轮(刷新/断线后的过程帧与续读) */
  replay?: { sessionId: string } | undefined;
  /** 重看不可用(404/网络失败):静默回落有界回查,不向用户报错 */
  onReplayFailed?: (() => void) | undefined;
  signal: AbortSignal;
  /** 终态回调:result 到达(乐观快照接管) */
  onResult: (out: ChatQueryOut) => void;
  /** 终态回调:error 事件或传输层失败(已过滤主动 abort) */
  onError: (message: string) => void;
  /** 响应头到达时上报本轮标识(X-Trace-Id) */
  onTraceId: (traceId: string) => void;
}

export function StreamingTurn({
  body,
  replay,
  signal,
  onResult,
  onError,
  onTraceId,
  onReplayFailed,
}: StreamingTurnProps) {
  const [stages, setStages] = useState<StreamStageOut[]>([]);
  const [sql, setSql] = useState<string | null>(null);
  const [summary, setSummary] = useState("");
  const [toolCalls, setToolCalls] = useState<StreamToolCallOut[]>([]);
  // 回调进 ref:effect 单次发起([]),调用时取最新渲染周期闭包,防陈旧捕获
  const onResultRef = useRef(onResult);
  const onErrorRef = useRef(onError);
  const onTraceIdRef = useRef(onTraceId);
  const onReplayFailedRef = useRef(onReplayFailed);
  // 赋值放每渲染 effect:渲染期写 ref 违反渲染纯性;同组件 effect 按声明序执行,
  // 本 effect 先于下方发起流的 effect,首渲染即就绪,流回调读到的一直是最新闭包
  useEffect(() => {
    onResultRef.current = onResult;
    onErrorRef.current = onError;
    onTraceIdRef.current = onTraceId;
    onReplayFailedRef.current = onReplayFailed;
  });
  // 存活标志提为 ref:开发模式严格模式会把挂载效应跑两遍(挂→卸→挂),
  // 若用闭包变量,第二次挂载会再发一次请求——同一问句跑两轮模型、双倍 token;
  // 提为 ref 后清理与二次挂载共享同一标志,请求仍只发一次(fired 门禁),
  // 二次挂载把标志置活,唯一请求的回调继续生效。
  const aliveRef = useRef(true);
  const firedRef = useRef(false);

  useEffect(() => {
    aliveRef.current = true;
    if (!firedRef.current) {
      firedRef.current = true;
      void (async () => {
        try {
          const handlers: Parameters<typeof streamChatQuery>[1] = {
            onStage: (d) => {
              if (aliveRef.current) setStages((prev) => [...prev, d]);
            },
            onSql: (d) => {
              if (aliveRef.current) setSql(d.sql);
            },
            onSummary: (d) => {
              if (aliveRef.current) setSummary((prev) => prev + d.delta);
            },
            onToolCall: (d) => {
              if (aliveRef.current) setToolCalls((prev) => mergeToolCall(prev, d));
            },
            onResult: (out) => {
              if (aliveRef.current) onResultRef.current(out);
            },
            onError: (d) => {
              if (aliveRef.current) onErrorRef.current(d.error);
            },
            onTraceId: (traceId: string | null) => {
              if (aliveRef.current && traceId) onTraceIdRef.current(traceId);
            },
          };
          if (replay) {
            await streamChatReplay(replay.sessionId, handlers, signal);
          } else {
            await streamChatQuery(body, handlers, signal);
          }
        } catch (err) {
          if (signal.aborted) return; // 主动取消:静默(呈现由取消/停止入口清理)
          if (replay) {
            // 重看不可用(缓存过期/网络失败):静默回落既有有界回查
            if (aliveRef.current) onReplayFailedRef.current?.();
            return;
          }
          if (aliveRef.current) {
            onErrorRef.current(err instanceof Error ? err.message : "问答服务异常");
          }
        }
      })();
    }
    return () => {
      aliveRef.current = false;
    };
    // body/signal 发起时即冻结;回调经 ref 取最新——重渲染不重订(单次发起语义)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return <StreamCard stages={stages} sql={sql} summary={summary} toolCalls={toolCalls} />;
}
