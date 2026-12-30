<script setup lang="ts">
import { computed, nextTick, ref, useId, watch } from "vue";

import {
  filterTenantSwitcherOptions,
  splitHighlightSegments,
  tenantOptionMetaText,
  type TenantSwitcherOption,
} from "@/utils/tenantSwitcher";

const props = withDefaults(
  defineProps<{
    modelValue: string;
    options: TenantSwitcherOption[];
    disabled?: boolean;
  }>(),
  {
    disabled: false,
  },
);

const emit = defineEmits<{
  (event: "update:modelValue", value: string): void;
  (event: "select", value: string): void;
}>();

const open = ref(false);
const searchQuery = ref("");
const activeIndex = ref(0);
const triggerRef = ref<HTMLButtonElement | null>(null);
const searchInputRef = ref<HTMLInputElement | null>(null);
const listRef = ref<HTMLDivElement | null>(null);
const listboxId = `tenant-switcher-listbox-${useId()}`;

const isDisabled = computed(() => props.disabled || props.options.length === 0);

const currentOption = computed<TenantSwitcherOption | null>(
  () => props.options.find((item) => item.tenantId === props.modelValue) ?? null,
);

const triggerMeta = computed(() =>
  currentOption.value ? tenantOptionMetaText(currentOption.value) : "",
);

const triggerTitle = computed(() => {
  if (props.options.length === 0) return "暂无可用租户";
  if (!currentOption.value) return "未选择租户";
  return triggerMeta.value
    ? `${currentOption.value.name} (${triggerMeta.value})`
    : currentOption.value.name;
});

const filteredOptions = computed(() =>
  filterTenantSwitcherOptions(props.options, searchQuery.value),
);

function optionElementId(index: number): string {
  return `${listboxId}-opt-${index}`;
}

const activeDescendantId = computed(() =>
  filteredOptions.value[activeIndex.value] ? optionElementId(activeIndex.value) : undefined,
);

function syncActiveIndexToSelected(): void {
  const idx = filteredOptions.value.findIndex(
    (item) => item.tenantId === props.modelValue,
  );
  activeIndex.value = idx >= 0 ? idx : 0;
}

function focusSearchInput(): void {
  nextTick(() => {
    searchInputRef.value?.focus();
    scrollActiveItemIntoView();
  });
}

function scrollActiveItemIntoView(): void {
  nextTick(() => {
    const container = listRef.value;
    if (!container) return;
    const activeButton = container.querySelector<HTMLElement>(
      `[data-tenant-index="${activeIndex.value}"]`,
    );
    activeButton?.scrollIntoView({ block: "nearest" });
  });
}

function handlePopoverShow(): void {
  searchQuery.value = "";
  syncActiveIndexToSelected();
  focusSearchInput();
}

function handlePopoverAfterEnter(): void {
  searchInputRef.value?.focus();
  scrollActiveItemIntoView();
}

function handlePopoverHide(): void {
  searchQuery.value = "";
}

function closePopover(restoreTriggerFocus = false): void {
  open.value = false;
  if (restoreTriggerFocus) {
    nextTick(() => triggerRef.value?.focus());
  }
}

function selectTenant(tenantId: string): void {
  if (tenantId && tenantId !== props.modelValue) {
    emit("update:modelValue", tenantId);
    emit("select", tenantId);
  }
  closePopover(true);
}

function clearSearch(): void {
  searchQuery.value = "";
  syncActiveIndexToSelected();
  focusSearchInput();
}

function handlePanelEscape(event: KeyboardEvent): void {
  if (event.isComposing || event.keyCode === 229) {
    return;
  }
  event.preventDefault();
  event.stopPropagation();
  closePopover(true);
}

function handleSearchKeydown(event: KeyboardEvent): void {
  if (event.isComposing || event.keyCode === 229) {
    return;
  }
  const items = filteredOptions.value;
  if (event.key === "ArrowDown") {
    event.preventDefault();
    if (items.length === 0) return;
    activeIndex.value = (activeIndex.value + 1) % items.length;
    scrollActiveItemIntoView();
  } else if (event.key === "ArrowUp") {
    event.preventDefault();
    if (items.length === 0) return;
    activeIndex.value = (activeIndex.value - 1 + items.length) % items.length;
    scrollActiveItemIntoView();
  } else if (event.key === "Enter") {
    event.preventDefault();
    const chosen = items[activeIndex.value];
    if (chosen) {
      selectTenant(chosen.tenantId);
    }
  } else if (event.key === "Escape") {
    event.preventDefault();
    closePopover(true);
  }
}

watch(searchQuery, (query) => {
  if (!query.trim()) {
    syncActiveIndexToSelected();
  } else {
    activeIndex.value = 0;
  }
  scrollActiveItemIntoView();
});

watch(
  () => filteredOptions.value.length,
  (length) => {
    if (length === 0) {
      activeIndex.value = 0;
    } else if (activeIndex.value >= length) {
      activeIndex.value = length - 1;
    }
  },
);

watch(isDisabled, (disabled) => {
  if (disabled && open.value) {
    open.value = false;
  }
});
</script>

