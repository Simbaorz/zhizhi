import type { ChatMessage, RunTimingView } from "../types.ts";

export interface NormalizedToolResultEvent {
  result: Record<string, unknown>;
  isError: boolean;
}

export interface SlashTargetPresentation {
  kind: "skill" | "scene" | "subagent";
  name: string;
  label: "技能" | "场景" | "子智能体";
}

export function normalizeToolResultEvent(value: unknown): NormalizedToolResultEvent {
  const wrapper = recordValue(value);
  const output = Object.hasOwn(wrapper, "output") ? wrapper.output : wrapper;
  const result = recordOrValue(output);
  return {
    result,
    isError: Boolean(wrapper.is_error || result.error),
  };
}

export function slashTargetPresentation(value: unknown): SlashTargetPresentation | null {
  const target = recordValue(value);
  const kind = stringValue(target.kind);
  if (kind !== "skill" && kind !== "scene" && kind !== "subagent") return null;
  const name = stringValue(target.name || target.asset_key).trim();
  if (!name) return null;
  return {
    kind,
    name,
    label: kind === "skill" ? "技能" : kind === "subagent" ? "子智能体" : "场景",
  };
}

export function isInterruptedRunMessage(message: ChatMessage): boolean {
  const payload = message.payload || {};
  if (stringValue(payload.code) === "cancelled") return true;
  return false;
}

export function formatExecutionElapsed(milliseconds: number): string {
  const totalSeconds = Math.max(0, Math.floor(milliseconds / 1000));
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const remainder = totalSeconds % 60;
  return hours
    ? `${hours}小时${minutes}分钟${remainder}秒`
    : minutes
      ? `${minutes}分钟${remainder}秒`
      : `${remainder}秒`;
}

export function formatDurationCompact(milliseconds: number): string {
  if (!Number.isFinite(milliseconds) || milliseconds < 0) return "0ms";
  const rounded = Math.round(milliseconds);
  if (rounded < 1000) return `${rounded}ms`;
  if (rounded < 59_950) return `${(rounded / 1000).toFixed(1)}s`;
  return formatExecutionElapsed(Math.round(rounded / 1000) * 1000);
}

export function formatRunTimingSummary(runTiming?: RunTimingView | null): string {
  if (
    !runTiming
    || typeof runTiming.duration_ms !== "number"
    || !Number.isFinite(runTiming.duration_ms)
  ) {
    return "";
  }
  const durationText = formatDurationCompact(runTiming.duration_ms);
  return runTiming.approximate ? `耗时约 ${durationText}` : `耗时 ${durationText}`;
}

export function formatRunTimingTooltip(runTiming?: RunTimingView | null): string {
  if (!runTiming) return "";
  const detail = runTiming.timing;
  if (!detail) {
    return runTiming.approximate && typeof runTiming.duration_ms === "number"
      ? "历史近似耗时（按起止时间估算）"
      : "";
  }
  const parts: string[] = [`总耗时 ${formatDurationCompact(detail.duration_ms)}`];
  if (typeof detail.ttft_ms === "number") {
    parts.push(`首字 ${formatDurationCompact(detail.ttft_ms)}`);
  }
  if (detail.llm_calls > 0 || detail.llm_ms > 0) {
    parts.push(`模型 ${formatDurationCompact(detail.llm_ms)}（${detail.llm_calls}次）`);
  }
  if (detail.tool_calls > 0 || detail.tool_ms > 0) {
    parts.push(`工具 ${formatDurationCompact(detail.tool_ms)}（${detail.tool_calls}次）`);
  }
  if (detail.image_analysis_ms > 0) {
    parts.push(`识图 ${formatDurationCompact(detail.image_analysis_ms)}`);
  }
  if (detail.compaction_ms > 0) {
    parts.push(`压缩 ${formatDurationCompact(detail.compaction_ms)}`);
  }
  if (detail.prepare_ms > 0) {
    parts.push(`准备 ${formatDurationCompact(detail.prepare_ms)}`);
  }
  if (typeof detail.wall_ms === "number" && detail.wall_ms - detail.duration_ms >= 1000) {
    parts.push(`含等待总跨度 ${formatDurationCompact(detail.wall_ms)}`);
  }
  return parts.join(" · ");
}

