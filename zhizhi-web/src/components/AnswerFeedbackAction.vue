<script lang="ts">
import { ref } from "vue";

const activePanelId = ref<string | null>(null);
let nextPanelId = 0;
</script>

<script setup lang="ts">
import { ElMessage } from "element-plus";
import { computed, nextTick, onBeforeUnmount, onMounted, ref as localRef, watch } from "vue";

import type { TurnFeedbackOptions } from "@/types";

const props = defineProps<{
  runId: string;
  submitted: boolean;
  options?: TurnFeedbackOptions | null;
  ensureOptions?: () => Promise<void>;
  submit?: (runId: string, errorTypes: string[], correctionText: string) => Promise<void>;
}>();

const TOOLTIP_DELAY_MS = 250;
const THANKS_DURATION_MS = 5000;
const VIEWPORT_EDGE = 12;
const POPOVER_GAP = 8;
const INFO_CARD_ESTIMATED_HEIGHT = 240;

const panelId = `answer-feedback-${++nextPanelId}`;
const errorTypeOptions = computed(() => props.options?.error_types ?? []);
const maxCorrectionLength = computed(() => props.options?.max_correction_length ?? 1000);
const maxErrorTypes = computed(() => props.options?.max_error_types ?? 10);

const anchorRef = localRef<HTMLElement | null>(null);
const triggerRef = localRef<HTMLButtonElement | null>(null);
const popoverRef = localRef<HTMLElement | null>(null);
const infoWrapRef = localRef<HTMLElement | null>(null);

const popoverStyle = localRef<Record<string, string>>({});
const infoBelow = localRef(false);
const tooltipVisible = localRef(false);
const infoHover = localRef(false);
const infoPinned = localRef(false);
const infoOpen = computed(() => infoPinned.value || infoHover.value);
const selectedTypes = localRef<string[]>([]);
const correctionText = localRef("");
const submitting = localRef(false);
const submitError = localRef("");
const showThankYou = localRef(false);
const duplicateSubmitted = localRef(false);

let tooltipTimer: ReturnType<typeof setTimeout> | null = null;
let thankYouTimer: ReturnType<typeof setTimeout> | null = null;
let unmounted = false;

const isSubmitted = computed(() => props.submitted || duplicateSubmitted.value);
const panelOpen = computed(() => activePanelId.value === panelId && !isSubmitted.value);
const tooltipText = computed(() =>
  isSubmitted.value
    ? "该条回答已反馈，不可重复反馈"
    : "认为这条回答不准？点击这里反馈错误类型",
);

watch(
  () => props.runId,
  () => {
    if (activePanelId.value === panelId) activePanelId.value = null;
    closeInfo();
    duplicateSubmitted.value = false;
    selectedTypes.value = [];
    correctionText.value = "";
    submitError.value = "";
    clearThankYou();
  },
);

watch(
  isSubmitted,
  (submittedState) => {
    if (submittedState && activePanelId.value === panelId) {
      activePanelId.value = null;
      closeInfo();
    }
  },
);

watch(panelOpen, (isOpen) => {
  if (isOpen) {
    updatePopoverPosition();
    void nextTick(() => updatePopoverPosition());
  }
});

watch([errorTypeOptions, submitError], () => {
  if (panelOpen.value) {
    void nextTick(() => updatePopoverPosition());
  }
});

function clearTooltipTimer(): void {
  if (tooltipTimer !== null) {
    clearTimeout(tooltipTimer);
    tooltipTimer = null;
  }
}

function clearThankYou(): void {
  if (thankYouTimer !== null) {
    clearTimeout(thankYouTimer);
    thankYouTimer = null;
  }
  showThankYou.value = false;
}

function onTriggerEnter(): void {
  if (panelOpen.value) return;
  clearTooltipTimer();
  tooltipTimer = setTimeout(() => {
    tooltipTimer = null;
    if (!panelOpen.value) tooltipVisible.value = true;
  }, TOOLTIP_DELAY_MS);
}

function onTriggerLeave(): void {
  clearTooltipTimer();
  tooltipVisible.value = false;
}

