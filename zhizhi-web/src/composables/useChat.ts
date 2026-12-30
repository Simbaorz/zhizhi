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
  resumeChatStream,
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
  RunTimingSummary,
  RunTimingView,
  SlashCandidate,
  SlashTarget,
  StreamEvent,
  TurnFeedbackOptions,
  TurnFeedbackRecord,
} from "@/types";
import {
  normalizeToolResultEvent,
  upsertAskStreamMessage,
  upsertAssistantStreamMessage,
  upsertErrorStreamMessage,
  upsertImageAnalysisStreamMessage,
  upsertMemoryCompactionStreamMessage,
  upsertToolResultStreamMessage,
  upsertToolUseStreamMessage,
} from "@/utils/messages";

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
  const runTimings = ref<Record<string, RunTimingView>>({});
  const lastAutoTitle = ref<{ conversationId: string; title: string } | null>(null);
  const pendingTitleRefresh = ref<{ conversationId: string; seq: number } | null>(null);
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
  let cancelTimingRetryTimer: ReturnType<typeof setTimeout> | null = null;
  let bootstrapSeq = 0;
  let agentSelectSeq = 0;
  let turnSeq = 0;
  let titlePendingSeq = 0;

  function isCurrentTurn(
    current: AgentSession,
    expectedBoot: number,
    expectedTurn: number,
  ): boolean {
    return (
      expectedBoot === bootstrapSeq
      && expectedTurn === turnSeq
      && session.value?.conversation_id === current.conversation_id
    );
  }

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
    if (cancelTimingRetryTimer !== null) clearTimeout(cancelTimingRetryTimer);
    cancelTimingRetryTimer = null;
  }

  function scheduleRecovery(): void {
    stopRecovery();
    const current = session.value;
    if (!current || streaming.value || !["pending", "running"].includes(runState.value ?? "")) return;
    const expectedBoot = bootstrapSeq;
    const expectedTurn = turnSeq;
    recoveryTimer = setTimeout(async () => {
      recoveryTimer = null;
      if (!isCurrentTurn(current, expectedBoot, expectedTurn)) return;
      const synced = await refreshAuthoritativeState(expectedBoot, expectedTurn);
      if (synced && isCurrentTurn(current, expectedBoot, expectedTurn)) {
        errorMessage.value = "";
      }
      if (isCurrentTurn(current, expectedBoot, expectedTurn)) scheduleRecovery();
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
    turnSeq += 1;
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
    runTimings.value = {};
    pendingAsk.value = null;
    runState.value = null;
    lastAutoTitle.value = null;
    pendingTitleRefresh.value = null;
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
      const msgState =
        messagesResult.status === "fulfilled" ? messagesResult.value.run_state : null;
      const nextState = stateResult.value.run_state;
      const tornCompleted =
        messagesResult.status === "fulfilled"
        && ["pending", "running"].includes(msgState ?? "")
        && !["pending", "running"].includes(nextState ?? "");
      if (tornCompleted) {
        try {
          const freshPage = await getMessages(nextSession);
          if (seq !== bootstrapSeq || session.value?.conversation_id !== nextSession.conversation_id) {
            return;
          }
          applyMessagePage(freshPage);
        } catch {
          runState.value = nextState;
          pendingAsk.value = pendingAskFromPayload(stateResult.value.pending_ask);
        }
      } else {
        runState.value = nextState;
        pendingAsk.value = pendingAskFromPayload(stateResult.value.pending_ask);
      }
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
    if (
      stateResult.status === "fulfilled"
      && stateResult.value.run_id
      && ["pending", "running"].includes(stateResult.value.run_state ?? "")
    ) {
      void attachRunningStream(nextSession, stateResult.value.run_id, seq);
    } else {
      scheduleRecovery();
    }
  }

  async function attachRunningStream(
    current: AgentSession,
    runId: string,
    expectedBootstrapSeq: number,
  ): Promise<void> {
    if (
      streaming.value
      || expectedBootstrapSeq !== bootstrapSeq
      || session.value?.conversation_id !== current.conversation_id
    ) {
      return;
    }
    stopRecovery();
    const expectedTurn = ++turnSeq;
    streaming.value = true;
    const controller = new AbortController();
    activeController = controller;
    let sawTerminal = false;
    let sawResync = false;
    let sawError = false;
    let lastEventId = "";
    const handleEvent = (event: StreamEvent) => {
      if (!isCurrentTurn(current, expectedBootstrapSeq, expectedTurn)) return;
      if (event.id) lastEventId = event.id;
      if (event.event === "done") sawTerminal = true;
      if (event.event === "resync_required") sawResync = true;
      if (event.event === "error") sawError = true;
      applyStreamEvent(event);
    };
    try {
      const outcome = await consumeWithResume(
        (onEvent) =>
          resumeChatStream({
            session: current,
            runId,
            afterId: lastEventId || undefined,
            signal: controller.signal,
            onEvent,
          }),
        {
          session: current,
          getRunId: () => runId,
          getLastEventId: () => lastEventId,
          isDone: () => sawTerminal || sawResync || sawError,
          signal: controller.signal,
          onEvent: handleEvent,
        },
      );
      if (isCurrentTurn(current, expectedBootstrapSeq, expectedTurn) && !controller.signal.aborted) {
        const synced = await refreshAuthoritativeState(expectedBootstrapSeq, expectedTurn);
        if (
          !synced
          && (!outcome.completed || sawResync)
          && isCurrentTurn(current, expectedBootstrapSeq, expectedTurn)
        ) {
          errorMessage.value = errorText(outcome.error, "连接已中断，正在等待重新同步");
          runState.value = "running";
        }
      }
    } catch (error) {
      if (
        !isAbortError(error)
        && !controller.signal.aborted
        && isCurrentTurn(current, expectedBootstrapSeq, expectedTurn)
      ) {
        const synced = await refreshAuthoritativeState(expectedBootstrapSeq, expectedTurn);
        if (!synced && isCurrentTurn(current, expectedBootstrapSeq, expectedTurn)) {
          errorMessage.value = errorText(error, "流式连接中断，正在重试同步");
          runState.value = "running";
        }
      }
    } finally {
      if (activeController === controller) activeController = null;
      if (isCurrentTurn(current, expectedBootstrapSeq, expectedTurn)) {
        streaming.value = false;
        scheduleRecovery();
      }
    }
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

  let feedbackOptionsInFlight: Promise<void> | null = null;

  async function ensureFeedbackOptions(): Promise<void> {
    if (feedbackOptions.value) return;
    if (feedbackOptionsInFlight) {
      await feedbackOptionsInFlight;
      return;
    }
    feedbackOptionsInFlight = getFeedbackOptions()
      .then((options) => {
        feedbackOptions.value = options;
      })
      .catch(() => {
        // Keep optional feedback options non-blocking when fetch fails.
      })
      .finally(() => {
        feedbackOptionsInFlight = null;
      });
    await feedbackOptionsInFlight;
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
      mergeRunTimings(page.run_timings, true);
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
    const expectedBoot = bootstrapSeq;
    const expectedTurn = ++turnSeq;
    const requestId = createClientId();
    errorMessage.value = "";
    streaming.value = true;
    runState.value = "running";
    pendingAsk.value = null;
    const controller = new AbortController();
    activeController = controller;
    let streamCompleted = false;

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
        controller.signal.aborted
        || !isCurrentTurn(current, expectedBoot, expectedTurn)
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

      let streamRunId = "";
      let lastEventId = "";
      let sawTerminal = false;
      let sawResync = false;
      let sawError = false;
      const handleEvent = (event: StreamEvent) => {
        if (!isCurrentTurn(current, expectedBoot, expectedTurn)) return;
        if (event.id) lastEventId = event.id;
        const rid = stringValue(event.data.run_id);
        if (rid) streamRunId = rid;
        if (event.event === "done") sawTerminal = true;
        if (event.event === "resync_required") sawResync = true;
        if (event.event === "error") sawError = true;
        applyStreamEvent(event);
      };

      const outcome = await consumeWithResume(
        (onEvent) =>
          streamChat({
            session: current,
            content,
            attachmentIds: attachments.map((item) => item.attachment_id),
            requestId,
            slashTarget,
            agentKey: boundAgentKey.value || selectedAgentKey.value || undefined,
            signal: controller.signal,
            onEvent,
          }),
        {
          session: current,
          getRunId: () => streamRunId,
          getLastEventId: () => lastEventId,
          isDone: () => sawTerminal || sawResync || sawError,
          signal: controller.signal,
          onEvent: handleEvent,
        },
      );
      streamCompleted = outcome.completed && !sawResync;
      if (!isCurrentTurn(current, expectedBoot, expectedTurn) || controller.signal.aborted) {
        return;
      }
      const synced = await refreshAuthoritativeState(expectedBoot, expectedTurn);
      if (!isCurrentTurn(current, expectedBoot, expectedTurn)) return;
      if (!outcome.completed && !outcome.sawAnyEvent) {
        if (!synced) {
          if (outcome.error) throw outcome.error;
          errorMessage.value = "网络连接中断，正在等待恢复同步";
          runState.value = "running";
          return;
        }
        if (
          !["pending", "running", "waiting_input"].includes(runState.value ?? "")
          && !messages.value.some((m) => m.request_id === requestId && !m.transient)
        ) {
          throw outcome.error ?? new Error("消息流提前断开，请重新发送");
        }
        return;
      }
      if ((!outcome.completed || sawResync) && !synced) {
        errorMessage.value = errorText(
          outcome.error,
          sawResync ? "连接已重置，正在等待恢复同步" : "网络连接中断，正在等待恢复同步",
        );
        runState.value = "running";
      }
    } catch (error) {
      if (
        !isAbortError(error)
        && !controller.signal.aborted
        && isCurrentTurn(current, expectedBoot, expectedTurn)
      ) {
        errorMessage.value = errorText(error, "消息发送失败");
        appendErrorMessage(errorMessage.value, requestId);
        runState.value = "failed";
      }
    } finally {
      if (activeController === controller) {
        activeController = null;
      }
      if (isCurrentTurn(current, expectedBoot, expectedTurn)) {
        streaming.value = false;
        if (streamCompleted && runState.value === "running") {
          runState.value = "completed";
        }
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
    const expectedBoot = bootstrapSeq;
    const expectedTurn = ++turnSeq;
    const requestId = createClientId();
    const clearedTiming = clearWaitingRunTiming(ask);
    pendingAsk.value = null;
    errorMessage.value = "";
    streaming.value = true;
    runState.value = "running";
    const controller = new AbortController();
    activeController = controller;
    let streamCompleted = false;
    try {
      let streamRunId = "";
      let lastEventId = "";
      let sawTerminal = false;
      let sawResync = false;
      let sawError = false;
      const handleEvent = (event: StreamEvent) => {
        if (!isCurrentTurn(current, expectedBoot, expectedTurn)) return;
        if (event.id) lastEventId = event.id;
        const rid = stringValue(event.data.run_id);
        if (rid) streamRunId = rid;
        if (event.event === "done") sawTerminal = true;
        if (event.event === "resync_required") sawResync = true;
        if (event.event === "error") sawError = true;
        applyStreamEvent(event);
      };
      const outcome = await consumeWithResume(
        (onEvent) =>
          answerAsk({
            session: current,
            askId: ask.askId,
            answers,
            status,
            requestId,
            signal: controller.signal,
            onEvent,
          }),
        {
          session: current,
          getRunId: () => streamRunId,
          getLastEventId: () => lastEventId,
          isDone: () => sawTerminal || sawResync || sawError,
          signal: controller.signal,
          onEvent: handleEvent,
        },
      );
      streamCompleted = outcome.completed && !sawResync;
      if (!isCurrentTurn(current, expectedBoot, expectedTurn) || controller.signal.aborted) {
        return;
      }
      const synced = await refreshAuthoritativeState(expectedBoot, expectedTurn);
      if (!isCurrentTurn(current, expectedBoot, expectedTurn)) return;
      if (!outcome.completed && !outcome.sawAnyEvent) {
        const refreshedAsk = pendingAsk.value as PendingAsk | null;
        if (
          !synced
          || (runState.value === "waiting_input" && refreshedAsk?.askId === ask.askId)
        ) {
          throw outcome.error ?? new Error("补充信息提交中断，请重试");
        }
        return;
      }
      if ((!outcome.completed || sawResync) && !synced) {
        errorMessage.value = errorText(
          outcome.error,
          sawResync ? "连接已重置，正在等待恢复同步" : "网络连接中断，正在等待恢复同步",
        );
        runState.value = "running";
      }
    } catch (error) {
      if (
        !isAbortError(error)
        && !controller.signal.aborted
        && isCurrentTurn(current, expectedBoot, expectedTurn)
      ) {
        errorMessage.value = errorText(error, "补充信息提交失败");
        pendingAsk.value = ask;
        runState.value = "waiting_input";
        if (clearedTiming && !(clearedTiming.runId in runTimings.value)) {
          runTimings.value = {
            ...runTimings.value,
            [clearedTiming.runId]: clearedTiming.previous,
          };
        }
      }
    } finally {
      if (activeController === controller) {
        activeController = null;
      }
      if (isCurrentTurn(current, expectedBoot, expectedTurn)) {
        streaming.value = false;
        if (streamCompleted && runState.value === "running") {
          runState.value = pendingAsk.value ? "waiting_input" : "completed";
        }
        scheduleRecovery();
      }
    }
  }

  async function consumeWithResume(
    start: (onEvent: (event: StreamEvent) => void) => Promise<void>,
    opts: {
      session: AgentSession;
      getRunId: () => string;
      getLastEventId: () => string;
      isDone: () => boolean;
      signal: AbortSignal;
      onEvent: (event: StreamEvent) => void;
    },
  ): Promise<{ completed: boolean; sawAnyEvent: boolean; error: unknown }> {
    let lastError: unknown = null;
    let sawAnyEvent = false;
    const wrappedOnEvent = (event: StreamEvent) => {
      sawAnyEvent = true;
      opts.onEvent(event);
    };
    const syncSawAnyEvent = () => {
      if (opts.getLastEventId() || opts.getRunId() || opts.isDone()) {
        sawAnyEvent = true;
      }
    };
    try {
      await start(wrappedOnEvent);
      syncSawAnyEvent();
      if (opts.isDone() || opts.signal.aborted) {
        return { completed: true, sawAnyEvent, error: null };
      }
    } catch (err) {
      syncSawAnyEvent();
      if (isAbortError(err) || opts.signal.aborted) throw err;
      if (err instanceof ApiError && err.status >= 400 && err.status < 500) throw err;
      lastError = err;
    }
    const maxAttempts = 2;
    for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
      if (opts.signal.aborted || opts.isDone()) {
        syncSawAnyEvent();
        return { completed: true, sawAnyEvent, error: null };
      }
      const runId = opts.getRunId();
      const afterId = opts.getLastEventId();
      if (!runId && !afterId) {
        return { completed: false, sawAnyEvent, error: lastError };
      }
      await delayWithAbort(300 * (attempt + 1), opts.signal);
      if (opts.signal.aborted || opts.isDone()) {
        syncSawAnyEvent();
        return { completed: true, sawAnyEvent, error: null };
      }
      try {
        await resumeChatStream({
          session: opts.session,
          runId: runId || undefined,
          afterId: afterId || undefined,
          signal: opts.signal,
          onEvent: wrappedOnEvent,
        });
        syncSawAnyEvent();
        if (opts.isDone() || opts.signal.aborted) {
          return { completed: true, sawAnyEvent, error: null };
        }
      } catch (err) {
        syncSawAnyEvent();
        if (isAbortError(err) || opts.signal.aborted) throw err;
        if (err instanceof ApiError && err.status === 404) {
          return { completed: false, sawAnyEvent, error: null };
        }
        lastError = err;
      }
    }
    syncSawAnyEvent();
    return { completed: opts.isDone(), sawAnyEvent, error: lastError };
  }

  async function refreshCancelledRunTimings(
    current: AgentSession,
    expectedBootstrapSeq: number,
    expectedTurnSeq: number,
    attempt = 0,
  ): Promise<void> {
    try {
      const page = await getMessages(current);
      if (
        expectedBootstrapSeq !== bootstrapSeq
        || expectedTurnSeq !== turnSeq
        || session.value?.conversation_id !== current.conversation_id
      ) {
        return;
      }
      const requestRunIds = new Map<string, string>();
      for (const message of page.messages) {
        if (message.request_id && message.run_id) {
          requestRunIds.set(message.request_id, message.run_id);
        }
      }
      if (requestRunIds.size) {
        let updated = false;
        const nextMessages = messages.value.map((message) => {
          if (!message.run_id && message.request_id) {
            const resolvedRunId = requestRunIds.get(message.request_id);
            if (resolvedRunId) {
              updated = true;
              return { ...message, run_id: resolvedRunId };
            }
          }
          return message;
        });
        if (updated) messages.value = nextMessages;
      }
      if (!page.run_timings) return;
      const terminalTimings = Object.fromEntries(
        Object.entries(page.run_timings).filter(
          ([, value]) =>
            value.status !== "running"
            && value.status !== "pending"
            && value.status !== "waiting_input"
            && typeof value.duration_ms === "number",
        ),
      );
      mergeRunTimings(terminalTimings);
      if (attempt < 2) {
        let turnStart = 0;
        for (const [index, message] of messages.value.entries()) {
          if (message.kind === "input" && message.payload.llm_ignore !== true) {
            turnStart = index;
          }
        }
        const latestRunId = messages.value
          .slice(turnStart)
          .reverse()
          .find((message) => Boolean(message.run_id))?.run_id;
        const latestEntry = latestRunId ? page.run_timings[latestRunId] : undefined;
        const awaitingBackfill =
          !latestRunId
          || latestEntry === undefined
          || latestEntry.status === "pending"
          || latestEntry.status === "running"
          || (latestEntry.status === "cancelled"
            && (latestEntry.approximate === true || latestEntry.duration_ms === null));
        if (awaitingBackfill) {
          cancelTimingRetryTimer = setTimeout(() => {
            cancelTimingRetryTimer = null;
            void refreshCancelledRunTimings(
              current,
              expectedBootstrapSeq,
              expectedTurnSeq,
              attempt + 1,
            );
          }, 300);
        }
      }
    } catch {
      // Best-effort timing catch-up; cancellation state is already settled.
    }
  }

  async function interrupt(): Promise<void> {
    const current = session.value;
    if (!current) return;
    const expectedBoot = bootstrapSeq;
    const expectedTurn = ++turnSeq;
    activeController?.abort();
    activeController = null;
    stopRecovery();
    let shouldSyncCancelledTiming = false;
    try {
      const interrupted = await interruptConversation(current);
      if (!isCurrentTurn(current, expectedBoot, expectedTurn)) return;
      if (interrupted) {
        runState.value = "cancelled";
        pendingAsk.value = null;
        shouldSyncCancelledTiming = true;
      } else {
        if (runState.value === "running" || runState.value === "pending") {
          runState.value = null;
        }
        await refreshAuthoritativeState(expectedBoot, expectedTurn);
      }
    } catch (error) {
      if (isCurrentTurn(current, expectedBoot, expectedTurn)) {
        errorMessage.value = errorText(error, "停止输出失败");
      }
    } finally {
      if (isCurrentTurn(current, expectedBoot, expectedTurn)) {
        streaming.value = false;
        if (shouldSyncCancelledTiming) {
          void refreshCancelledRunTimings(current, expectedBoot, expectedTurn);
        } else {
          scheduleRecovery();
        }
      }
    }
  }


  function reset(): void {
    bootstrapSeq += 1;
    turnSeq += 1;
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
    runTimings.value = {};
    pendingAsk.value = null;
    runState.value = null;
    lastAutoTitle.value = null;
    pendingTitleRefresh.value = null;
    loading.value = false;
    loadingOlder.value = false;
    streaming.value = false;
    errorMessage.value = "";
    hasMoreMessages.value = false;
    nextBeforeSequence.value = null;
  }

  async function refreshAuthoritativeState(
    expectedBoot = bootstrapSeq,
    expectedTurn = turnSeq,
  ): Promise<boolean> {
    const current = session.value;
    if (!current) return false;
    try {
      const page = await getMessages(current);
      if (!isCurrentTurn(current, expectedBoot, expectedTurn)) return false;
      applyMessagePage(page);
      return true;
    } catch {
      return false;
    }
  }

  function mergeRunTimings(
    incoming?: Record<string, RunTimingView>,
    preferExisting = false,
  ): void {
    if (!incoming || !Object.keys(incoming).length) return;
    runTimings.value = preferExisting
      ? { ...incoming, ...runTimings.value }
      : { ...runTimings.value, ...incoming };
  }

  function clearWaitingRunTiming(
    ask: PendingAsk,
  ): { runId: string; previous: RunTimingView } | null {
    const askMessage = messages.value
      .slice()
      .reverse()
      .find(
        (message) =>
          message.kind === "ask"
          && (stringValue(message.payload.ask_id) === ask.askId
            || (ask.toolCallId && stringValue(message.payload.tool_call_id) === ask.toolCallId)),
      );
    const targetRunId =
      askMessage?.run_id
      || Object.entries(runTimings.value).find(([, value]) => value.status === "waiting_input")?.[0];
    if (!targetRunId || !(targetRunId in runTimings.value)) return null;
    const previous = runTimings.value[targetRunId];
    const next = { ...runTimings.value };
    delete next[targetRunId];
    runTimings.value = next;
    return { runId: targetRunId, previous };
  }

  function recordStreamTiming(data: Record<string, unknown>, fallbackStatus: string): void {
    const runId = stringValue(data.run_id);
    if (!runId) return;
    const timing = parseRunTimingSummary(data.timing);
    const durationMs =
      typeof data.duration_ms === "number" && Number.isFinite(data.duration_ms)
        ? Math.max(0, Math.round(data.duration_ms))
        : timing?.duration_ms ?? null;
    if (durationMs === null && !timing) return;
    const previous = runTimings.value[runId];
    const serverState = stringValue(data.run_state);
    const normalizedFallback =
      fallbackStatus === "running" || fallbackStatus === "pending"
        ? "completed"
        : fallbackStatus;
    const resolvedStatus =
      serverState
      || (previous?.status && (previous.status === "failed" || previous.status === "cancelled")
        ? previous.status
        : normalizedFallback || previous?.status || "completed");
    const isApproximate = data.approximate === true;
    const carryPreviousTiming =
      !isApproximate && previous?.timing && previous.duration_ms === durationMs
        ? previous.timing
        : null;
    runTimings.value = {
      ...runTimings.value,
      [runId]: {
        status: resolvedStatus,
        duration_ms: durationMs,
        approximate: isApproximate,
        started_at: previous?.started_at ?? null,
        finished_at: resolvedStatus === "waiting_input" ? null : new Date().toISOString(),
        timing: timing ?? carryPreviousTiming,
      },
    };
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
    mergeRunTimings(page.run_timings);
  }

  function applyStreamEvent(streamEvent: StreamEvent): void {
    const current = session.value;
    if (!current) return;
    if (streamEvent.event === "resync_required") return;
    if (streamEvent.event === "done") {
      const serverRunState = stringValue(streamEvent.data.run_state);
      if (serverRunState) {
        runState.value = serverRunState;
      }
      const doneStatus =
        serverRunState
        || (runState.value === "waiting_input" ? "waiting_input" : "completed");
      recordStreamTiming(streamEvent.data, doneStatus);
      if (streamEvent.data.title_pending === true) {
        pendingTitleRefresh.value = {
          conversationId: current.conversation_id,
          seq: ++titlePendingSeq,
        };
      }
      return;
    }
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
      messages.value = upsertAssistantStreamMessage(
        messages.value,
        { ...base, content: stringValue(data.content) },
        true,
      );
      return;
    }
    if (streamEvent.event === "assistant_intermediate") {
      messages.value = upsertAssistantStreamMessage(
        messages.value,
        { ...base, content: stringValue(data.content) },
        false,
        true,
      );
      return;
    }
    if (streamEvent.event === "assistant_final") {
      messages.value = upsertAssistantStreamMessage(
        messages.value,
        { ...base, content: stringValue(data.content) },
        false,
      );
      return;
    }
    if (streamEvent.event === "tool_use") {
      const call = recordValue(data.call);
      messages.value = upsertToolUseStreamMessage(messages.value, {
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
      messages.value = upsertToolResultStreamMessage(messages.value, {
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
      messages.value = upsertAskStreamMessage(messages.value, {
        ...base,
        role: "assistant",
        kind: "ask",
        content: "",
        payload,
      });
      recordStreamTiming(data, "waiting_input");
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
    if (
      streamEvent.event === "conversation_title_updated"
      || streamEvent.event === "conversation_title"
    ) {
      const title = stringValue(data.title).trim();
      if (title) {
        lastAutoTitle.value = { conversationId: current.conversation_id, title };
      }
      return;
    }
    if (streamEvent.event === "image_analysis") {
      const phase = stringValue(data.phase);
      const fallbackContent =
        phase === "started"
          ? "正在识别图片内容…"
          : phase === "failed"
            ? "图片识别失败"
            : phase === "cancelled"
              ? "已取消图片识别"
              : "已完成图片识别";
      messages.value = upsertImageAnalysisStreamMessage(messages.value, {
        ...base,
        role: "system",
        kind: "image_analysis",
        content: stringValue(data.content) || stringValue(data.display_content) || fallbackContent,
        payload: { phase },
      });
      return;
    }
    if (streamEvent.event === "memory_compaction") {
      const phase = stringValue(data.phase);
      const compactionId = stringValue(data.compaction_id);
      messages.value = upsertMemoryCompactionStreamMessage(messages.value, {
        ...base,
        role: "system",
        kind: "memory_compaction",
        content: stringValue(data.content),
        payload: { phase, compaction_id: compactionId },
      });
      return;
    }
    if (streamEvent.event === "error") {
      const errorCode = stringValue(data.code);
      const nextState = errorCode === "cancelled" ? "cancelled" : "failed";
      runState.value = nextState;
      recordStreamTiming(data, nextState);
      const message = stringValue(data.message) || "智能体执行失败。";
      appendErrorMessage(
        message,
        requestId,
        messageId,
        errorCode,
        stringValue(data.error_id),
        stringValue(data.run_id),
      );
    }
  }

  function appendErrorMessage(
    content: string,
    requestId: string,
    messageId = createClientId(),
    code = "",
    errorId = "",
    runId = "",
  ): void {
    messages.value = upsertErrorStreamMessage(messages.value, {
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
      run_id: runId,
      request_id: requestId,
      created_at: new Date().toISOString(),
      transient: true,
    });
  }

  onBeforeUnmount(() => {
    bootstrapSeq += 1;
    turnSeq += 1;
    stopRecovery();
    activeController?.abort();
  });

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
    runTimings,
    lastAutoTitle,
    pendingTitleRefresh,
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
    ensureFeedbackOptions,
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

function delayWithAbort(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) {
      resolve();
      return;
    }
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      resolve();
    };
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

function parseRunTimingSummary(value: unknown): RunTimingSummary | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const raw = value as Record<string, unknown>;
  if (typeof raw.duration_ms !== "number" || !Number.isFinite(raw.duration_ms)) return null;
  return {
    duration_ms: Math.max(0, Math.round(raw.duration_ms)),
    prepare_ms:
      typeof raw.prepare_ms === "number" && Number.isFinite(raw.prepare_ms)
        ? Math.max(0, Math.round(raw.prepare_ms))
        : 0,
    image_analysis_ms:
      typeof raw.image_analysis_ms === "number" && Number.isFinite(raw.image_analysis_ms)
        ? Math.max(0, Math.round(raw.image_analysis_ms))
        : 0,
    compaction_ms:
      typeof raw.compaction_ms === "number" && Number.isFinite(raw.compaction_ms)
        ? Math.max(0, Math.round(raw.compaction_ms))
        : 0,
    ttft_ms:
      typeof raw.ttft_ms === "number" && Number.isFinite(raw.ttft_ms)
        ? Math.max(0, Math.round(raw.ttft_ms))
        : null,
    llm_ms:
      typeof raw.llm_ms === "number" && Number.isFinite(raw.llm_ms)
        ? Math.max(0, Math.round(raw.llm_ms))
        : 0,
    llm_calls:
      typeof raw.llm_calls === "number" && Number.isFinite(raw.llm_calls)
        ? Math.max(0, Math.round(raw.llm_calls))
        : 0,
    tool_ms:
      typeof raw.tool_ms === "number" && Number.isFinite(raw.tool_ms)
        ? Math.max(0, Math.round(raw.tool_ms))
        : 0,
    tool_calls:
      typeof raw.tool_calls === "number" && Number.isFinite(raw.tool_calls)
        ? Math.max(0, Math.round(raw.tool_calls))
        : 0,
    wall_ms:
      typeof raw.wall_ms === "number" && Number.isFinite(raw.wall_ms)
        ? Math.max(0, Math.round(raw.wall_ms))
        : null,
  };
}

function unique(values: string[]): string[] {
  return [...new Set(values.filter(Boolean))];
}

function createClientId(): string {
  return globalThis.crypto?.randomUUID?.() ?? `req-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}