export function timingOwnerMessageIds(
  messages: ChatMessage[],
  runTimings: Record<string, RunTimingView>,
): Set<string> {
  const owners = new Map<string, string>();
  const fallbackErrors = new Map<string, string>();
  for (const message of messages) {
    if (!message.run_id) continue;
    const timing = runTimings[message.run_id];
    if (
      !timing
      || typeof timing.duration_ms !== "number"
      || timing.status === "running"
      || timing.status === "pending"
      || timing.status === "waiting_input"
    ) {
      continue;
    }
    if (
      message.kind === "assistant"
      && message.payload.llm_ignore !== true
      && (message.payload.final === true || !message.transient)
    ) {
      owners.set(message.run_id, message.message_id);
    } else if (message.kind === "error") {
      fallbackErrors.set(message.run_id, message.message_id);
    }
  }
  const result = new Set<string>(owners.values());
  for (const [runId, messageId] of fallbackErrors) {
    if (!owners.has(runId)) result.add(messageId);
  }
  return result;
}

export function upsertAssistantStreamMessage(
  messages: ChatMessage[],
  incoming: Pick<
    ChatMessage,
    | "message_id"
    | "conversation_id"
    | "run_id"
    | "request_id"
    | "created_at"
    | "transient"
    | "content"
  >,
  append: boolean,
  intermediate = false,
): ChatMessage[] {
  const index = messages.findIndex((message) => message.message_id === incoming.message_id);
  if (index >= 0) {
    const current = messages[index];
    if (append && (!current.transient || current.payload.final === true)) {
      return messages;
    }
    const next = [...messages];
    next[index] = {
      ...current,
      content: append ? `${current.content}${incoming.content}` : incoming.content,
      payload: {
        ...current.payload,
        final: !append,
        llm_ignore: intermediate,
      },
      transient: current.transient ? incoming.transient : false,
    };
    return next;
  }
  return [
    ...messages,
    {
      ...incoming,
      role: "assistant",
      kind: "assistant",
      payload: { final: !append, llm_ignore: intermediate },
    },
  ];
}

export function upsertToolUseStreamMessage(
  messages: ChatMessage[],
  incoming: ChatMessage,
): ChatMessage[] {
  const callId = stringValue(incoming.payload.tool_call_id);
  const index = messages.findIndex(
    (message) =>
      message.message_id === incoming.message_id
      || (message.kind === "tool_use"
        && Boolean(callId)
        && stringValue(message.payload.tool_call_id) === callId),
  );
  if (index >= 0) {
    const current = messages[index];
    const next = [...messages];
    next[index] = {
      ...current,
      content: incoming.content || current.content,
      payload: {
        ...current.payload,
        ...incoming.payload,
        ...(current.payload.child_conversation_id && !incoming.payload.child_conversation_id
          ? { child_conversation_id: current.payload.child_conversation_id }
          : {}),
      },
      transient: current.transient ? incoming.transient : false,
    };
    return next;
  }
  return [...messages, incoming];
}

export function upsertToolResultStreamMessage(
  messages: ChatMessage[],
  incoming: ChatMessage,
): ChatMessage[] {
  const callId = stringValue(incoming.payload.tool_call_id);
  const index = messages.findIndex(
    (message) =>
      message.message_id === incoming.message_id
      || (message.kind === "tool_result"
        && Boolean(callId)
        && stringValue(message.payload.tool_call_id) === callId),
  );
  if (index >= 0) {
    const current = messages[index];
    const next = [...messages];
    next[index] = {
      ...current,
      content: incoming.content || current.content,
      payload: { ...current.payload, ...incoming.payload },
      transient: current.transient ? incoming.transient : false,
    };
    return next;
  }
  return [...messages, incoming];
}

export function upsertAskStreamMessage(
  messages: ChatMessage[],
  incoming: ChatMessage,
): ChatMessage[] {
  const askId = stringValue(incoming.payload.ask_id);
  const callId = stringValue(incoming.payload.tool_call_id);
  const index = messages.findIndex(
    (message) =>
      message.message_id === incoming.message_id
      || (message.kind === "ask"
        && ((Boolean(askId) && stringValue(message.payload.ask_id) === askId)
          || (Boolean(callId) && stringValue(message.payload.tool_call_id) === callId))),
  );
  if (index >= 0) {
    const current = messages[index];
    const next = [...messages];
    next[index] = {
      ...current,
      payload: { ...current.payload, ...incoming.payload },
      transient: current.transient ? incoming.transient : false,
    };
    return next;
  }
  return [...messages, incoming];
}

