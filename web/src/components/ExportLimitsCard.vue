<script setup lang="ts">
// 导出限额（G-05，仅 owner）：运营 / 审核员与客户账号每个业务日能导出几次（报告 PPTX、文章 Word、审计日志）。
// owner 不限；在线查看、复制文本、图表 PNG 不算导出
import { reactive, ref, watch } from "vue";
import { ApiError, api, unwrap } from "../api/client";
import { useAsync } from "../lib/async";

const s = useAsync(() => unwrap(api.GET("/api/system/export-limits")));
const form = reactive({ operator: 50, client: 20 });
watch(() => s.data.value, (v) => v && Object.assign(form, v));
const busy = ref(false);
const msg = ref("");
const err = ref(false);

async function save() {
  busy.value = true;
  msg.value = "";
  try {
    s.data.value = await unwrap(api.PUT("/api/system/export-limits", { body: { operator: form.operator, client: form.client } }));
    msg.value = "已保存，立即生效";
    err.value = false;
  } catch (e) {
    msg.value = e instanceof ApiError ? e.message : "保存失败";
    err.value = true;
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="card stack">
    <h2>导出限额</h2>
    <p class="muted small">每个账号每个业务日（北京时间）能导出几次：报告 PPTX、文章 Word、审计日志。owner 不限；超出时提示明天再来。在线查看、复制文本、图表 PNG 不算</p>
    <form class="row" @submit.prevent="save">
      <label class="field">运营 / 审核员<input v-model.number="form.operator" type="number" min="0" max="10000" required /></label>
      <label class="field">客户账号<input v-model.number="form.client" type="number" min="0" max="10000" required /></label>
      <button class="primary" :disabled="busy || !s.data.value">保存</button>
      <span v-if="msg" :class="['small', err ? 'bad' : 'muted']" :role="err ? 'alert' : 'status'">{{ msg }}</span>
    </form>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.row { align-items: flex-end; }
.field input { width: 120px; }
.bad { color: var(--critical); }
</style>
