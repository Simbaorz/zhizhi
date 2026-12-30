import { computed, onBeforeUnmount, ref } from "vue";

import {
  answerAsk,
  ApiError,
  attachmentUrl,
  getAvailableAgents,
  getCapabilities,
  getConversationState,
  getFeedbackOptions,
  getMessages,
  getSlashCandidates,
  interruptConversation,
  streamChat,
  submitTurnFeedback,
  uploadAttachment,
} from "@/api/client";
import type {
  AgentSession,
  AskQuestion,
  AvailableAgentView,
  ChatAttachment,
  ChatCapabilities,
  ChatMessage,
  MessagePage,
  PendingAsk,
  SlashCandidate,
  SlashTarget,
  StreamEvent,
  TurnFeedbackOptions,
  TurnFeedbackRecord,
} from "@/types";
import { normalizeToolResultEvent } from "@/utils/messages";

const DEFAULT_CAPABILITIES: ChatCapabilities = {
  support_vision: false,
  max_image_bytes: 5 * 1024 * 1024,
  max_images_per_message: 4,
  accepted_mime_types: ["image/jpeg", "image/png"],
};

export function useChat() {
  const session = ref<AgentSession | null>(null);
  const messages = ref<ChatMessage[]>([]);
  const rawTargets = ref<SlashCandidate[]>([]);
  const availableAgents = ref<AvailableAgentView[]>([]);
  const selectedAgentKey = ref("");
  const boundAgentKey = ref("");
  const boundAgentName = ref("");
  const feedbackOptions = ref<TurnFeedbackOptions | null>(null);
  const feedbackByRun = ref<Record<string, TurnFeedbackRecord>>({});
  const lastAutoTitle = ref<{ conversationId: string; title: string } | null>(null);
  const capabilities = ref<ChatCapabilities>(DEFAULT_CAPABILITIES);
  const capabilitiesLoaded = ref(false);
  const pendingAsk = ref<PendingAsk | null>(null);
  const runState = ref<string | null>(null);
  const loading = ref(false);
  const loadingOlder = ref(false);
  const streaming = ref(false);
  const errorMessage = ref("");
  const hasMoreMessages = ref(false);
  const nextBeforeSequence = ref<number | null>(null);
  let activeController: AbortController | null = null;
  let recoveryTimer: ReturnType<typeof setTimeout> | null = null;
  let bootstrapSeq = 0;
  let agentSelectSeq = 0;

  const activeAgent = computed<AvailableAgentView | null>(() => {
    const key = boundAgentKey.value || selectedAgentKey.value;
    return availableAgents.value.find((a) => a.agent_key === key) ?? availableAgents.value[0] ?? null;
  });

  const targets = computed<SlashCandidate[]>(() => {
    const agent = activeAgent.value;
    const filtered = rawTargets.value.filter((item) => {
      if (!agent) return true;
      if (item.kind === "scene" && !agent.show_scene) return false;
      if (item.kind === "skill" && !agent.show_skill) return false;
      return true;
    });
    if (agent && agent.show_subagent && agent.subagents.length > 0) {
      return [
        ...filtered,
        ...agent.subagents.map((sub) => ({
          kind: "subagent" as const,
          asset_key: sub.agent_key,
          name: sub.name,
          description: sub.description || "委派给专项子智能体处理",
        })),
      ];
    }
    return filtered;
  });

  function stopRecovery(): void {
    if (recoveryTimer !== null) clearTimeout(recoveryTimer);
    recoveryTimer = null;
  }

  function scheduleRecovery(): void {
    stopRecovery();
    const current = session.value;
    if (!current || streaming.value || !["pending", "running"].includes(runState.value ?? "")) return;
    recoveryTimer = setTimeout(async () => {
      recoveryTimer = null;
      await refreshAuthoritativeState();
      if (session.value?.conversation_id === current.conversation_id) scheduleRecovery();
    }, 2000);
  }

  const imageSupportStatus = computed<"loading" | "supported" | "unsupported" | "error">(
    () => {
      if (!capabilitiesLoaded.value) return errorMessage.value ? "error" : "loading";
      return capabilities.value.support_vision ? "supported" : "unsupported";
    },
  );

  async function bootstrap(nextSession: AgentSession): Promise<void> {
    const seq = ++bootstrapSeq;
    agentSelectSeq += 1;
    stopRecovery();
    activeController?.abort();
    activeController = null;
    streaming.value = false;
    session.value = nextSession;
    messages.value = [];
    rawTargets.value = [];
    availableAgents.value = [];
    selectedAgentKey.value = "";
    boundAgentKey.value = "";
    boundAgentName.value = "";
    feedbackByRun.value = {};
    pendingAsk.value = null;
    runState.value = null;
    lastAutoTitle.value = null;
    errorMessage.value = "";
    capabilities.value = DEFAULT_CAPABILITIES;
    capabilitiesLoaded.value = false;
    loading.value = true;

    const [capabilityResult, targetsResult, messagesResult, stateResult, agentsResult, fbResult] =
      await Promise.allSettled([
        getCapabilities(nextSession),
        getSlashCandidates(nextSession),
        getMessages(nextSession),
        getConversationState(nextSession),
        getAvailableAgents(nextSession),
        feedbackOptions.value ? Promise.resolve(feedbackOptions.value) : getFeedbackOptions(),
      ]);

    if (seq !== bootstrapSeq || session.value?.conversation_id !== nextSession.conversation_id) {
      return;
    }

    const errors: string[] = [];
    let capabilityError = "";
    let targetError = "";
    if (capabilityResult.status === "fulfilled") {
      capabilities.value = capabilityResult.value;
      capabilitiesLoaded.value = true;
    } else {
      capabilityError = errorText(capabilityResult.reason, "模型能力加载失败");
    }
    if (targetsResult.status === "fulfilled") rawTargets.value = targetsResult.value;
    else targetError = errorText(targetsResult.reason, "Skill 与 Scene 加载失败");
    if (messagesResult.status === "fulfilled") applyMessagePage(messagesResult.value);
    else errors.push(errorText(messagesResult.reason, "历史消息加载失败"));
    if (stateResult.status === "fulfilled") {
      runState.value = stateResult.value.run_state;
      pendingAsk.value = pendingAskFromPayload(stateResult.value.pending_ask);
    } else {
      errors.push(errorText(stateResult.reason, "会话状态加载失败"));
    }
    if (agentsResult.status === "fulfilled") {
      availableAgents.value = agentsResult.value.items;
      selectedAgentKey.value =
        boundAgentKey.value
        || agentsResult.value.default_agent_key
        || agentsResult.value.items[0]?.agent_key
        || "";
    }
    if (fbResult.status === "fulfilled") {
      feedbackOptions.value = fbResult.value;
    }
    if (
      agentsResult.status === "fulfilled"
      && !boundAgentKey.value
      && !agentsResult.value.default_agent_key
      && selectedAgentKey.value
    ) {
      const [fallbackCapResult, fallbackTargetResult] = await Promise.allSettled([
        getCapabilities(nextSession, selectedAgentKey.value),
        getSlashCandidates(nextSession, selectedAgentKey.value),
      ]);
      if (seq !== bootstrapSeq || session.value?.conversation_id !== nextSession.conversation_id) {
        return;
      }
      if (fallbackCapResult.status === "fulfilled") {
        capabilities.value = fallbackCapResult.value;
        capabilitiesLoaded.value = true;
        capabilityError = "";
      } else {
        capabilities.value = DEFAULT_CAPABILITIES;
        capabilitiesLoaded.value = false;
        capabilityError = errorText(fallbackCapResult.reason, "模型能力加载失败");
      }
      if (fallbackTargetResult.status === "fulfilled") {
        rawTargets.value = fallbackTargetResult.value;
        targetError = "";
      } else {
        rawTargets.value = [];
        targetError = errorText(fallbackTargetResult.reason, "Skill 与 Scene 加载失败");
      }
    }
    errorMessage.value = unique([capabilityError, targetError, ...errors]).join("；");
    loading.value = false;
    scheduleRecovery();
  }

  async function selectAgent(agentKey: string): Promise<void> {
    if (boundAgentKey.value || streaming.value) return;
    const reqSeq = ++agentSelectSeq;
    selectedAgentKey.value = agentKey;
    capabilities.value = DEFAULT_CAPABILITIES;
    capabilitiesLoaded.value = false;
    rawTargets.value = [];
    errorMessage.value = "";
    const current = session.value;
    if (!current) return;
    const [capResult, targetResult] = await Promise.allSettled([
      getCapabilities(current, agentKey),
      getSlashCandidates(current, agentKey),
    ]);
    if (
      reqSeq !== agentSelectSeq
      || session.value?.conversation_id !== current.conversation_id
      || selectedAgentKey.value !== agentKey
    ) {
      return;
    }
    const errors: string[] = [];
    if (capResult.status === "fulfilled") {
      capabilities.value = capResult.value;
      capabilitiesLoaded.value = true;
    } else {
      errors.push(errorText(capResult.reason, "模型能力加载失败"));
    }
    if (targetResult.status === "fulfilled") {
      rawTargets.value = targetResult.value;
    } else {
      errors.push(errorText(targetResult.reason, "Skill 与 Scene 加载失败"));
    }
    if (errors.length) {
      errorMessage.value = unique(errors).join("；");
    }
  }

  async function submitFeedback(
    runId: string,
    rating: "up" | "down",
    errorTypes: string[] = [],
    correctionText = "",
  ): Promise<void> {
    const current = session.value;
    if (!current || !runId) return;
    const record = await submitTurnFeedback(current, {
      run_id: runId,
      rating,
      error_types: errorTypes,
      correction_text: correctionText,
    });
    if (session.value?.conversation_id !== current.conversation_id) return;
    feedbackByRun.value = { ...feedbackByRun.value, [runId]: record };
  }

  async function refreshCatalogs(): Promise<void> {
    const current = session.value;
    if (!current) return;
    const agentKey = boundAgentKey.value || selectedAgentKey.value || "";
    try {
      const nextTargets = await getSlashCandidates(current, agentKey);
      if (session.value?.conversation_id === current.conversation_id) {
        rawTargets.value = nextTargets;
      }
    } catch {
      // Keep the last successfully loaded catalog when a background refresh fails.
    }
  }

  async function loadOlderMessages(): Promise<void> {
    const current = session.value;
    const beforeSequence = nextBeforeSequence.value;
    if (!current || !beforeSequence || loadingOlder.value || !hasMoreMessages.value) return;
    loadingOlder.value = true;
    try {
      const page = await getMessages(current, beforeSequence);
      if (session.value?.conversation_id !== current.conversation_id) return;
      const existingIds = new Set(messages.value.map((message) => message.message_id));
      messages.value = [
        ...page.messages.filter((message) => !existingIds.has(message.message_id)),
        ...messages.value,
      ];
      if (page.feedback_by_run) {
        feedbackByRun.value = { ...page.feedback_by_run, ...feedbackByRun.value };
      }
      hasMoreMessages.value = page.has_more;
      nextBeforeSequence.value = page.next_before_sequence;
    } catch (error) {
      if (session.value?.conversation_id === current.conversation_id) {
        errorMessage.value = errorText(error, "更早消息加载失败");
      }
    } finally {
      loadingOlder.value = false;
    }
  }

  async function sendMessage(
    content: string,
    files: File[],
    slashTarget: SlashTarget | null,
  ): Promise<void> {
    const current = session.value;
    if (!current || streaming.value) return;
    stopRecovery();
    const requestId = createClientId();
    errorMessage.value = "";
    streaming.value = true;
    runState.value = "running";
    pendingAsk.value = null;
    const controller = new AbortController();
    activeController = controller;

    let attachments: ChatAttachment[] = [];
    const activeAgentKey = boundAgentKey.value || selectedAgentKey.value || "";
    try {
      attachments = files.length
        ? await Promise.all(
            files.map(async (file) => {
              const attachment = await uploadAttachment(
                current,
                requestId,
                file,
                activeAgentKey,
                controller.signal,
              );
              return {
                ...attachment,
                preview_url: attachmentUrl(current, attachment.attachment_id),
              };
            }),
          )
        : [];

      if (
        controller.signal.aborted ||
        session.value?.conversation_id !== current.conversation_id
      ) {
        return;
      }

      messages.value.push({
        message_id: requestId,
        conversation_id: current.conversation_id,
        role: "user",
        kind: "input",
        content,
        payload: {
          attachments,
          ...(slashTarget ? { slash_target: slashTarget } : {}),
        },
        run_id: "",
        request_id: requestId,
        created_at: new Date().toISOString(),
        transient: true,
      });

      await streamChat({
        session: current,
        content,
        attachmentIds: attachments.map((item) => item.attachment_id),
        requestId,
        slashTarget,
        agentKey: boundAgentKey.value || selectedAgentKey.value || undefined,
        signal: controller.signal,
        onEvent: (event) => {
          if (session.value?.conversation_id === current.conversation_id) {
            applyStreamEvent(event);
          }
        },
      });
      if (session.value?.conversation_id === current.conversation_id) {
        await refreshAuthoritativeState();
      }
    } catch (error) {
      if (
        !isAbortError(error) &&
        !controller.signal.aborted &&
        session.value?.conversation_id === current.conversation_id
      ) {
        errorMessage.value = errorText(error, "消息发送失败");
        appendErrorMessage(errorMessage.value, requestId);
      }
    } finally {
      if (activeController === controller) {
        activeController = null;
      }
      if (session.value?.conversation_id === current.conversation_id) {
        streaming.value = false;
        if (runState.value === "running") runState.value = "completed";
        scheduleRecovery();
      }
    }
  }

  async function submitAsk(
    answers: Record<string, string | string[]>,
    status: "answered" | "skipped",
  ): Promise<void> {
    const current = session.value;
    const ask = pendingAsk.value;
    if (!current || !ask || streaming.value) return;
    stopRecovery();
    const requestId = createClientId();
    pendingAsk.value = null;
    errorMessage.value = "";
    streaming.value = true;
    runState.value = "running";
    const controller = new AbortController();
    activeController = controller;
    try {
      await answerAsk({
        session: current,
        askId: ask.askId,
        answers,
        status,
        requestId,
        signal: controller.signal,
        onEvent: (event) => {
          if (session.value?.conversation_id === current.conversation_id) {
            applyStreamEvent(event);
          }
        },
      });
      if (session.value?.conversation_id === current.conversation_id) {
        await refreshAuthoritativeState();
      }
    } catch (error) {
      if (
        !isAbortError(error) &&
        !controller.signal.aborted &&
        session.value?.conversation_id === current.conversation_id
      ) {
        errorMessage.value = errorText(error, "补充信息提交失败");
        pendingAsk.value = ask;
        runState.value = "waiting_input";
      }
    } finally {
      if (activeController === controller) {
        activeController = null;
      }
      if (session.value?.conversation_id === current.conversation_id) {
        streaming.value = false;
        if (runState.value === "running") {
          runState.value = pendingAsk.value ? "waiting_input" : "completed";
        }
        scheduleRecovery();
      }
    }
  }

  async function interrupt(): Promise<void> {
    const current = session.value;
    if (!current) return;
    activeController?.abort();
    activeController = null;
    stopRecovery();
    try {
      await interruptConversation(current);
      runState.value = "cancelled";
      pendingAsk.value = null;
    } catch (error) {
      errorMessage.value = errorText(error, "停止输出失败");
    } finally {
      streaming.value = false;
    }
  }


  function reset(): void {
    bootstrapSeq += 1;
    agentSelectSeq += 1;
    stopRecovery();
    activeController?.abort();
    activeController = null;
    session.value = null;
    messages.value = [];
    rawTargets.value = [];
    availableAgents.value = [];
    selectedAgentKey.value = "";
    boundAgentKey.value = "";
    boundAgentName.value = "";
    feedbackByRun.value = {};
    pendingAsk.value = null;
    runState.value = null;
    lastAutoTitle.value = null;
    loading.value = false;
    loadingOlder.value = false;
    streaming.value = false;
    errorMessage.value = "";
    hasMoreMessages.value = false;
    nextBeforeSequence.value = null;
  }

  async function refreshAuthoritativeState(): Promise<void> {
    const current = session.value;
    if (!current) return;
    const [messageResult, stateResult] = await Promise.allSettled([
      getMessages(current),
      getConversationState(current),
    ]);
    if (session.value?.conversation_id !== current.conversation_id) return;
    if (messageResult.status === "fulfilled") applyMessagePage(messageResult.value);
    if (stateResult.status === "fulfilled") {
      runState.value = stateResult.value.run_state;
      pendingAsk.value = pendingAskFromPayload(stateResult.value.pending_ask);
    }
  }

  function applyMessagePage(page: MessagePage): void {
    messages.value = page.messages;
    hasMoreMessages.value = page.has_more;
    nextBeforeSequence.value = page.next_before_sequence;
    runState.value = page.run_state;
    pendingAsk.value = pendingAskFromPayload(page.pending_ask);
    if (page.agent_key) {
      boundAgentKey.value = page.agent_key;
      boundAgentName.value = page.agent_name || page.agent_key;
      selectedAgentKey.value = page.agent_key;
    }
    if (page.feedback_by_run) {
      feedbackByRun.value = { ...feedbackByRun.value, ...page.feedback_by_run };
    }
  }

  function applyStreamEvent(streamEvent: StreamEvent): void {
    const current = session.value;
    if (!current || streamEvent.event === "done") return;
    const data = streamEvent.data;
    const messageId = stringValue(data.message_id) || createClientId();
    const requestId = stringValue(data.request_id);
    const conversationId = stringValue(data.conversation_id) || current.conversation_id;
    const base = {
      message_id: messageId,
      conversation_id: conversationId,
      run_id: stringValue(data.run_id),
      request_id: requestId,
      created_at: new Date().toISOString(),
      transient: true,
    };

    if (streamEvent.event === "assistant_delta") {
      upsertAssistant({ ...base, content: stringValue(data.content) }, true);
      return;
    }
    if (streamEvent.event === "assistant_intermediate") {
      upsertAssistant({ ...base, content: stringValue(data.content) }, false, true);
      return;
    }
    if (streamEvent.event === "assistant_final") {
      upsertAssistant({ ...base, content: stringValue(data.content) }, false);
      return;
    }
    if (streamEvent.event === "tool_use") {
      const call = recordValue(data.call);
      messages.value.push({
        ...base,
        role: "assistant",
        kind: "tool_use",
        content: stringValue(data.assistant_text),
        payload: {
          tool_call_id: stringValue(call.tool_call_id),
          tool_name: stringValue(call.name),
          arguments: recordValue(call.arguments),
        },
      });
      return;
    }
    if (streamEvent.event === "tool_result") {
      const call = recordValue(data.call);
      const { result, isError } = normalizeToolResultEvent(data.result);
      messages.value.push({
        ...base,
        role: "tool",
        kind: "tool_result",
        content: stringValue(result.error),
        payload: {
          tool_call_id: stringValue(call.tool_call_id),
          tool_name: stringValue(call.name),
          result,
          is_error: isError,
        },
      });
      return;
    }
    if (streamEvent.event === "ask_requested") {
      const call = recordValue(data.call);
      const payload = {
        ask_id: stringValue(data.ask_id),
        tool_call_id: stringValue(call.tool_call_id),
        questions: data.questions,
        timeout_seconds: numberValue(data.timeout_seconds),
      };
      messages.value.push({
        ...base,
        role: "assistant",
        kind: "ask",
        content: "",
        payload,
      });
      pendingAsk.value = pendingAskFromPayload(payload);
      runState.value = "waiting_input";
      return;
    }
    if (streamEvent.event === "subagent_event" || streamEvent.event === "subagent") {
      const childConversationId = stringValue(data.child_conversation_id);
      const parentToolMessageId = stringValue(data.parent_tool_message_id);
      if (childConversationId) {
        let idx = parentToolMessageId
          ? messages.value.findIndex((m) => m.message_id === parentToolMessageId)
          : -1;
        if (idx < 0) {
          for (let i = messages.value.length - 1; i >= 0; i -= 1) {
            const candidate = messages.value[i];
            if (
              candidate.kind === "tool_use"
              && stringValue(candidate.payload.tool_name) === "delegate_agent"
              && !stringValue(candidate.payload.child_conversation_id)
            ) {
              idx = i;
              break;
            }
          }
        }
        if (idx >= 0) {
          const target = messages.value[idx];
          messages.value[idx] = {
            ...target,
            payload: { ...target.payload, child_conversation_id: childConversationId },
          };
        }
      }
      return;
    }
    if (streamEvent.event === "conversation_title_updated") {
      const title = stringValue(data.title).trim();
      if (title) {
        lastAutoTitle.value = { conversationId: current.conversation_id, title };
      }
      return;
    }
    if (streamEvent.event === "image_analysis") {
      const phase = stringValue(data.phase);
      const existingIdx = messages.value.findIndex(
        (m) => m.kind === "image_analysis" && m.request_id === requestId,
      );
      const fallbackContent =
        phase === "started"
          ? "正在识别图片内容…"
          : phase === "failed"
            ? "图片识别失败"
            : phase === "cancelled"
              ? "已取消图片识别"
              : "已完成图片识别";
      const nextMsg: ChatMessage = {
        ...base,
        role: "system",
        kind: "image_analysis",
        content: stringValue(data.content) || stringValue(data.display_content) || fallbackContent,
        payload: { phase },
      };
      if (existingIdx >= 0) {
        messages.value[existingIdx] = nextMsg;
      } else {
        messages.value.push(nextMsg);
      }
      return;
    }
    if (streamEvent.event === "memory_compaction") {
      const phase = stringValue(data.phase);
      const compactionId = stringValue(data.compaction_id);
      if (phase === "cancelled") {
        messages.value = messages.value.filter(
          (message) => stringValue(message.payload.compaction_id) !== compactionId,
        );
        return;
      }
      messages.value.push({
        ...base,
        role: "system",
        kind: "memory_compaction",
        content: stringValue(data.content),
        payload: { phase, compaction_id: compactionId },
      });
      return;
    }
    if (streamEvent.event === "error") {
      const message = stringValue(data.message) || "智能体执行失败。";
      appendErrorMessage(
        message,
        requestId,
        messageId,
        stringValue(data.code),
        stringValue(data.error_id),
      );
    }
  }

  function upsertAssistant(
    base: Pick<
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
  ): void {
    const index = messages.value.findIndex((message) => message.message_id === base.message_id);
    if (index >= 0) {
      const current = messages.value[index];
      messages.value[index] = {
        ...current,
        content: append ? `${current.content}${base.content}` : base.content,
        payload: { final: !append, llm_ignore: intermediate },
      };
      return;
    }
    messages.value.push({
      ...base,
      role: "assistant",
      kind: "assistant",
      payload: { final: !append, llm_ignore: intermediate },
    });
  }

  function appendErrorMessage(
    content: string,
    requestId: string,
    messageId = createClientId(),
    code = "",
    errorId = "",
  ): void {
    messages.value.push({
      message_id: messageId,
      conversation_id: session.value?.conversation_id ?? "",
      role: "assistant",
      kind: "error",
      content,
      payload: {
        error: content,
        ...(code ? { code } : {}),
        ...(errorId ? { error_id: errorId } : {}),
      },
      run_id: "",
      request_id: requestId,
      created_at: new Date().toISOString(),
      transient: true,
    });
  }

  onBeforeUnmount(() => { stopRecovery(); activeController?.abort(); });

  return {
    session,
    messages,
    targets,
    availableAgents,
    activeAgent,
    selectedAgentKey,
    boundAgentKey,
    boundAgentName,
    feedbackOptions,
    feedbackByRun,
    lastAutoTitle,
    capabilities,
    imageSupportStatus,
    pendingAsk,
    runState,
    loading,
    loadingOlder,
    streaming,
    errorMessage,
    hasMoreMessages,
    bootstrap,
    selectAgent,
    submitFeedback,
    refreshCatalogs,
    loadOlderMessages,
    sendMessage,
    submitAsk,
    interrupt,
    reset,
  };
}