function updatePopoverPosition(): void {
  const trigger = triggerRef.value;
  if (!trigger || typeof window === "undefined") return;
  const rect = trigger.getBoundingClientRect();
  const panelEl = popoverRef.value;
  const maxAllowedWidth = Math.max(240, window.innerWidth - VIEWPORT_EDGE * 2);
  const panelWidth = Math.min(panelEl?.offsetWidth || 460, maxAllowedWidth);
  const panelHeight = panelEl?.offsetHeight || 340;

  const left = Math.max(
    VIEWPORT_EDGE,
    Math.min(rect.left, window.innerWidth - panelWidth - VIEWPORT_EDGE),
  );
  const spaceBelow = window.innerHeight - rect.bottom - VIEWPORT_EDGE - POPOVER_GAP;
  const spaceAbove = rect.top - VIEWPORT_EDGE - POPOVER_GAP;
  const placeAbove = spaceBelow < panelHeight && spaceAbove > spaceBelow;
  const rawTop = placeAbove ? rect.top - panelHeight - POPOVER_GAP : rect.bottom + POPOVER_GAP;
  const top = Math.max(
    VIEWPORT_EDGE,
    Math.min(rawTop, window.innerHeight - panelHeight - VIEWPORT_EDGE),
  );

  popoverStyle.value = {
    top: `${Math.round(top)}px`,
    left: `${Math.round(left)}px`,
  };
  infoBelow.value = top < INFO_CARD_ESTIMATED_HEIGHT;
}

function togglePanel(): void {
  if (isSubmitted.value) return;
  clearTooltipTimer();
  tooltipVisible.value = false;
  if (panelOpen.value) {
    closePanel();
    return;
  }
  submitError.value = "";
  closeInfo();
  activePanelId.value = panelId;
  void props.ensureOptions?.();
}

function closeInfo(): void {
  infoHover.value = false;
  infoPinned.value = false;
}

function closePanel(restoreFocus = false): void {
  if (submitting.value) return;
  if (activePanelId.value === panelId) activePanelId.value = null;
  closeInfo();
  if (restoreFocus) triggerRef.value?.focus();
}

function toggleType(label: string): void {
  if (submitting.value) return;
  const index = selectedTypes.value.indexOf(label);
  if (index >= 0) {
    selectedTypes.value = selectedTypes.value.filter((item) => item !== label);
  } else if (selectedTypes.value.length < maxErrorTypes.value) {
    selectedTypes.value = [...selectedTypes.value, label];
  }
}

function toggleInfo(): void {
  if (infoWrapRef.value && typeof window !== "undefined") {
    infoBelow.value = infoWrapRef.value.getBoundingClientRect().top < INFO_CARD_ESTIMATED_HEIGHT;
  }
  infoPinned.value = !infoPinned.value;
  if (!infoPinned.value) infoHover.value = false;
}

function onInfoEnter(): void {
  if (infoWrapRef.value && typeof window !== "undefined") {
    infoBelow.value = infoWrapRef.value.getBoundingClientRect().top < INFO_CARD_ESTIMATED_HEIGHT;
  }
  infoHover.value = true;
}

async function handleSubmit(): Promise<void> {
  if (submitting.value || isSubmitted.value || !props.submit || !props.runId) return;
  const targetRunId = props.runId;
  submitting.value = true;
  submitError.value = "";
  try {
    await props.submit(targetRunId, [...selectedTypes.value], correctionText.value.trim());
    if (unmounted || props.runId !== targetRunId) return;
    submitting.value = false;
    closePanel();
    selectedTypes.value = [];
    correctionText.value = "";
    clearThankYou();
    showThankYou.value = true;
    thankYouTimer = setTimeout(() => {
      thankYouTimer = null;
      showThankYou.value = false;
    }, THANKS_DURATION_MS);
  } catch (error) {
    if (unmounted || props.runId !== targetRunId) return;
    submitting.value = false;
    const status = typeof error === "object" && error !== null && "status" in error
      ? Number((error as { status?: unknown }).status)
      : 0;
    const message = error instanceof Error && error.message ? error.message : "";
    if (status === 409) {
      duplicateSubmitted.value = true;
      closePanel();
      ElMessage.info("该条回答已反馈，不可重复反馈");
    } else {
      submitError.value = message || "反馈提交失败，请稍后重试。";
    }
  } finally {
    if (!unmounted) submitting.value = false;
  }
}

