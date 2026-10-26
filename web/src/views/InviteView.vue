<script setup lang="ts">
// 接受邀请：凭邀请链接里的 token 设置密码（不允许管理员代设密码）
import { ref } from "vue";
import { useRoute } from "vue-router";
import { ApiError, api, unwrap } from "../api/client";

const route = useRoute();
const token = ref(typeof route.query.token === "string" ? route.query.token : "");
const name = ref("");
const password = ref("");
const done = ref(false);
const error = ref("");

async function submit() {
  error.value = "";
  try {
    await unwrap(api.POST("/api/auth/invitation/accept", { body: { token: token.value, password: password.value, display_name: name.value || null } }));
    done.value = true;
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "提交失败";
  }
}
</script>

<template>
  <div class="auth">
    <form class="card box" @submit.prevent="submit">
      <h1>接受邀请</h1>
      <template v-if="!done">
        <label class="field">邀请码<input v-model="token" required /></label>
        <label class="field">显示名称（可选）<input v-model="name" /></label>
        <label class="field">设置密码<input v-model="password" type="password" autocomplete="new-password" required /></label>
        <button class="primary">完成</button>
      </template>
      <template v-else>
        <p>密码已设置。</p>
        <RouterLink to="/login">去登录</RouterLink>
      </template>
      <p v-if="error" class="notice err" role="alert">{{ error }}</p>
    </form>
  </div>
</template>

<style scoped>
.auth { min-height: 100vh; display: grid; place-items: center; padding: 16px; }
.box { width: 100%; max-width: 380px; display: flex; flex-direction: column; gap: 12px; }
</style>
