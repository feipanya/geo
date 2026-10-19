<script setup lang="ts">
// 客户账号登录后的落脚页：客户只读视图在 M5 第 4 批上线，之前客户账号不进管理端（后端对客户账号一律 403）
import { useRouter } from "vue-router";
import { session, signOut } from "../lib/session";

const router = useRouter();
async function logout() {
  await signOut();
  await router.replace({ name: "login" });
}
</script>

<template>
  <main class="pending">
    <div class="card stack">
      <h1>客户视图即将开放</h1>
      <p class="muted">{{ session.me?.email }} 是客户账号，可以查看本客户的监测数据与复盘报告。页面上线后用同一个账号登录即可。</p>
      <div><button @click="logout">退出登录</button></div>
    </div>
  </main>
</template>

<style scoped>
.pending { min-height: 100vh; display: grid; place-items: center; padding: 16px; background: var(--page); }
.pending .card { max-width: 420px; }
</style>