export function upsertImageAnalysisStreamMessage(
  messages: ChatMessage[],
  incoming: ChatMessage,
): ChatMessage[] {
  const incomingPhase = stringValue(incoming.payload.phase);
  const index = messages.findIndex(
    (message) =>
      message.message_id === incoming.message_id
      || (message.kind === "image_analysis"
        && Boolean(incoming.request_id)
        && message.request_id === incoming.request_id),
  );
  if (index >= 0) {
    const current = messages[index];
    const currentPhase = stringValue(current.payload.phase);
    const currentSettled =
      !current.transient
      || currentPhase === "completed"
      || currentPhase === "failed"
      || currentPhase === "cancelled";
    if (incomingPhase === "started" && currentSettled) {
      return messages;
    }
    const next = [...messages];
    next[index] = {
      ...current,
      content: incoming.content || current.content,
      payload: { ...current.payload, ...incoming.payload },
      transient: current.transient ? incoming.transient : false,
    };
    return next;
  }
  return [...messages, incoming];
}

export function upsertMemoryCompactionStreamMessage(
  messages: ChatMessage[],
  incoming: ChatMessage,
): ChatMessage[] {
  const phase = stringValue(incoming.payload.phase);
  const compactionId = stringValue(incoming.payload.compaction_id);
  if (phase === "cancelled") {
    if (!compactionId) return messages;
    return messages.filter(
      (message) =>
        !(
          message.kind === "memory_compaction"
          && stringValue(message.payload.compaction_id) === compactionId
        ),
    );
  }
  if (
    phase === "started"
    && Boolean(compactionId)
    && messages.some(
      (message) =>
        message.kind === "memory_compaction"
        && stringValue(message.payload.compaction_id) === compactionId
        && stringValue(message.payload.phase) === "completed",
    )
  ) {
    return messages;
  }
  const index = messages.findIndex(
    (message) =>
      message.message_id === incoming.message_id
      || (message.kind === "memory_compaction"
        && Boolean(compactionId)
        && stringValue(message.payload.compaction_id) === compactionId
        && stringValue(message.payload.phase) === phase),
  );
  if (index >= 0) {
    const current = messages[index];
    const next = [...messages];
    next[index] = {
      ...current,
      content: incoming.content || current.content,
      payload: { ...current.payload, ...incoming.payload },
      transient: current.transient ? incoming.transient : false,
    };
    return next;
  }
  return [...messages, incoming];
}

export function upsertErrorStreamMessage(
  messages: ChatMessage[],
  incoming: ChatMessage,
): ChatMessage[] {
  const index = messages.findIndex(
    (message) =>
      message.message_id === incoming.message_id
      || (message.kind === "error"
        && Boolean(incoming.run_id)
        && message.run_id === incoming.run_id
        && message.content === incoming.content),
  );
  if (index >= 0) {
    const current = messages[index];
    const next = [...messages];
    next[index] = {
      ...current,
      content: incoming.content || current.content,
      payload: { ...current.payload, ...incoming.payload },
      transient: current.transient ? incoming.transient : false,
    };
    return next;
  }
  return [...messages, incoming];
}

export function buildDisplayMessages(messages: ChatMessage[]): ChatMessage[] {
  const display: ChatMessage[] = [];
  const toolResults = new Map<string, ChatMessage>();
  const toolUseIds = new Set<string>();
  const completedCompactionIds = new Set<string>();

  messages.forEach((message) => {
    if (message.kind === "memory_compaction" && message.payload.phase === "completed") {
      const compactionId = stringValue(message.payload.compaction_id);
      if (compactionId) completedCompactionIds.add(compactionId);
    }
    if (isMergeableToolUse(message)) {
      toolUseIds.add(toolCallId(message));
      return;
    }
    if (isMergeableToolResult(message)) {
      toolResults.set(toolCallId(message), message);
    }
  });

  messages.forEach((message, index) => {
    if (message.kind === "meta") return;
    if (message.kind === "assistant" && !message.content.trim()) return;
    if (
      message.kind === "memory_compaction"
      && message.payload.phase === "started"
      && completedCompactionIds.has(stringValue(message.payload.compaction_id))
    ) {
      return;
    }
    if (isAskUserToolUse(message) || isAskUserToolResult(message)) return;
    if (isMergeableToolResult(message) && toolUseIds.has(toolCallId(message))) return;
    if (message.kind === "ask") {
      display.push(askThreadMessage(message, messages, index));
      return;
    }
    if (isMergeableToolUse(message)) {
      display.push(toolDisplayMessage(message, toolResults.get(toolCallId(message))));
      return;
    }
    display.push(message);
  });
  return display;
}

