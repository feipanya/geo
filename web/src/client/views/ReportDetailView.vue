<script setup lang="ts">
// 复盘报告详情：在线查看；PPT 是发布时生成的那一份，PDF 用浏览器打印另存
import { computed, ref } from "vue";
import { RouterLink, useRoute } from "vue-router";
import { ApiError, api, unwrap } from "../../api/client";
import AsyncState from "../../components/AsyncState.vue";
import { useAsync } from "../../lib/async";
import { downloadBlob } from "../../lib/files";
import ReportView from "../ReportView.vue";
import { ctx } from "../session";

const route = useRoute();
const id = computed(() => Number(route.params.id));
const s = useAsync(
  () => unwrap(api.GET("/api/client/reports/{report_id}", { params: { path: { report_id: id.value }, query: { brand_id: ctx.brandId! } } })),
  [id, () => ctx.brandId],
);
const brandName = computed(() => ctx.me?.brands.find((b) => b.id === ctx.brandId)?.name ?? "");
const error = ref("");
const busy = ref(false);
async function download() {
  busy.value = true;
  error.value = "";
  try {
    const blob = await unwrap(api.GET("/api/client/reports/{report_id}/download", {
      params: { path: { report_id: id.value }, query: { brand_id: ctx.brandId! } }, parseAs: "blob",
    }));
    const r = s.data.value!;
    downloadBlob(blob as unknown as Blob, `report-${r.period_end.replaceAll("-", "")}.pptx`);
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "下载失败";
  } finally {
    busy.value = false;
  }
}
const print = () => window.print();
</script>

<template>
  <div>
    <div class="spread bar no-print">
      <RouterLink :to="{ name: 'reports' }" class="small">← 全部报告</RouterLink>
      <div v-if="s.data.value" class="row">
        <button :disabled="busy" @click="download">下载 PPT</button>
        <button @click="print">打印 / 存 PDF</button>
      </div>
    </div>
    <p v-if="error" class="notice err no-print" role="alert">{{ error }}</p>
    <AsyncState :s="s" :rows="6">
      <div v-if="s.data.value" class="card doc">
        <ReportView :report="s.data.value" :delivery-name="ctx.me?.delivery.name ?? ''" :brand-name="brandName" />
      </div>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.bar { margin-bottom: 12px; }
@media print {
  .doc { border: 0; padding: 0; }
}
</style>