function handleDocumentMouseDown(event: MouseEvent): void {
  if (!panelOpen.value) return;
  const target = event.target as Node | null;
  const insideAnchor = Boolean(anchorRef.value && target && anchorRef.value.contains(target));
  const insidePopover = Boolean(popoverRef.value && target && popoverRef.value.contains(target));
  if (!insideAnchor && !insidePopover) {
    closePanel();
    return;
  }
  if (infoPinned.value && infoWrapRef.value && target && !infoWrapRef.value.contains(target)) {
    closeInfo();
  }
}

function handleDocumentKeyDown(event: KeyboardEvent): void {
  if (event.isComposing || event.keyCode === 229) return;
  if (event.key !== "Escape") return;
  if (infoOpen.value) {
    event.stopPropagation();
    closeInfo();
    return;
  }
  if (panelOpen.value) {
    event.stopPropagation();
    closePanel(true);
  }
}

function handleViewportChange(): void {
  if (!panelOpen.value) return;
  updatePopoverPosition();
}

onMounted(() => {
  if (typeof document === "undefined" || typeof window === "undefined") return;
  document.addEventListener("mousedown", handleDocumentMouseDown);
  document.addEventListener("keydown", handleDocumentKeyDown);
  window.addEventListener("resize", handleViewportChange);
  window.addEventListener("scroll", handleViewportChange, true);
});

onBeforeUnmount(() => {
  unmounted = true;
  clearTooltipTimer();
  clearThankYou();
  if (activePanelId.value === panelId) activePanelId.value = null;
  if (typeof document === "undefined" || typeof window === "undefined") return;
  document.removeEventListener("mousedown", handleDocumentMouseDown);
  document.removeEventListener("keydown", handleDocumentKeyDown);
  window.removeEventListener("resize", handleViewportChange);
  window.removeEventListener("scroll", handleViewportChange, true);
});
</script>

