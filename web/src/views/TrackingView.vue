<script setup lang="ts">
// E-11 作品引用追踪 + F-18 外部已发布文章登记（MVP 阶段文章在系统外发布）
import { reactive, ref } from "vue";
import { useRouter } from "vue-router";
import { ApiError, api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import ExportPng from "../components/ExportPng.vue";
import Sparkbars from "../components/Sparkbars.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { dateTime, pct } from "../lib/format";

const router = useRouter();
const { path, ws, brand } = useBrand();
const days = ref(30);
const s = useAsync(() => unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/tracking/articles", { params: { path: path.value, query: { days: days.value } } })), [days]);
const lag = useAsync(() => unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/tracking/lag-stats", { params: { path: path.value } })));
const questions = useAsync(() => unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/questions", { params: { path: path.value, query: { page_size: 200, active: true } } })));
const adding = ref(false);
const error = ref("");
const form = reactive({ url: "", title: "", published_at: "", target_question_id: "" as string, platform_type: "" });

async function register() {
  error.value = "";
  try {
    await unwrap(api.POST("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/tracking/articles", {
      params: { path: path.value },
      body: {
        url: form.url, title: form.title, published_at: new Date(form.published_at).toISOString(),
        target_question_id: form.target_question_id ? Number(form.target_question_id) : null,
        platform_type: (form.platform_type || null) as "zhihu" | null,
      },
    }));
    Object.assign(form, { url: "", title: "", published_at: "", target_question_id: "", platform_type: "" });
    adding.value = false;
    await s.reload();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "登记失败";
  }
}
function open(id: number) {
  void router.push({ name: "tracked", params: { ws: ws.value, brand: brand.value, tracked: id } });
}
const days7 = (d: number | null) => (d === null ? "—" : `${d} 天`);
const median = (m: { median: number | null }) => (m.median === null ? "—" : `${m.median} 天`);
const MILESTONES = [["referenced", "首次被搜到"], ["cited", "首次被引用"], ["mention", "首次带来提及"]] as const;
</script>

<template>
  <div>
    <div class="page-head spread">
      <div><h1>作品引用追踪</h1><p class="sub">被引率 = 被引用的回答数 / 同期有效回答数（「今日引用 2/3,767 次」的口径）</p></div>
      <div class="row">
        <select v-model.number="days"><option :value="7">近 7 日</option><option :value="30">近 30 日</option><option :value="90">近 90 日</option></select>
        <button class="primary" @click="adding = !adding">{{ adding ? "收起" : "登记外部文章" }}</button>
      </div>
    </div>
    <form v-if="adding" class="card stack" style="margin-bottom: 12px" @submit.prevent="register">
      <h2>登记已发布的文章</h2>
      <p class="muted small">发布时间是滞后期与前后对比的起点，补不回来，务必填准。链接请填展开后的原文链接（短链无法与信源比对）。</p>
      <div class="form-grid">
        <label class="field">文章链接 *<input v-model="form.url" type="url" required /></label>
        <label class="field">标题 *<input v-model="form.title" required maxlength="300" /></label>
        <label class="field">发布时间 *<input v-model="form.published_at" type="datetime-local" required /></label>
        <label class="field">目标问题<select v-model="form.target_question_id"><option value="">不指定</option><option v-for="q in questions.data.value?.items ?? []" :key="q.id" :value="String(q.id)">{{ q.text }}</option></select></label>
        <label class="field">发布平台<select v-model="form.platform_type"><option value="">—</option><option value="zhihu">知乎</option><option value="wechat_mp">公众号</option><option value="baijiahao">百家号</option><option value="toutiao">头条</option><option value="bilibili">B 站</option><option value="official_site">官网</option><option value="other">其他</option></select></label>
      </div>
      <div class="row"><button class="primary">登记</button><span v-if="error" class="notice err">{{ error }}</span></div>
    </form>
    <div v-if="lag.data.value?.articles" class="card table-wrap" style="margin-bottom: 12px">
      <div class="spread"><h2>收录滞后期（按平台，{{ lag.data.value.articles }} 篇填了发布时间的文章）</h2><ExportPng name="收录滞后期" /></div>
      <table class="data">
        <thead><tr><th>平台</th><th v-for="[k, label] in MILESTONES" :key="k" class="r">{{ label }}（中位数）</th></tr></thead>
        <tbody>
          <tr v-for="p in [lag.data.value.overall, ...lag.data.value.by_platform]" :key="p.platform_code" :class="{ total: p.platform_code === 'all' }">
            <td>{{ p.platform_name }}</td>
            <td v-for="[k] in MILESTONES" :key="k" class="r">{{ median(p[k]) }}<div class="muted small">{{ p[k].n }} 篇已到达<template v-if="p[k].pending">，{{ p[k].pending }} 篇未到达</template></div></td>
          </tr>
        </tbody>
      </table>
      <p class="muted small">发文 → 首次进入信源列表 → 首次被引用 → 首次带来品牌提及，按天计。这本身就是可以讲给客户的洞察。</p>
    </div>
    <AsyncState :s="s" :empty="!s.data.value?.items.length">
      <template #empty><p>还没有登记文章。</p><p class="muted">登记后，历史回答里已经引用过它的记录也会对上。</p></template>
      <div v-if="s.data.value" class="card table-wrap">
        <table class="data">
          <thead><tr><th>文章</th><th>发布</th><th class="r">被搜到</th><th class="r">被引用</th><th class="r">被引率</th><th>每日被引</th><th class="r">首次被引用</th></tr></thead>
          <tbody>
            <tr v-for="a in s.data.value.items" :key="a.id" class="clickable" tabindex="0" @click="open(a.id)" @keydown.enter="open(a.id)">
              <td>{{ a.title || a.url }}<div class="muted">{{ a.target_question ?? "未指定目标问题" }}</div></td>
              <td class="num">{{ dateTime(a.published_at).slice(0, 10) }}</td>
              <td class="r">{{ a.stats.referenced }}</td>
              <td class="r">{{ a.stats.cited }}<div class="muted">含提及 {{ a.stats.cited_with_mention }}</div></td>
              <td class="r">{{ pct(a.stats.citation_rate, 2) }}<div class="muted">{{ a.stats.cited }}/{{ a.stats.valid_answers }}</div></td>
              <td><Sparkbars :values="a.daily_cited" unit="次" /></td>
              <td class="r">{{ a.milestones.first_cited ?? "—" }}<div class="muted">发布后 {{ days7(a.milestones.days_to_cited) }}</div></td>
            </tr>
          </tbody>
        </table>
      </div>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
tr.total td { font-weight: 500; }
</style>
