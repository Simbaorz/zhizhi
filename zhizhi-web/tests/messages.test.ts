import assert from "node:assert/strict";
import { describe, it } from "node:test";

import type { ChatMessage, RunTimingView } from "../src/types.ts";
import {
  buildDisplayMessages,
  formatDurationCompact,
  formatRunTimingSummary,
  formatRunTimingTooltip,
  normalizeToolResultEvent,
  slashTargetPresentation,
  timingOwnerMessageIds,
  upsertAskStreamMessage,
  upsertAssistantStreamMessage,
  upsertErrorStreamMessage,
  upsertImageAnalysisStreamMessage,
  upsertMemoryCompactionStreamMessage,
  upsertToolResultStreamMessage,
  upsertToolUseStreamMessage,
} from "../src/utils/messages.ts";

function message(kind: ChatMessage["kind"], payload: Record<string, unknown>): ChatMessage {
  return {
    message_id: `${kind}-${Math.random()}`,
    conversation_id: "c1",
    role: kind === "tool_result" ? "tool" : "assistant",
    kind,
    content: "",
    payload,
    run_id: "run1",
    request_id: "req1",
  };
}

describe("buildDisplayMessages", () => {
  it("unwraps live tool envelopes and preserves errors", () => {
    assert.deepEqual(normalizeToolResultEvent({ output: { row_count: 1, rows: [[1]] }, is_error: false }), { result: { row_count: 1, rows: [[1]] }, isError: false });
    assert.equal(normalizeToolResultEvent({ output: { error: "failed" }, is_error: true }).isError, true);
  });
  it("hides runtime meta while preserving genuine user text", () => {
    const text = "<system-reminder>user supplied text</system-reminder>";
    const display = buildDisplayMessages([
      { ...message("meta", { is_meta: true }), role: "user", content: "internal context" },
      { ...message("input", {}), role: "user", content: text },
      { ...message("assistant", {}), content: "   " },
    ]);
    assert.deepEqual(display.map(item => item.content), [text]);
  });

  it("merges results that precede tool-use rows in paged history", () => {
    const display = buildDisplayMessages([
      message("tool_result", { tool_call_id: "c1", tool_name: "read", result: { content: "ok" } }),
      message("tool_use", { tool_call_id: "c1", tool_name: "read" }),
    ]);
    assert.equal(display.length, 1);
    assert.deepEqual(display[0].payload.tool_result, { content: "ok" });
  });

  it("combines matching tool use and result rows", () => {
    const display = buildDisplayMessages([
      message("tool_use", { tool_call_id: "call1", tool_name: "read", arguments: { path: "a" } }),
      message("tool_result", { tool_call_id: "call1", tool_name: "read", result: { ok: true } }),
    ]);

    assert.equal(display.length, 1);
    assert.deepEqual(display[0].payload.tool_result, { ok: true });
  });

  it("keeps ask_user represented by the dedicated ask message", () => {
    const display = buildDisplayMessages([
      message("tool_use", { tool_call_id: "ask1", tool_name: "ask_user" }),
      message("ask", { ask_id: "a1", questions: [{ question: "继续吗？" }] }),
    ]);

    assert.deepEqual(display.map((entry) => entry.kind), ["ask"]);
  });

  it("preserves delegate_agent child_conversation_id and formats subagent slash targets", () => {
    const display = buildDisplayMessages([
      message("tool_use", {
        tool_call_id: "del1",
        tool_name: "delegate_agent",
        child_conversation_id: "child-conv-1",
      }),
      message("tool_result", {
        tool_call_id: "del1",
        tool_name: "delegate_agent",
        result: { status: "completed", content: "done" },
      }),
    ]);

    assert.equal(display.length, 1);
    assert.equal(display[0].payload.child_conversation_id, "child-conv-1");
    assert.deepEqual(
      slashTargetPresentation({ kind: "subagent", asset_key: "orders", name: "订单专员" }),
      { kind: "subagent", name: "订单专员", label: "子智能体" },
    );
  });

  it("formats per-run timing summaries, tooltips, and assigns timing owners", () => {
    assert.equal(formatDurationCompact(450), "450ms");
    assert.equal(formatDurationCompact(1850), "1.9s");
    assert.equal(formatDurationCompact(75_000), "1分钟15秒");

    const exact: RunTimingView = {
      status: "completed",
      duration_ms: 2350,
      approximate: false,
      timing: {
        duration_ms: 2350,
        prepare_ms: 120,
        image_analysis_ms: 0,
        compaction_ms: 0,
        ttft_ms: 600,
        llm_ms: 1500,
        llm_calls: 2,
        tool_ms: 730,
        tool_calls: 1,
        wall_ms: 12_400,
      },
    };
    assert.equal(formatRunTimingSummary(exact), "耗时 2.4s");
    const tooltip = formatRunTimingTooltip(exact);
    assert.match(tooltip, /总耗时 2\.4s/);
    assert.match(tooltip, /首字 600ms/);
    assert.match(tooltip, /模型 1\.5s（2次）/);
    assert.match(tooltip, /工具 730ms（1次）/);
    assert.match(tooltip, /含等待总跨度 12\.4s/);

    const approx: RunTimingView = {
      status: "completed",
      duration_ms: 3000,
      approximate: true,
      timing: null,
    };
    assert.equal(formatRunTimingSummary(approx), "耗时约 3.0s");
    assert.match(formatRunTimingTooltip(approx), /历史近似耗时/);

    const finalMsg = { ...message("assistant", { final: true }), message_id: "m-final", content: "ok" };
    const errMsg = { ...message("error", { code: "model_timeout" }), message_id: "m-err", run_id: "run2" };
    const runningMsg = { ...message("assistant", { final: true }), message_id: "m-running", run_id: "run3" };
    const owners = timingOwnerMessageIds([finalMsg, errMsg, runningMsg], {
      run1: exact,
      run2: { status: "failed", duration_ms: 800 },
      run3: { status: "running", duration_ms: 100 },
    });
    assert.equal(owners.has("m-final"), true);
    assert.equal(owners.has("m-err"), true);
    assert.equal(owners.has("m-running"), false);
  });

  it("deduplicates replayed stream events over persisted DB history without doubling text or bubbles", () => {
    const persistedAssistant: ChatMessage = {
      message_id: "m-a1",
      conversation_id: "c1",
      role: "assistant",
      kind: "assistant",
      content: "完整回答",
      payload: { final: true },
      run_id: "run1",
      request_id: "req1",
      transient: false,
    };
    // Replaying an earlier delta against a persisted final message must be a no-op
    let list = upsertAssistantStreamMessage(
      [persistedAssistant],
      {
        message_id: "m-a1",
        conversation_id: "c1",
        run_id: "run1",
        request_id: "req1",
        created_at: "",
        transient: true,
        content: "完整",
      },
      true,
    );
    assert.equal(list.length, 1);
    assert.equal(list[0].content, "完整回答");
    assert.equal(list[0].payload.final, true);

    // Replaying tool_use / tool_result / ask / error must upsert in place without duplicating keys
    const toolUseMsg: ChatMessage = {
      ...message("tool_use", { tool_call_id: "tc-1", tool_name: "read", child_conversation_id: "child-1" }),
      message_id: "m-tu1",
      transient: false,
    };
    list = upsertToolUseStreamMessage([toolUseMsg], { ...toolUseMsg, payload: { tool_call_id: "tc-1", tool_name: "read" }, transient: true });
    assert.equal(list.length, 1);
    assert.equal(list[0].payload.child_conversation_id, "child-1");

    const toolResMsg: ChatMessage = { ...message("tool_result", { tool_call_id: "tc-1", result: { ok: true } }), message_id: "m-tr1", transient: false };
    list = upsertToolResultStreamMessage([toolResMsg], { ...toolResMsg, message_id: "m-tr1-dup", transient: true });
    assert.equal(list.length, 1);

    const askMsg: ChatMessage = { ...message("ask", { ask_id: "ask-1", tool_call_id: "tc-ask" }), message_id: "m-ask1", transient: false };
    list = upsertAskStreamMessage([askMsg], { ...askMsg, message_id: "m-ask1-dup", transient: true });
    assert.equal(list.length, 1);

    const errMsg: ChatMessage = { ...message("error", { code: "model_timeout" }), message_id: "m-err1", content: "超时", transient: false };
    list = upsertErrorStreamMessage([errMsg], { ...errMsg, message_id: "m-err1-dup", transient: true });
    assert.equal(list.length, 1);

    // Completed image analysis and memory compaction must not downgrade back to started on replay
    const doneImg: ChatMessage = { ...message("image_analysis", { phase: "completed" }), message_id: "m-img1", content: "已识别", transient: false };
    list = upsertImageAnalysisStreamMessage([doneImg], { ...doneImg, payload: { phase: "started" }, content: "正在识别", transient: true });
    assert.equal(list.length, 1);
    assert.equal(list[0].payload.phase, "completed");

    const doneCompact: ChatMessage = { ...message("memory_compaction", { phase: "completed", compaction_id: "cmp-1" }), message_id: "m-cmp1", transient: false };
    list = upsertMemoryCompactionStreamMessage([doneCompact], { ...doneCompact, message_id: "m-cmp1-start", payload: { phase: "started", compaction_id: "cmp-1" }, transient: true });
    assert.equal(list.length, 1);
    assert.equal(list[0].payload.phase, "completed");

    // Cancelled memory_compaction with missing compaction_id must never wipe other messages
    const kept = upsertMemoryCompactionStreamMessage(
      [persistedAssistant, doneCompact],
      { ...doneCompact, payload: { phase: "cancelled", compaction_id: "" } },
    );
    assert.equal(kept.length, 2);
  });
});
