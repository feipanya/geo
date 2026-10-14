<script setup lang="ts">
// H-19 字典维护：平台（供应商新增平台时登记，代码须与供应商一致）、监测地域、行业分类。
// 停用的平台不再出现在监测配置的可选项里，历史数据不受影响。所有修改记入审计日志。
import { reactive, ref, watch } from "vue";
import { ApiError, api, unwrap, type Schemas } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";

type Platform = Schemas["DictPlatformOut"];
const platforms = useAsync(() => unwrap(api.GET("/api/system/dicts/platforms")));
const regions = useAsync(() => unwrap(api.GET("/api/system/dicts/regions")));
const industries = useAsync(() => unwrap(api.GET("/api/system/dicts/industries")));
const error = ref("");
const notice = ref("");

async function patch(p: Platform, body: Schemas["DictPlatformPatch"]) {
  error.value = "";
  try {
    await unwrap(api.PATCH("/api/system/dicts/platforms/{code}", { params: { path: { code: p.code } }, body }));
    await platforms.reload();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "保存失败";
  }
}
const np = reactive({ code: "", name: "", supports_reasoning: true, is_mobile: false });
async function addPlatform() {
  error.value = "";
  try {
    await unwrap(api.POST("/api/system/dicts/platforms", { body: { ...np, is_enabled: false, sort_order: 100 } }));
    Object.assign(np, { code: "", name: "", supports_reasoning: true, is_mobile: false });
    notice.value = "已登记（默认停用）：确认供应商已支持后再启用";
    await platforms.reload();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "登记失败";
  }
}

// 地域与行业：文本框一行一项，保存时整体覆盖
const regionText = ref("");
const industryText = ref("");
watch(() => regions.data.value, (v) => (regionText.value = (v ?? []).map((r) => `${r.code} ${r.name}`).join("\n")), { immediate: true });
watch(() => industries.data.value, (v) => (industryText.value = (v ?? []).join("\n")), { immediate: true });
async function saveRegions() {
  error.value = notice.value = "";
  const items = regionText.value.split("\n").map((l) => l.trim()).filter(Boolean).map((l) => {
    const [code, ...rest] = l.split(/\s+/);
    return { code, name: rest.join(" ") || code };
  });
  try {
    await unwrap(api.PUT("/api/system/dicts/regions", { body: { items } }));
    notice.value = `地域已保存（${items.length} 项）`;
    await regions.reload();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "保存失败";
  }
}
async function saveIndustries() {
  error.value = notice.value = "";
  const items = industryText.value.split("\n").map((l) => l.trim()).filter(Boolean);
  try {
    await unwrap(api.PUT("/api/system/dicts/industries", { body: { items } }));
    notice.value = `行业已保存（${items.length} 项）`;
    await industries.reload();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "保存失败";
  }
}
</script>

<template>
  <div>
    <div class="page-head">
      <h1>字典维护</h1>
      <p class="sub">平台代码须与数据源一致；地域与行业供监测配置、客户资料选择用。</p>
    </div>
    <p v-if="notice" class="notice small" style="margin-bottom: 12px">{{ notice }}</p>
    <p v-if="error" class="notice err small" style="margin-bottom: 12px">{{ error }}</p>

    <div class="card table-wrap" style="margin-bottom: 12px">
      <h2>平台</h2>
      <AsyncState :s="platforms" :rows="4">
        <table class="data">
          <thead><tr><th>代码</th><th>名称</th><th>支持深度思考</th><th>移动端</th><th class="r">排序</th><th>状态</th></tr></thead>
          <tbody>
            <tr v-for="p in platforms.data.value" :key="p.code" :class="{ off: !p.is_enabled }">
              <td class="small">{{ p.code }}</td>
              <td><input :value="p.name" class="name" :aria-label="`${p.code} 名称`" @change="patch(p, { name: ($event.target as HTMLInputElement).value })" /></td>
              <td><input type="checkbox" :checked="p.supports_reasoning" :aria-label="`${p.code} 支持深度思考`" @change="patch(p, { supports_reasoning: !p.supports_reasoning })" /></td>
              <td><input type="checkbox" :checked="p.is_mobile" :aria-label="`${p.code} 移动端`" @change="patch(p, { is_mobile: !p.is_mobile })" /></td>
              <td class="r"><input :value="p.sort_order" type="number" min="0" class="order num" :aria-label="`${p.code} 排序`" @change="patch(p, { sort_order: Number(($event.target as HTMLInputElement).value) })" /></td>
              <td><button class="link" @click="patch(p, { is_enabled: !p.is_enabled })">{{ p.is_enabled ? "启用中" : "已停用" }}</button></td>
            </tr>
          </tbody>
        </table>
      </AsyncState>
      <form class="row add" @submit.prevent="addPlatform">
        <input v-model="np.code" required pattern="[a-z][a-z0-9_]{1,39}" placeholder="代码，如 kimi" aria-label="平台代码" />
        <input v-model="np.name" required maxlength="40" placeholder="名称" aria-label="平台名称" />
        <label class="row small"><input v-model="np.supports_reasoning" type="checkbox" />支持深度思考</label>
        <label class="row small"><input v-model="np.is_mobile" type="checkbox" />移动端</label>
        <button>登记新平台</button>
      </form>
    </div>

    <div class="grid grid-2">
      <div class="card stack">
        <h2>监测地域</h2>
        <p class="muted small">一行一项：「代码 名称」，如 <code>110000 北京</code>。保存时整体覆盖。</p>
        <AsyncState :s="regions" :rows="3"><textarea v-model="regionText" aria-label="监测地域" /></AsyncState>
        <div><button class="primary" @click="saveRegions">保存地域</button></div>
      </div>
      <div class="card stack">
        <h2>行业分类</h2>
        <p class="muted small">一行一个行业，重复的自动去掉。</p>
        <AsyncState :s="industries" :rows="3"><textarea v-model="industryText" aria-label="行业分类" /></AsyncState>
        <div><button class="primary" @click="saveIndustries">保存行业</button></div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.off td { color: var(--muted); }
.name { width: 140px; }
.order { width: 72px; text-align: right; }
.add { margin-top: 12px; }
code { font-size: 12px; }
</style>
