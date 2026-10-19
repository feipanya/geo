<script setup lang="ts">
// 登录：邮箱 + 密码 →（需要时）MFA 验证码或恢复码；owner 首次登录强制绑定 MFA，绑定成功后恢复码只展示这一次
import { ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ApiError, api, unwrap } from "../api/client";
import { signedIn } from "../lib/session";

const route = useRoute();
const router = useRouter();
const step = ref<"password" | "mfa" | "setup" | "codes">("password");
const email = ref("");
const password = ref("");
const code = ref("");
const useRecovery = ref(false);
const error = ref("");
const busy = ref(false);
const setupToken = ref("");
const setup = ref<{ secret: string; otpauth_uri: string } | null>(null);
const recoveryCodes = ref<string[]>([]);

async function go() {
  await router.replace(typeof route.query.next === "string" && route.query.next.startsWith("/") ? route.query.next : "/");
}

async function submit() {
  error.value = "";
  busy.value = true;
  try {
    const body = {
      email: email.value,
      password: password.value,
      ...(step.value === "mfa" ? (useRecovery.value ? { recovery_code: code.value } : { mfa_code: code.value }) : {}),
    };
    const tokens = await unwrap(api.POST("/api/auth/login", { body }));
    await signedIn(tokens.access_token, tokens.user_type);
    await go();
  } catch (e) {
    if (e instanceof ApiError && e.code === "MFA_REQUIRED") {
      step.value = "mfa";
    } else if (e instanceof ApiError && e.code === "MFA_SETUP_REQUIRED") {
      setupToken.value = (e.detail as { setup_token: string }).setup_token;
      setup.value = await unwrap(api.POST("/api/auth/mfa/setup", { body: { setup_token: setupToken.value } }));
      step.value = "setup";
    } else {
      error.value = e instanceof ApiError ? e.message : "登录失败";
    }
  } finally {
    busy.value = false;
  }
}

async function verifySetup() {
  error.value = "";
  busy.value = true;
  try {
    const out = await unwrap(api.POST("/api/auth/mfa/verify", { body: { code: code.value, setup_token: setupToken.value } }));
    recoveryCodes.value = out.recovery_codes;
    if (out.access_token) await signedIn(out.access_token);
    step.value = "codes";
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "验证失败";
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="auth">
    <form class="card box" @submit.prevent="step === 'setup' ? verifySetup() : submit()">
      <h1>GEO 运营后台</h1>
      <template v-if="step === 'password' || step === 'mfa'">
        <label class="field">邮箱<input v-model="email" type="email" autocomplete="username" required :disabled="step === 'mfa'" /></label>
        <label class="field">密码<input v-model="password" type="password" autocomplete="current-password" required :disabled="step === 'mfa'" /></label>
        <template v-if="step === 'mfa'">
          <label class="field">
            {{ useRecovery ? "恢复码（每个只能用一次）" : "MFA 验证码（验证器 App 里的 6 位数字）" }}
            <input v-model="code" :inputmode="useRecovery ? 'text' : 'numeric'" autocomplete="one-time-code" required autofocus />
          </label>
          <button type="button" class="link" @click="useRecovery = !useRecovery">{{ useRecovery ? "改用验证码" : "手机丢了？用恢复码登录" }}</button>
        </template>
        <button class="primary" :disabled="busy">{{ busy ? "登录中…" : "登录" }}</button>
      </template>
      <template v-else-if="step === 'setup' && setup">
        <p class="sub">owner 账号必须先绑定二次验证。在验证器 App（如 Google Authenticator、微软验证器）里手动添加下面的密钥，然后输入它显示的 6 位数字。</p>
        <div class="secret num">{{ setup.secret.replace(/(.{4})/g, "$1 ").trim() }}</div>
        <details><summary class="muted">otpauth 链接（可生成二维码）</summary><code class="uri">{{ setup.otpauth_uri }}</code></details>
        <label class="field">验证码<input v-model="code" inputmode="numeric" autocomplete="one-time-code" required autofocus /></label>
        <button class="primary" :disabled="busy">绑定并登录</button>
      </template>
      <template v-else-if="step === 'codes'">
        <p class="notice warn">下面 10 个恢复码<b>只显示这一次</b>。存进密码管理器——MFA 设备丢失时，这是除服务器上 CLI 重置之外唯一的登录方式。</p>
        <ol class="codes num"><li v-for="c in recoveryCodes" :key="c">{{ c }}</li></ol>
        <button type="button" class="primary" @click="go">我已保存，进入后台</button>
      </template>
      <p v-if="error" class="notice err" role="alert">{{ error }}</p>
    </form>
  </div>
</template>

<style scoped>
.auth { min-height: 100vh; display: grid; place-items: center; padding: 16px; }
.box { width: 100%; max-width: 380px; display: flex; flex-direction: column; gap: 12px; }
.secret { font-size: 18px; letter-spacing: 1px; padding: 10px; background: var(--surface-2); border-radius: 6px; text-align: center; }
.uri { word-break: break-all; font-size: 12px; }
.codes { columns: 2; margin: 0; padding-left: 20px; }
</style>