<template>
  <el-popover
    v-model:visible="open"
    trigger="click"
    placement="bottom-end"
    :width="348"
    :offset="8"
    :hide-after="0"
    :show-arrow="false"
    :disabled="isDisabled"
    popper-class="tenant-switcher-popper"
    @before-enter="handlePopoverShow"
    @after-enter="handlePopoverAfterEnter"
    @after-leave="handlePopoverHide"
  >
    <template #reference>
      <button
        ref="triggerRef"
        type="button"
        class="tenant-switcher-trigger"
        :class="{ 'is-open': open, 'is-disabled': isDisabled }"
        :disabled="isDisabled"
        :title="triggerTitle"
        aria-haspopup="listbox"
        :aria-expanded="open"
        aria-label="切换当前租户"
      >
        <span class="tenant-switcher-trigger-badge" :class="{ 'is-empty': !currentOption }">
          {{ currentOption ? currentOption.badge : "租" }}
          <span v-if="currentOption" class="tenant-switcher-status-dot" aria-hidden="true" />
        </span>

        <span class="tenant-switcher-trigger-copy">
          <span v-if="currentOption" class="tenant-switcher-trigger-name">
            {{ currentOption.name }}
          </span>
          <span v-else class="tenant-switcher-trigger-placeholder">
            {{ options.length === 0 ? "暂无可用租户" : "未选择租户" }}
          </span>
          <span
            v-if="triggerMeta"
            class="tenant-switcher-trigger-code"
          >
            {{ triggerMeta }}
          </span>
        </span>

        <span class="tenant-switcher-trigger-indicators" aria-hidden="true">
          <svg
            class="tenant-switcher-icon"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <circle cx="11" cy="11" r="8" />
            <path d="m21 21-4.3-4.3" />
          </svg>
          <svg
            class="tenant-switcher-icon"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <path d="m7 15 5 5 5-5" />
            <path d="m7 9 5-5 5 5" />
          </svg>
        </span>
      </button>
    </template>

    <div class="tenant-switcher-panel" @keydown.esc="handlePanelEscape">
      <div class="tenant-switcher-search">
        <svg
          class="tenant-switcher-search-icon"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2.1"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <circle cx="11" cy="11" r="8" />
          <path d="m21 21-4.3-4.3" />
        </svg>
        <input
          ref="searchInputRef"
          v-model="searchQuery"
          type="text"
          role="combobox"
          class="tenant-switcher-search-input"
          placeholder="输入租户名称或编码过滤..."
          autocomplete="off"
          aria-label="搜索租户"
          aria-autocomplete="list"
          :aria-expanded="open"
          :aria-controls="listboxId"
          :aria-activedescendant="activeDescendantId"
          @keydown="handleSearchKeydown"
        />
        <button
          v-if="searchQuery"
          type="button"
          class="tenant-switcher-clear-btn"
          title="清空搜索"
          aria-label="清空搜索"
          @mousedown.prevent
          @click.stop="clearSearch"
        >
          <svg
            class="tenant-switcher-icon"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2.2"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <path d="M18 6 6 18" />
            <path d="m6 6 12 12" />
          </svg>
        </button>
        <span class="tenant-switcher-count">
          {{ filteredOptions.length }}/{{ options.length }}
        </span>
      </div>

      <div class="tenant-switcher-section-head">
        <span>可切换租户</span>
        <span>点击切换工作空间</span>
      </div>

      <div
        :id="listboxId"
        ref="listRef"
        class="tenant-switcher-list"
        role="listbox"
        aria-label="租户列表"
      >
        <div v-if="filteredOptions.length === 0" class="tenant-switcher-empty">
          <div class="tenant-switcher-empty-title">
            未找到匹配「{{ searchQuery }}」的租户
          </div>
          <div class="tenant-switcher-empty-desc">
            试试输入租户名称或编码关键词
          </div>
          <button
            v-if="searchQuery"
            type="button"
            class="tenant-switcher-empty-reset"
            @mousedown.prevent
            @click.stop="clearSearch"
          >
            清空筛选
          </button>
        </div>

        <button
          v-for="(item, index) in filteredOptions"
          :id="optionElementId(index)"
          :key="item.tenantId"
          type="button"
          role="option"
          :data-tenant-index="index"
          :aria-selected="item.tenantId === modelValue"
          class="tenant-switcher-item"
          :class="{
            'is-selected': item.tenantId === modelValue,
            'is-active': index === activeIndex,
          }"
          @mouseenter="activeIndex = index"
          @click="selectTenant(item.tenantId)"
        >
          <span
            class="tenant-switcher-item-badge"
            :class="{ 'is-selected': item.tenantId === modelValue }"
          >
            {{ item.badge }}
          </span>

          <span class="tenant-switcher-item-body">
            <span class="tenant-switcher-item-title-row">
              <span class="tenant-switcher-item-name">
                <template
                  v-for="(segment, segIdx) in splitHighlightSegments(item.name, searchQuery)"
                  :key="`name-${segIdx}`"
                >
                  <mark v-if="segment.matched" class="tenant-switcher-mark">{{ segment.text }}</mark>
                  <template v-else>{{ segment.text }}</template>
                </template>
              </span>
              <span v-if="item.tenantId === modelValue" class="tenant-switcher-current-tag">
                当前
              </span>
            </span>

            <span
              v-if="tenantOptionMetaText(item)"
              class="tenant-switcher-item-meta"
            >
              <template
                v-for="(segment, segIdx) in splitHighlightSegments(tenantOptionMetaText(item), searchQuery)"
                :key="`code-${segIdx}`"
              >
                <mark v-if="segment.matched" class="tenant-switcher-mark">{{ segment.text }}</mark>
                <template v-else>{{ segment.text }}</template>
              </template>
            </span>
          </span>

          <svg
            v-if="item.tenantId === modelValue"
            class="tenant-switcher-check"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2.4"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <path d="M20 6 9 17l-5-5" />
          </svg>
        </button>
      </div>

      <div class="tenant-switcher-footer">
        <div class="tenant-switcher-hints">
          <span><kbd>↑↓</kbd> 选择</span>
          <span><kbd>↵</kbd> 切换</span>
          <span><kbd>ESC</kbd> 收起</span>
        </div>
        <span class="tenant-switcher-total">共 {{ options.length }} 个租户</span>
      </div>
    </div>
  </el-popover>
</template>
