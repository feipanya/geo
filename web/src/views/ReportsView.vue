<script setup lang="ts">
// 复盘报告（G-01 / G-02）：起草 → 改稿 → 标记已审 → 发布（owner）。只有已发布的客户看得到。
// 起草会调用一次模型、产生费用；同一周期再起草是新版本，旧版本原样留着
import { computed, reactive, ref } from "vue";
import { RouterLink, useRouter } from "vue-router";
import { ApiError, api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { REPORT_STATUS } from "../lib/content";
import { bizDay, dateTime } from "../lib/format";
import { canCreateTasks } from "../lib/session";

const { path, ws } = useBrand();
const router = useRouter();
const s = useAsync(() => unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/reports", { params: { path: path.value } })));
const canWrite = computed(() => canCreateTasks(ws.value));

// 周期按北京时间的业务日算；默认截到昨天（当天的检测可能还没跑完）
const day = (iso: string, delta: number) => new Date(Date.parse(`${iso}T00:00:00Z`) + delta * 86400000).toISOString().slice(0, 10);
const today = bizDay(new Date());
const yesterday = day(today, -1);
function presets(): Record<string, [string, string]> {
  const weekday = new Date(`${today}T00:00:00Z`).getUTCDay();
  const monday = day(today, -((weekday + 6) % 7));
  const firstOfMonth = `${today.slice(0, 8)}01`;
  const lastMonthEnd = day(firstOfMonth, -1);
  return {
    last_week: [day(monday, -7), day(monday, -1)],
    last_month: [`${lastMonthEnd.slice(0, 8)}01`, lastMonthEnd],
    d7: [day(yesterday, -6), yesterday],
    d30: [day(yesterday, -29), yesterday],
  };
}
const PRESET_LABEL: Record<string, string> = { last_week: "上周（周一至周日）", last_month: "上个月", d7: "近 7 天（截至昨天）", d30: "近 30 天（截至昨天）", custom: "自定义" };
const open = ref(false);
const form = reactive({ preset: "last_week", start: presets().last_week[0], end: presets().last_week[1], title: "", platforms: [] as string[] });
const platforms = useAsync(() => unwrap(api.GET("/api/admin/dicts/platforms")));
const busy = ref(false);
const error = ref("");
function pick() {
  if (form.preset !== "custom") [form.start, form.end] = presets()[form.preset];
}

async function create() {
  busy.value = true;
  error.value = "";
  try {
    const r = await unwrap(api.POST("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/reports", {
      params: { path: path.value },
      body: { period_start: form.start, period_end: form.end, title: form.title.trim() || null, platforms: form.platforms.length ? form.platforms : null },
    }));
    await router.push({ name: "report", params: { ...router.currentRoute.value.params, id: r.report_id } });
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "提交失败";
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div>
    <div class="page-head spread">
      <div><h1>复盘报告</h1><p class="sub">按周期起草，审阅后发布给客户；数字取自起草时的数据快照，之后的人工校正不影响已发布的报告</p></div>
      <button v-if="canWrite" class="primary" @click="open = !open">{{ open ? "收起" : "起草报告" }}</button>
    </div>
    <form v-if="open" class="card new" @submit.prevent="create">
      <div class="form-grid">
        <label class="field">周期<select v-model="form.preset" @change="pick"><option v-for="(l, k) in PRESET_LABEL" :key="k" :value="k">{{ l }}</option></select></label>
        <label class="field">开始<input v-model="form.start" type="date" :max="today" :disabled="form.preset !== 'custom'" required /></label>
        <label class="field">结束<input v-model="form.end" type="date" :max="today" :disabled="form.preset !== 'custom'" required /></label>
        <label class="field">标题（可选）<input v-model="form.title" maxlength="120" placeholder="不填则按品牌与周期生成" /></label>
      </div>
      <fieldset v-if="platforms.data.value?.length" class="plats">
        <legend class="muted small">只看部分平台（可选，不选 = 全部有数据的平台）</legend>
        <label v-for="p in platforms.data.value" :key="p.code" class="check"><input v-model="form.platforms" type="checkbox" :value="p.code" />{{ p.name }}</label>
      </fieldset>
      <div class="row actions">
        <button class="primary" :disabled="busy">{{ busy ? "提交中…" : "起草" }}</button>
        <span class="muted small">会调用一次模型；周期不超过 92 天。起草完成后进入编辑页</span>
      </div>
      <p v-if="error" class="notice err small" role="alert">{{ error }}</p>
    </form>
    <AsyncState :s="s" :empty="!s.data.value?.items.length" :empty-text="canWrite ? '还没有报告：点「起草报告」选一个周期' : '还没有报告'">
      <div v-if="s.data.value" class="card table-wrap">
        <table class="data">
          <thead><tr><th>周期</th><th>标题</th><th class="r">版本</th><th>状态</th><th class="hide-sm">起草人</th><th>更新</th></tr></thead>
          <tbody>
            <tr v-for="r in s.data.value.items" :key="r.id">
              <td class="num nowrap">{{ r.period_start }} 至 {{ r.period_end }}</td>
              <td class="t"><RouterLink :to="{ name: 'report', params: { ...$route.params, id: r.id } }">{{ r.title }}</RouterLink><span v-if="r.origin === 'scheduled'" class="muted small"> · 定时起草</span></td>
              <td class="r num">v{{ r.version }}</td>
              <td class="nowrap"><span class="tag">{{ REPORT_STATUS[r.status] ?? r.status }}</span></td>
              <td class="hide-sm small">{{ r.created_by ?? "—" }}</td>
              <td class="num small nowrap">{{ dateTime(r.updated_at) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
.new { margin-bottom: 12px; }
.actions { margin-top: 12px; }
.plats { border: 0; padding: 0; margin: 12px 0 0; display: flex; flex-wrap: wrap; gap: 4px 14px; }
.plats legend { padding: 0; margin-bottom: 4px; }
.check { display: inline-flex; align-items: center; gap: 4px; font-size: 13px; }
.t { min-width: 200px; }
</style>
