<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { ArrowRight, Lock, User } from "@element-plus/icons-vue";

import zhizhiLogoUrl from "@/assets/zhizhi-logo.png";
import { useAuthStore } from "@/stores/auth";
import { useNavigationStore } from "@/stores/navigation";
import { useUiStore } from "@/stores/ui";

const router = useRouter();
const authStore = useAuthStore();
const navigationStore = useNavigationStore();
const uiStore = useUiStore();

const username = ref("admin");
const password = ref("");
const canSubmit = computed(() => username.value.trim() !== "" && password.value.trim() !== "");

watch(
  () => authStore.errorMessage,
  (message) => {
    if (message) {
      uiStore.pushNotice({ tone: "danger", title: message });
    }
  },
  { immediate: true },
);

async function submit(): Promise<void> {
  if (!username.value.trim()) {
    uiStore.pushNotice({ tone: "warning", title: "请输入管理员用户名" });
    return;
  }
  if (!password.value.trim()) {
    uiStore.pushNotice({ tone: "warning", title: "请输入登录密码" });
    return;
  }
  try {
    await authStore.login(username.value.trim(), password.value);
    await router.replace(navigationStore.defaultPath);
  } catch {
    // The store already exposes the user-facing login error.
  }
}
</script>

<template>
  <main class="zz-auth-page">
    <!-- Left Editorial Stage (54%): 格物致知 · 知行合一 -->
    <section class="zz-auth-stage" aria-label="致知品牌展示">
      <div class="stage-ambient" aria-hidden="true" />

      <!-- Top-left Brand Lockup -->
      <header class="stage-brand">
        <img class="stage-logo" :src="zhizhiLogoUrl" alt="致知" />
        <div class="stage-brand-copy">
          <strong>致知</strong>
          <span>Zhizhi</span>
        </div>
      </header>

      <!-- Centerpiece: Orbital Knowledge-Action Diagram -->
      <div class="stage-visual" aria-hidden="true">
        <svg
          class="stage-orbit-svg"
          viewBox="0 0 680 460"
          fill="none"
          xmlns="http://www.w3.org/2000/svg"
        >
          <defs>
            <linearGradient id="zzWaveIndigo" x1="0%" y1="50%" x2="100%" y2="50%">
              <stop offset="0%" stop-color="#6366F1" stop-opacity="0" />
              <stop offset="30%" stop-color="#4F5BD5" stop-opacity="0.16" />
              <stop offset="68%" stop-color="#14B8A6" stop-opacity="0.14" />
              <stop offset="100%" stop-color="#4F5BD5" stop-opacity="0" />
            </linearGradient>
            <linearGradient id="zzWaveRibbon" x1="0%" y1="0%" x2="100%" y2="100%">
              <stop offset="0%" stop-color="#818CF8" stop-opacity="0" />
              <stop offset="45%" stop-color="#4F5BD5" stop-opacity="0.22" />
              <stop offset="75%" stop-color="#2DD4BF" stop-opacity="0.18" />
              <stop offset="100%" stop-color="#6366F1" stop-opacity="0" />
            </linearGradient>
            <linearGradient id="zzLinkStroke" x1="0%" y1="0%" x2="100%" y2="100%">
              <stop offset="0%" stop-color="#4F5BD5" stop-opacity="0.52" />
              <stop offset="100%" stop-color="#14B8A6" stop-opacity="0.52" />
            </linearGradient>
            <filter id="zzSoftBlur" x="-15%" y="-15%" width="130%" height="130%">
              <feGaussianBlur stdDeviation="14" />
            </filter>
          </defs>

          <!-- Soft Luminous Light Waves -->
          <path
            d="M-20 265 C115 330, 225 225, 365 188 C485 155, 585 168, 700 222 L700 326 C570 282, 468 242, 345 276 C225 310, 115 370, -20 320 Z"
            fill="url(#zzWaveIndigo)"
            filter="url(#zzSoftBlur)"
          />
          <path
            d="M-10 218 C140 286, 260 250, 382 178 C490 116, 598 124, 695 168"
            stroke="url(#zzWaveRibbon)"
            stroke-width="26"
            stroke-linecap="round"
            filter="url(#zzSoftBlur)"
          />

          <!-- Architectural Hairline Grid & Concentric Orbits -->
          <g stroke="#4F5BD5" stroke-opacity="0.11" stroke-width="1">
            <rect x="132" y="42" width="416" height="376" rx="44" />
            <line x1="132" y1="230" x2="548" y2="230" />
            <line x1="340" y1="42" x2="340" y2="418" />
            <line x1="205" y1="42" x2="205" y2="418" stroke-opacity="0.07" />
            <line x1="475" y1="42" x2="475" y2="418" stroke-opacity="0.07" />
            <line x1="132" y1="132" x2="548" y2="132" stroke-opacity="0.07" />
            <line x1="132" y1="328" x2="548" y2="328" stroke-opacity="0.07" />
            <circle cx="340" cy="230" r="186" stroke-opacity="0.14" />
            <circle cx="340" cy="230" r="128" stroke-opacity="0.13" />
            <circle cx="340" cy="230" r="74" stroke-dasharray="4 5" stroke-opacity="0.16" />
          </g>

          <!-- Knowledge-Action Connecting Curves -->
          <g stroke="url(#zzLinkStroke)" stroke-width="1.6" stroke-linecap="round">
            <path d="M214 146 C290 132, 376 112, 468 124" />
            <path d="M214 146 C276 196, 366 254, 466 312" />
            <path d="M468 124 C422 204, 344 268, 224 328" />
            <path d="M224 328 C312 342, 396 334, 466 312" />
            <path d="M214 146 C190 218, 198 274, 224 328" stroke-opacity="0.45" />
            <path d="M468 124 C494 190, 492 254, 466 312" stroke-opacity="0.45" />
          </g>

          <!-- Center Clarity Node ("致良知" Heart Point) -->
          <circle cx="340" cy="230" r="20" fill="#4F5BD5" fill-opacity="0.07" />
          <circle cx="340" cy="230" r="5" fill="#14B8A6" />

          <!-- Subtle Pulse Dots Along Orbits -->
          <circle cx="342" cy="126" r="3.5" fill="#FFFFFF" stroke="#4F5BD5" stroke-width="1.5" />
          <circle cx="345" cy="332" r="3.5" fill="#FFFFFF" stroke="#14B8A6" stroke-width="1.5" />
          <circle cx="282" cy="212" r="3" fill="#4F5BD5" fill-opacity="0.7" />
          <circle cx="398" cy="248" r="3" fill="#14B8A6" fill-opacity="0.8" />
        </svg>

        <!-- 4 Frosted Glass Orchestration Nodes -->
        <div class="orbit-node orbit-node--prompt">
          <span class="orbit-dot orbit-dot--indigo" />
          <div class="orbit-node-text">
            <strong>Prompt</strong>
            <small>提示词工程</small>
          </div>
        </div>

        <div class="orbit-node orbit-node--mcp">
          <span class="orbit-dot orbit-dot--teal" />
          <div class="orbit-node-text">
            <strong>MCP</strong>
            <small>开放工具生态</small>
          </div>
        </div>

        <div class="orbit-node orbit-node--knowledge">
          <span class="orbit-dot orbit-dot--teal" />
          <div class="orbit-node-text">
            <strong>Knowledge</strong>
            <small>业务场景知识</small>
          </div>
        </div>

        <div class="orbit-node orbit-node--agent">
          <span class="orbit-dot orbit-dot--indigo" />
          <div class="orbit-node-text">
            <strong>Agent</strong>
            <small>多智能体协同</small>
          </div>
        </div>
      </div>

      <!-- Bottom-left Editorial Motto -->
      <footer class="stage-footer">
        <h1>格物致知 · 知行合一</h1>
        <p class="stage-tagline">企业级开源智能体编排平台</p>
        <p class="stage-meta">
          Open Enterprise AI Agent Platform · 私有化极速部署 · 格物内核驱动
        </p>
      </footer>
    </section>

    <!-- Right Sign-In Canvas (46%) -->
    <section class="zz-auth-panel">
      <form class="zz-auth-card" @submit.prevent="submit">
        <div class="auth-card-head">
          <p class="auth-eyebrow">ENTERPRISE WORKSPACE</p>
          <h2>登录致知</h2>
          <p class="auth-helper">请输入管理员账号以进入平台控制台</p>
        </div>

        <div class="auth-fields">
          <label class="auth-field">
            <span>管理员账号</span>
            <el-input
              v-model="username"
              autocomplete="username"
              placeholder="请输入用户名"
              type="text"
              size="large"
              :prefix-icon="User"
            />
          </label>

          <label class="auth-field">
            <span>密码</span>
            <el-input
              v-model="password"
              type="password"
              autocomplete="current-password"
              placeholder="请输入密码"
              size="large"
              :prefix-icon="Lock"
              show-password
            />
          </label>
        </div>

        <button
          class="auth-submit-btn"
          :class="{ 'is-ready': canSubmit }"
          type="submit"
          :disabled="authStore.loading"
        >
          <span>{{ authStore.loading ? "正在验证身份..." : "登录控制台" }}</span>
          <el-icon v-if="!authStore.loading" class="auth-submit-arrow"><ArrowRight /></el-icon>
        </button>

        <div class="auth-card-foot">
          <span class="foot-dot" />
          <span>RSA 传输加密 · RBAC 多租户权限隔离</span>
        </div>
      </form>
    </section>
  </main>