<template>
  <div class="answer-feedback-block">
    <div class="answer-action-bar">
      <div ref="anchorRef" class="answer-feedback-anchor">
        <button
          ref="triggerRef"
          type="button"
          class="answer-feedback-trigger"
          :class="{ 'is-submitted': isSubmitted, 'is-open': panelOpen }"
          :aria-disabled="isSubmitted ? 'true' : undefined"
          :aria-expanded="isSubmitted ? undefined : panelOpen"
          :aria-haspopup="isSubmitted ? undefined : 'dialog'"
          @mouseenter="onTriggerEnter"
          @mouseleave="onTriggerLeave"
          @focus="onTriggerEnter"
          @blur="onTriggerLeave"
          @click="togglePanel"
        >
          <svg class="answer-feedback-flag" viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <path
              d="M3.25 14V2.5M3.25 3.1H11.95L10.35 6.1L11.95 9.1H3.25"
              stroke="currentColor"
              stroke-width="1.35"
              stroke-linecap="round"
              stroke-linejoin="round"
            />
          </svg>
          <span>{{ isSubmitted ? "已反馈" : "反馈" }}</span>
        </button>

        <div
          v-if="tooltipVisible && !panelOpen"
          class="answer-feedback-tooltip"
          role="tooltip"
        >
          {{ tooltipText }}
        </div>
      </div>

      <span v-if="$slots.trailing" class="answer-action-trailing">
        <slot name="trailing" />
      </span>
    </div>

    <Teleport to="body">
      <section
        v-if="panelOpen"
        ref="popoverRef"
        class="answer-feedback-popover"
        :style="popoverStyle"
        role="dialog"
        aria-label="反馈这条回答"
      >
        <header class="answer-feedback-header">
          <div class="answer-feedback-title-group">
            <strong>反馈这条回答</strong>
            <div
              v-if="errorTypeOptions.length"
              ref="infoWrapRef"
              class="answer-feedback-info-wrap"
              @mouseenter="onInfoEnter"
              @mouseleave="infoHover = false"
            >
              <button
                type="button"
                class="answer-feedback-info-btn"
                :class="{ 'is-active': infoOpen }"
                aria-label="查看错误类型说明"
                :aria-expanded="infoOpen"
                @click.stop="toggleInfo"
              >
                <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
                  <circle cx="8" cy="8" r="6.25" stroke="currentColor" stroke-width="1.25" />
                  <path d="M8 7.2V11.2" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" />
                  <circle cx="8" cy="4.95" r="0.8" fill="currentColor" />
                </svg>
              </button>
              <div
                v-if="infoOpen"
                class="answer-feedback-info-card"
                :class="{ 'is-below': infoBelow }"
                role="tooltip"
              >
                <p class="answer-feedback-info-heading">错误类型说明</p>
                <ul class="answer-feedback-info-list">
                  <li v-for="option in errorTypeOptions" :key="option.label">
                    <strong>{{ option.label }}：</strong><span>{{ option.description }}</span>
                  </li>
                </ul>
              </div>
            </div>
          </div>
          <button
            type="button"
            class="answer-feedback-close"
            aria-label="关闭反馈面板"
            :disabled="submitting"
            @click="closePanel(true)"
          >
            <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path d="M4 4L12 12M12 4L4 12" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" />
            </svg>
          </button>
        </header>

        <div v-if="errorTypeOptions.length" class="answer-feedback-field">
          <div class="answer-feedback-label">
            <span>哪里不准确？</span>
            <small>选填，可多选</small>
          </div>
          <div class="answer-feedback-pills" role="group" aria-label="错误类型">
            <button
              v-for="option in errorTypeOptions"
              :key="option.label"
              type="button"
              class="answer-feedback-pill"
              :class="{ 'is-selected': selectedTypes.includes(option.label) }"
              :aria-pressed="selectedTypes.includes(option.label)"
              :disabled="submitting"
              @click="toggleType(option.label)"
            >
              {{ option.label }}
            </button>
          </div>
        </div>

        <div class="answer-feedback-field">
          <div class="answer-feedback-label">
            <span>正确说法是什么？</span>
            <small>选填，帮助我们持续优化知识库与回答质量</small>
          </div>
          <textarea
            v-model="correctionText"
            class="answer-feedback-textarea"
            rows="3"
            :disabled="submitting"
            :maxlength="maxCorrectionLength"
            placeholder="选填：说说正确的结论或应引用的知识文档"
          />
          <div v-if="correctionText.length > 0" class="answer-feedback-counter">
            {{ correctionText.length }} / {{ maxCorrectionLength }}
          </div>
        </div>

        <p v-if="submitError" class="answer-feedback-error" role="alert">
          {{ submitError }}
        </p>

        <footer class="answer-feedback-footer">
          <button
            type="button"
            class="answer-feedback-submit"
            :disabled="submitting"
            @click="handleSubmit"
          >
            {{ submitting ? "提交中…" : "提交反馈" }}
          </button>
          <button
            type="button"
            class="answer-feedback-cancel"
            :disabled="submitting"
            @click="closePanel(true)"
          >
            取消
          </button>
        </footer>
      </section>
    </Teleport>

    <div v-if="showThankYou" class="answer-feedback-thanks" role="status" aria-live="polite">
      <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <path
          d="M3.2 8.4L6.4 11.6L12.8 4.8"
          stroke="currentColor"
          stroke-width="1.6"
          stroke-linecap="round"
          stroke-linejoin="round"
        />
      </svg>
      <span>已提交，感谢反馈</span>
    </div>
  </div>
</template>