function toolDisplayMessage(
  toolUse: ChatMessage,
  toolResult: ChatMessage | undefined,
): ChatMessage {
  const isSkill = toolUse.payload.tool_name === "skill";
  return {
    ...toolUse,
    payload: {
      ...toolUse.payload,
      tool_display: true,
      ...(toolResult
        ? {
            tool_result: toolResult.payload.result,
            tool_is_error: Boolean(toolResult.payload.is_error),
            tool_result_message_id: toolResult.message_id,
          }
        : {}),
      ...(isSkill
        ? {
            skill_tool_display: true,
            ...(toolResult
              ? {
                  skill_tool_result: toolResult.payload.result,
                  skill_tool_is_error: Boolean(toolResult.payload.is_error),
                  skill_tool_result_message_id: toolResult.message_id,
                }
              : {}),
          }
        : {}),
    },
  };
}

function askThreadMessage(
  askQuestion: ChatMessage,
  messages: ChatMessage[],
  askIndex: number,
): ChatMessage {
  const toolCallId = stringValue(askQuestion.payload.tool_call_id);
  const resultMessage = messages.find(
    (message) => isAskUserToolResult(message) && stringValue(message.payload.tool_call_id) === toolCallId,
  );
  const result = recordValue(resultMessage?.payload.result);
  const answers = recordValue(result.answers);
  const metadata = recordValue(result.metadata);
  const inferredSkipped = !resultMessage && hasLaterUserMessage(messages, askIndex);
  const skipped =
    metadata.status === "skipped"
    || metadata.skipped === true
    || inferredSkipped
    || stringValue(result.error).includes("cancelled");
  const status = resultMessage ? (skipped ? "skipped" : "answered") : inferredSkipped ? "skipped" : "pending";
  const questions = Array.isArray(askQuestion.payload.questions) ? askQuestion.payload.questions : [];
  return {
    ...askQuestion,
    role: "system",
    kind: "ask",
    content: "",
    payload: {
      ...askQuestion.payload,
      ask_history_thread: {
        toolCallId,
        askId: stringValue(askQuestion.payload.ask_id),
        status,
        questions: questions.map((item, index) => {
          const question = recordValue(item);
          const key = stringValue(question.question || question.header || `question_${index + 1}`);
          const text = stringValue(question.question || question.header || `问题 ${index + 1}`);
          const answer = answerText(answers[key]);
          return {
            question: text,
            header: stringValue(question.header),
            answer,
            status: answer ? "answered" : status === "pending" ? "pending" : "skipped",
          };
        }),
      },
    },
  };
}

function isMergeableToolUse(message: ChatMessage): boolean {
  return message.kind === "tool_use" && !isAskUserToolName(message.payload.tool_name) && Boolean(toolCallId(message));
}

function isMergeableToolResult(message: ChatMessage): boolean {
  return message.kind === "tool_result" && !isAskUserToolName(message.payload.tool_name) && Boolean(toolCallId(message));
}

function isAskUserToolUse(message: ChatMessage): boolean {
  return message.kind === "tool_use" && isAskUserToolName(message.payload.tool_name);
}

function isAskUserToolResult(message: ChatMessage): boolean {
  return message.kind === "tool_result" && isAskUserToolName(message.payload.tool_name);
}

function isAskUserToolName(value: unknown): boolean {
  return value === "ask_user";
}

function toolCallId(message: ChatMessage): string {
  return stringValue(message.payload.tool_call_id);
}

function hasLaterUserMessage(messages: ChatMessage[], askIndex: number): boolean {
  return messages.slice(askIndex + 1).some((message) => message.kind === "input");
}

function answerText(value: unknown): string {
  if (Array.isArray(value)) return value.map((item) => stringValue(item)).filter(Boolean).join("、");
  return stringValue(value).trim();
}

function recordValue(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function recordOrValue(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : { value };
}

function stringValue(value: unknown): string {
  return typeof value === "string" ? value : value === null || value === undefined ? "" : String(value);
}
