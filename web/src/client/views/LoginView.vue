<script setup lang="ts">
// 客户登录：邮箱 + 密码（客户账号不强制二次验证；开了的话再要验证码）
import { ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ApiError, api, unwrap } from "../../api/client";
import { ctx, signedIn } from "../session";

const route = useRoute();
const router = useRouter();
const email = ref("");
const password = ref("");
const code = ref("");
const needCode = ref(false);
const error = ref("");
const busy = ref(false);

async function submit() {
  error.value = "";
  busy.value = true;
  try {
    const body = { email: email.value, password: password.value, ...(needCode.value ? { mfa_code: code.value } : {}) };
    const tokens = await unwrap(api.POST("/api/auth/login", { body }));
    await signedIn(tokens.access_token, tokens.user_type);
    if (ctx.internal) {
      window.location.assign("/"); // 内部账号登错了入口
      return;
    }
    const next = typeof route.query.next === "string" && route.query.next.startsWith("/") ? route.query.next : "/";
    await router.replace(next);
  } catch (e) {
    if (e instanceof ApiError && e.code === "MFA_REQUIRED") needCode.value = true;
    else error.value = e instanceof ApiError ? e.message : "登录失败";
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="auth">
    <form class="card box" @submit.prevent="submit">
      <h1>登录</h1>
      <label class="field">邮箱<input v-model="email" type="email" autocomplete="username" required :disabled="needCode" /></label>
      <label class="field">密码<input v-model="password" type="password" autocomplete="current-password" required :disabled="needCode" /></label>
      <label v-if="needCode" class="field">验证码<input v-model="code" inputmode="numeric" autocomplete="one-time-code" required autofocus /></label>
      <button class="primary" :disabled="busy">{{ busy ? "登录中…" : "登录" }}</button>
      <p v-if="error" class="notice err" role="alert">{{ error }}</p>
    </form>
  </div>
</template>

<style scoped>
.auth { min-height: 100vh; display: grid; place-items: center; padding: 16px; background: var(--page); }
.box { width: 100%; max-width: 380px; display: flex; flex-direction: column; gap: 12px; }
</style>