<style scoped>
.answer-feedback-block {
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px solid var(--border-weak, #e6e9f2);
}

.answer-action-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.answer-action-trailing {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
}

.answer-feedback-anchor {
  position: relative;
  display: inline-flex;
  align-items: center;
}

.answer-feedback-trigger {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: #707b90;
  font-size: 12px;
  line-height: 18px;
  cursor: pointer;
  transition: background-color 140ms ease, color 140ms ease;
}

.answer-feedback-trigger:hover:not(.is-submitted),
.answer-feedback-trigger.is-open {
  background: #fef2f0;
  color: #c95c48;
}

.answer-feedback-trigger.is-submitted {
  color: #2d8a4e;
  cursor: default;
}

.answer-feedback-trigger.is-submitted:hover {
  background: #eaf6ec;
  color: #247842;
}

.answer-feedback-trigger:focus-visible {
  outline: 2px solid var(--accent, #4f5bd5);
  outline-offset: 2px;
}

.answer-feedback-flag {
  width: 14px;
  height: 14px;
  flex-shrink: 0;
}

.answer-feedback-tooltip {
  position: absolute;
  bottom: calc(100% + 9px);
  left: 0;
  z-index: 20;
  max-width: calc(100vw - 48px);
  padding: 8px 12px;
  border-radius: 8px;
  background: #20252f;
  color: #fff;
  font-size: 12px;
  line-height: 1.45;
  white-space: normal;
  box-shadow: 0 8px 20px rgba(20, 26, 38, 0.22);
  pointer-events: none;
}

.answer-feedback-tooltip::after {
  content: "";
  position: absolute;
  top: 100%;
  left: 18px;
  border: 5px solid transparent;
  border-top-color: #20252f;
}

.answer-feedback-popover {
  position: fixed;
  z-index: 2100;
  box-sizing: border-box;
  width: min(460px, calc(100vw - 24px));
  padding: 18px 20px;
  border: 1px solid #e6e9f2;
  border-radius: 14px;
  background: #fff;
  color: #232735;
  box-shadow: 0 14px 38px rgba(32, 38, 56, 0.14), 0 2px 8px rgba(32, 38, 56, 0.06);
  text-align: left;
  font-family: var(--font-sans, inherit);
}

.answer-feedback-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 14px;
}

.answer-feedback-title-group {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.answer-feedback-title-group strong {
  font-size: 14px;
  font-weight: 700;
  color: #1d2230;
}

.answer-feedback-info-wrap {
  position: relative;
  display: inline-flex;
  align-items: center;
}

.answer-feedback-info-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: #8c95a6;
  cursor: pointer;
  transition: color 140ms ease, background-color 140ms ease;
}

.answer-feedback-info-btn:hover,
.answer-feedback-info-btn.is-active {
  background: #eef0fe;
  color: var(--accent, #4f5bd5);
}

.answer-feedback-info-btn svg {
  width: 15px;
  height: 15px;
}

.answer-feedback-info-card {
  position: absolute;
  bottom: calc(100% + 10px);
  left: -90px;
  z-index: 2110;
  box-sizing: border-box;
  width: min(310px, calc(100vw - 48px));
  padding: 13px 15px;
  border-radius: 10px;
  background: #20252f;
  color: #eef1f7;
  box-shadow: 0 12px 28px rgba(18, 23, 35, 0.28);
  font-size: 12px;
  line-height: 1.6;
}

.answer-feedback-info-card::before {
  content: "";
  position: absolute;
  left: 0;
  right: 0;
  top: 100%;
  height: 12px;
}

.answer-feedback-info-card::after {
  content: "";
  position: absolute;
  top: 100%;
  left: 94px;
  border: 6px solid transparent;
  border-top-color: #20252f;
}

.answer-feedback-info-card.is-below {
  bottom: auto;
  top: calc(100% + 10px);
}

.answer-feedback-info-card.is-below::before {
  top: auto;
  bottom: 100%;
}

.answer-feedback-info-card.is-below::after {
  top: auto;
  bottom: 100%;
  border-top-color: transparent;
  border-bottom-color: #20252f;
}

.answer-feedback-info-heading {
  margin: 0 0 8px;
  font-size: 12px;
  font-weight: 700;
  color: #fff;
}

.answer-feedback-info-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: grid;
  gap: 6px;
}

.answer-feedback-info-list strong {
  color: #fff;
  font-weight: 600;
}

.answer-feedback-info-list span {
  color: #d6dce8;
}

.answer-feedback-close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: #8c95a6;
  cursor: pointer;
}