</template>

<style scoped>
.zz-auth-page {
  min-height: 100vh;
  width: 100%;
  display: grid;
  grid-template-columns: minmax(0, 1.12fr) minmax(420px, 0.88fr);
  background: #f5f7fb;
  overflow-x: hidden;
}

/* ---------- Left Editorial Stage ---------- */
.zz-auth-stage {
  position: relative;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  padding: clamp(32px, 4vw, 52px) clamp(36px, 5vw, 68px);
  border-right: 1px solid rgba(203, 213, 225, 0.6);
  background:
    radial-gradient(circle at 18% 20%, rgba(79, 91, 213, 0.07), transparent 46%),
    radial-gradient(circle at 76% 64%, rgba(20, 184, 166, 0.07), transparent 44%),
    linear-gradient(155deg, #f8faff 0%, #f3f6fc 55%, #eef3fb 100%);
  overflow: hidden;
}

.stage-ambient {
  position: absolute;
  inset: 0;
  background-image:
    linear-gradient(90deg, rgba(79, 91, 213, 0.025) 1px, transparent 1px),
    linear-gradient(rgba(79, 91, 213, 0.025) 1px, transparent 1px);
  background-size: 56px 56px;
  mask-image: radial-gradient(circle at 50% 50%, black 25%, transparent 78%);
  pointer-events: none;
}

.stage-brand {
  position: relative;
  z-index: 2;
  display: inline-flex;
  align-items: center;
  gap: 12px;
}

.stage-logo {
  width: 44px;
  height: 44px;
  object-fit: contain;
  flex: 0 0 auto;
}

.stage-brand-copy {
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.stage-brand-copy strong {
  font-size: 20px;
  font-weight: 760;
  color: #0f172a;
  letter-spacing: 0.05em;
  line-height: 1.15;
}

.stage-brand-copy span {
  font-size: 12px;
  font-weight: 560;
  color: #64748b;
  letter-spacing: 0.04em;
}

/* Center Visual Stage */
.stage-visual {
  position: relative;
  z-index: 2;
  width: 100%;
  max-width: 620px;
  aspect-ratio: 680 / 460;
  margin: 12px auto;
  display: flex;
  align-items: center;
  justify-content: center;
}

.stage-orbit-svg {
  width: 100%;
  height: 100%;
  display: block;
}

.orbit-node {
  position: absolute;
  display: inline-flex;
  align-items: center;
  gap: 9px;
  padding: 9px 15px;
  border-radius: 12px;
  border: 1px solid rgba(226, 232, 240, 0.95);
  background: rgba(255, 255, 255, 0.9);
  backdrop-filter: blur(12px);
  box-shadow:
    0 10px 26px -8px rgba(15, 23, 42, 0.09),
    0 2px 6px rgba(79, 91, 213, 0.04);
  transform: translate(-50%, -50%);
  transition: transform 220ms ease, box-shadow 220ms ease;
}

.orbit-node--prompt {
  left: 31%;
  top: 31%;
}

.orbit-node--mcp {
  left: 69%;
  top: 26%;
}

.orbit-node--knowledge {
  left: 33%;
  top: 72%;
}

.orbit-node--agent {
  left: 69%;
  top: 68%;
}

.orbit-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex: 0 0 auto;
}

.orbit-dot--indigo {
  background: #4f5bd5;
  box-shadow: 0 0 0 3px rgba(79, 91, 213, 0.16);
}

.orbit-dot--teal {
  background: #14b8a6;
  box-shadow: 0 0 0 3px rgba(20, 184, 166, 0.18);
}

.orbit-node-text {
  display: flex;
  flex-direction: column;
  gap: 1px;
  line-height: 1.2;
}

.orbit-node-text strong {
  font-size: 13px;
  font-weight: 680;
  color: #1e293b;
}

.orbit-node-text small {
  font-size: 11px;
  color: #64748b;
  white-space: nowrap;
}

/* Bottom Editorial Headline */
.stage-footer {
  position: relative;
  z-index: 2;
}

.stage-footer h1 {
  margin: 0;
  font-size: clamp(26px, 2.5vw, 34px);
  font-weight: 760;
  color: #0f172a;
  letter-spacing: 0.03em;
  line-height: 1.22;
}

.stage-tagline {
  margin: 10px 0 0;
  font-size: 15px;
  font-weight: 540;
  color: #475569;
}

.stage-meta {
  margin: 6px 0 0;
  font-size: 12.5px;
  color: #94a3b8;
  letter-spacing: 0.01em;
}

/* ---------- Right Sign-In Canvas ---------- */
.zz-auth-panel {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: clamp(28px, 4vw, 48px);
  background:
    radial-gradient(circle at 80% 18%, rgba(79, 91, 213, 0.055), transparent 45%),
    radial-gradient(circle at 20% 85%, rgba(20, 184, 166, 0.04), transparent 42%),
    #f4f7fc;
}

.zz-auth-card {
  width: 100%;
  max-width: 416px;
  padding: 40px 36px 32px;
  border-radius: 16px;
  border: 1px solid #e4e9f4;
  background: #ffffff;
  box-shadow:
    0 22px 54px -14px rgba(15, 23, 42, 0.08),
    0 4px 16px rgba(79, 91, 213, 0.035);
  display: flex;
  flex-direction: column;
  gap: 24px;
}

.auth-card-head {
  text-align: center;
}

.auth-eyebrow {
  margin: 0;
  font-size: 11px;
  font-weight: 680;
  letter-spacing: 0.14em;
  color: #64748b;
}

.auth-card-head h2 {
  margin: 10px 0 0;
  font-size: 26px;
  font-weight: 760;
  color: #0f172a;
  letter-spacing: 0.02em;
  line-height: 1.2;
}

.auth-helper {
  margin: 8px 0 0;
  font-size: 13.5px;
  color: #64748b;
}

.auth-fields {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.auth-field {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.auth-field > span {
  font-size: 13px;
  font-weight: 620;
  color: #334155;
}

.auth-field :deep(.el-input__wrapper) {
  min-height: 44px;
  border-radius: 10px;
  padding: 2px 13px;
  background: #ffffff;
  box-shadow: 0 0 0 1px #d6deec inset;
  transition: box-shadow 150ms ease, background-color 150ms ease;
}

.auth-field :deep(.el-input__wrapper:hover) {
  box-shadow: 0 0 0 1px #b3c0dc inset;
}

.auth-field :deep(.el-input__wrapper.is-focus) {
  box-shadow:
    0 0 0 1.5px #4f5bd5 inset,
    0 0 0 4px rgba(79, 91, 213, 0.12);
}

.auth-field :deep(.el-input__inner) {
  font-size: 14px;
  color: #0f172a;
}

.auth-field :deep(.el-input__prefix-inner) {
  color: #94a3b8;
  font-size: 15px;
}

.auth-submit-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  width: 100%;
  height: 44px;
  border: 0;
  border-radius: 10px;
  background: linear-gradient(135deg, #525fe1 0%, #434ec7 100%);
  color: #ffffff;
  font-size: 14.5px;
  font-weight: 640;
  letter-spacing: 0.03em;
  cursor: pointer;
  box-shadow:
    0 8px 20px -6px rgba(79, 91, 213, 0.45),
    0 2px 6px rgba(79, 91, 213, 0.2);
  transition:
    transform 140ms ease,
    box-shadow 140ms ease,
    filter 140ms ease,
    opacity 140ms ease;
}

.auth-submit-btn:hover:not(:disabled) {
  filter: brightness(1.04);
  transform: translateY(-1px);
  box-shadow:
    0 12px 26px -6px rgba(79, 91, 213, 0.52),
    0 4px 10px rgba(79, 91, 213, 0.24);
}

.auth-submit-btn:active:not(:disabled) {
  transform: translateY(0);
}

.auth-submit-btn:disabled {
  opacity: 0.72;
  cursor: wait;
}

.auth-submit-arrow {
  font-size: 15px;
  transition: transform 150ms ease;
}

.auth-submit-btn:hover:not(:disabled) .auth-submit-arrow {
  transform: translateX(3px);
}

.auth-card-foot {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  padding-top: 16px;
  border-top: 1px solid #eef2f8;
  font-size: 12px;
  color: #94a3b8;
}

.foot-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #14b8a6;
}

/* ---------- Responsive ---------- */
@media (max-width: 1024px) {
  .zz-auth-page {
    grid-template-columns: 1fr;
  }

  .zz-auth-stage {
    padding: 28px 28px 24px;
    border-right: 0;
    border-bottom: 1px solid rgba(203, 213, 225, 0.6);
    gap: 16px;
  }

  .stage-visual {
    display: none;
  }

  .zz-auth-panel {
    padding: 32px 20px 44px;
  }
}
</style>