function pendingAskFromPayload(payload: Record<string, unknown> | null): PendingAsk | null {
  if (!payload) return null;
  const askId = stringValue(payload.ask_id);
  const questions = questionList(payload.questions);
  if (!askId || !questions.length) return null;
  return {
    askId,
    toolCallId: stringValue(payload.tool_call_id),
    questions,
    timeoutSeconds: numberValue(payload.timeout_seconds),
    expiresAt: stringValue(payload.expires_at) || undefined,
  };
}

function questionList(value: unknown): AskQuestion[] {
  if (!Array.isArray(value)) return [];
  return value.map((item) => {
    const question = recordValue(item);
    return {
      question: stringValue(question.question),
      header: stringValue(question.header),
      multiSelect: question.multiSelect === true,
      options: Array.isArray(question.options)
        ? question.options.map((option) => {
            const entry = recordValue(option);
            return {
              label: stringValue(entry.label),
              description: stringValue(entry.description),
              preview: entry.preview === null ? null : stringValue(entry.preview),
            };
          })
        : [],
    };
  });
}

function recordValue(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function stringValue(value: unknown): string {
  return typeof value === "string" ? value : value == null ? "" : String(value);
}

function numberValue(value: unknown): number {
  return typeof value === "number" ? value : Number(value || 0);
}

function errorText(error: unknown, fallback: string): string {
  if (error instanceof ApiError && error.code) return `${error.message}（${error.code}）`;
  return error instanceof Error && error.message ? error.message : fallback;
}

function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}

function unique(values: string[]): string[] {
  return [...new Set(values.filter(Boolean))];
}

function createClientId(): string {
  return globalThis.crypto?.randomUUID?.() ?? `req-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}