.answer-feedback-close:hover:not(:disabled) {
  background: #f3f5fa;
  color: #41485b;
}

.answer-feedback-close:disabled {
  opacity: 0.45;
  cursor: default;
}

.answer-feedback-close svg {
  width: 15px;
  height: 15px;
}

.answer-feedback-field {
  margin-bottom: 14px;
}

.answer-feedback-label {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 8px;
  font-size: 13px;
  color: #2d3446;
  font-weight: 500;
}

.answer-feedback-label small {
  font-size: 12px;
  font-weight: 400;
  color: #939cad;
}

.answer-feedback-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.answer-feedback-pill {
  padding: 6px 13px;
  border: 1px solid #dfe3ec;
  border-radius: 999px;
  background: #fff;
  color: #3d4557;
  font-size: 13px;
  line-height: 18px;
  cursor: pointer;
  transition: border-color 140ms ease, background-color 140ms ease, color 140ms ease;
}

.answer-feedback-pill:hover:not(:disabled) {
  border-color: #8696f4;
  color: var(--accent, #4f5bd5);
}

.answer-feedback-pill.is-selected {
  border-color: var(--accent, #4f5bd5);
  background: #eef0fe;
  color: var(--accent, #4f5bd5);
  font-weight: 600;
}

.answer-feedback-pill:disabled {
  opacity: 0.65;
  cursor: default;
}

.answer-feedback-textarea {
  width: 100%;
  box-sizing: border-box;
  min-height: 76px;
  max-height: 220px;
  padding: 10px 12px;
  border: 1px solid #dfe3ec;
  border-radius: 10px;
  background: #fff;
  color: #232735;
  font-family: inherit;
  font-size: 13px;
  line-height: 1.6;
  resize: vertical;
  outline: none;
  transition: border-color 140ms ease, box-shadow 140ms ease;
}

.answer-feedback-textarea::placeholder {
  color: #a3abbc;
}

.answer-feedback-textarea:focus {
  border-color: var(--accent, #4f5bd5);
  box-shadow: 0 0 0 3px rgba(79, 91, 213, 0.12);
}

.answer-feedback-textarea:disabled {
  background: #f7f8fc;
  color: #7b8395;
  cursor: default;
}

.answer-feedback-counter {
  margin-top: 4px;
  text-align: right;
  font-size: 11px;
  color: #939cad;
}

.answer-feedback-error {
  margin: 0 0 12px;
  padding: 8px 10px;
  border-radius: 8px;
  background: #fff5f5;
  color: #c2413a;
  font-size: 12px;
  line-height: 1.5;
}

.answer-feedback-footer {
  display: flex;
  align-items: center;
  gap: 10px;
}

.answer-feedback-submit {
  padding: 7px 18px;
  border: 1px solid var(--accent, #4f5bd5);
  border-radius: 8px;
  background: var(--accent, #4f5bd5);
  color: #fff;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 140ms ease, border-color 140ms ease;
}

.answer-feedback-submit:hover:not(:disabled) {
  border-color: #414ec0;
  background: #414ec0;
}

.answer-feedback-submit:disabled {
  opacity: 0.65;
  cursor: default;
}

.answer-feedback-cancel {
  padding: 7px 16px;
  border: 1px solid #dfe3ec;
  border-radius: 8px;
  background: #fff;
  color: #4f586b;
  font-size: 13px;
  cursor: pointer;
}

.answer-feedback-cancel:hover:not(:disabled) {
  border-color: #c7cedd;
  background: #f7f8fc;
}

.answer-feedback-cancel:disabled {
  opacity: 0.65;
  cursor: default;
}

.answer-feedback-thanks {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
  padding: 10px 14px;
  border: 1px solid #cdebd3;
  border-radius: 10px;
  background: #f2fbf4;
  color: #2d8a4e;
  font-size: 13px;
  font-weight: 500;
}

.answer-feedback-thanks svg {
  width: 16px;
  height: 16px;
  flex-shrink: 0;
}
</style>
