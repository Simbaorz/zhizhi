<script setup lang="ts">
defineProps<{
  variant: "zhizhi" | "gewu";
}>();
</script>

<template>
  <span class="brand-wordmark" :class="`brand-wordmark--${variant}`">
    <svg
      v-if="variant === 'zhizhi'"
      class="brand-wordmark-icon brand-wordmark-icon--zhizhi"
      viewBox="0 0 20 20"
      fill="none"
      aria-hidden="true"
    >
      <path
        d="M10 1.5L11.8 5.2L15.5 7L11.8 8.8L10 12.5L8.2 8.8L4.5 7L8.2 5.2Z"
        fill="#14B8A6"
      />
      <path
        d="M4.5 13.5L10 16.5L15.5 13.5"
        stroke="#4F5BD5"
        stroke-width="1.9"
        stroke-linecap="round"
        stroke-linejoin="round"
      />
    </svg>
    <svg
      v-else
      class="brand-wordmark-icon brand-wordmark-icon--gewu"
      viewBox="0 0 20 20"
      fill="none"
      aria-hidden="true"
    >
      <polygon
        points="10,2 17,6 17,14 10,18 3,14 3,6"
        stroke="#4F5BD5"
        stroke-width="1.8"
        fill="rgba(79, 91, 213, 0.1)"
      />
      <path
        d="M10 2V10M10 10L17 6M10 10L3 6"
        stroke="#4F5BD5"
        stroke-width="1.4"
      />
      <circle cx="10" cy="10" r="2" fill="#14B8A6" />
    </svg>
    <span class="brand-wordmark-text">{{ variant === "zhizhi" ? "致知" : "格物" }}</span>
  </span>
</template>

<style scoped>
.brand-wordmark {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  line-height: 1;
  vertical-align: middle;
}

.brand-wordmark-icon {
  display: block;
  flex: 0 0 auto;
}

.brand-wordmark-icon--zhizhi {
  width: 16px;
  height: 16px;
}

.brand-wordmark-icon--gewu {
  width: 14px;
  height: 14px;
}

.brand-wordmark-text {
  font-weight: 800;
  line-height: 1.2;
  color: #3f4bc4;
}

.brand-wordmark--zhizhi .brand-wordmark-text {
  font-size: 13.5px;
  letter-spacing: 0.08em;
}

.brand-wordmark--gewu .brand-wordmark-text {
  font-size: 13px;
  letter-spacing: 0.1em;
}

@supports ((-webkit-background-clip: text) or (background-clip: text)) {
  .brand-wordmark-text {
    -webkit-background-clip: text;
    background-clip: text;
    color: transparent;
  }

  .brand-wordmark--zhizhi .brand-wordmark-text {
    background-image: linear-gradient(95deg, #2f348c 0%, #4f5bd5 65%, #0ea5e9 100%);
  }

  .brand-wordmark--gewu .brand-wordmark-text {
    background-image: linear-gradient(95deg, #312e81 0%, #4f5bd5 100%);
  }
}
</style>
