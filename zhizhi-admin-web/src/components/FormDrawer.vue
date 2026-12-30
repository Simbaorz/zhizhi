<script setup lang="ts">
import { computed } from "vue";
import { Close } from "@element-plus/icons-vue";

const props = withDefaults(
  defineProps<{
    open: boolean;
    title: string;
    subtitle?: string;
    saving?: boolean;
    submitDisabled?: boolean;
    submitText?: string;
    placement?: "drawer" | "modal";
    size?: "default" | "wide" | "viewport";
  }>(),
  {
    subtitle: "",
    saving: false,
    submitDisabled: false,
    submitText: "保存",
    placement: "modal",
    size: "default",
  },
);

const emit = defineEmits<{
  close: [];
  closed: [];
  submit: [];
}>();

const dialogWidth = computed(() => {
  if (props.size === "viewport") {
    return "78vw";
  }
  return props.size === "wide" ? "min(72rem, 92vw)" : "min(56rem, 92vw)";
});

const dialogClass = computed(() => {
  return props.size === "viewport" ? "app-form-dialog app-form-dialog--viewport" : "app-form-dialog";
});

function handleVisibleChange(visible: boolean): void {
  if (!visible && !props.saving) {
    emit("close");
  }
}

function handleFormSubmit(): void {
  if (!props.saving && !props.submitDisabled) {
    emit("submit");
  }
}
</script>

<template>
  <el-dialog
    :model-value="props.open"
    :width="dialogWidth"
    :class="dialogClass"
    append-to-body
    align-center
    lock-scroll
    :show-close="false"
    :close-on-click-modal="!props.saving"
    :close-on-press-escape="!props.saving"
    @closed="emit('closed')"
    @update:model-value="handleVisibleChange"
  >
    <template #header>
      <header class="app-form-surface-header">
        <div class="app-form-surface-title">
          <h2>{{ props.title }}</h2>
          <p v-if="props.subtitle">{{ props.subtitle }}</p>
        </div>
        <el-button :icon="Close" text circle aria-label="关闭" :disabled="props.saving" @click="emit('close')" />
      </header>
    </template>

    <form class="app-form-surface-body app-scrollbar" @submit.prevent="handleFormSubmit">
      <slot />
    </form>

    <template #footer>
      <footer class="app-form-surface-footer">
        <el-button :disabled="props.saving" @click="emit('close')">取消</el-button>
        <el-button type="primary" :loading="props.saving" :disabled="props.submitDisabled" @click="emit('submit')">
          {{ props.submitText }}
        </el-button>
      </footer>
    </template>
  </el-dialog>
</template>
