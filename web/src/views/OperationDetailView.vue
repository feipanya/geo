<script setup lang="ts">
// E-05 – E-08 运营中心展开：① 规则摘要 ② 竞品为什么被提及（大模型归因，预生成） ③ 建议 + 一键动作 ④ 证据链。
// 设计原则：每条结论都能点进下一步动作；只能看不能做的页面两周后没人打开。
import { computed, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { api, unwrap } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { waitJob } from "../lib/jobs";
import { usePlatformNames } from "../lib/platforms";
import { OWNER_LABEL, QUADRANT_LABEL, REASON_LABEL, SENTIMENT_LABEL, dateTime, frac, pp } from "../lib/format";
import { canCreateTasks } from "../lib/session";
import { useTaskAction } from "../lib/tasks";

const route = useRoute();
const router = useRouter();
const { path, ws, brand } = useBrand();
const qid = computed(() => Number(route.params.question));
const runDate = computed(() => (route.query.run_date as string) || null);
const s = useAsync(
  () =>
    unwrap(api.GET("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/operation/daily/{question_id}", {
      params: { path: { ...path.value, question_id: qid.value }, query: { run_date: runDate.value } },
    })),
  [qid, runDate],
);
const task = useTaskAction();
const canAct = computed(() => canCreateTasks(ws.value));
async function act(key: string) {
  const d = s.data.value;
  if (!d) return;
  const r = await task.run(key, () =>
    unwrap(api.POST("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/operation/actions", {
      params: { path: path.value },
      body: { run_date: d.run_date, question_id: d.question_id, key },
    })),
  );
  if (r) await s.reload();
}
const platformName = usePlatformNames();
const regen = ref({ busy: false, error: "" });
async function regenerate() {
  const d = s.data.value;
  if (!d) return;
  regen.value = { busy: true, error: "" };
  try {
    const { task_id } = await unwrap(api.POST("/api/admin/workspaces/{workspace_id}/brands/{brand_id}/operation/attributions/regenerate", {
      params: { path: path.value },
      body: { run_date: d.run_date, question_id: d.question_id },
    }));
    const job = await waitJob(task_id);
    regen.value = { busy: false, error: job.status === "succeeded" ? "" : (job.error ?? "重新生成失败") };
    await s.reload();
  } catch (e) {
    regen.value = { busy: false, error: e instanceof Error ? e.message : "重新生成失败" };
  }
}
function follow(action: string) {
  if (action === "view_keywords") void router.push({ name: "keywords", params: { ws: ws.value, brand: brand.value } });
}
const CONFIDENCE: Record<string, string> = { high: "高", medium: "中", low: "低" };
const GAP: Record<string, string> = { no_content: "没有相关内容被搜到", weak_content: "内容被搜到但说服力不足", no_brand_binding: "内容被引用但品牌没露出", mixed: "多种原因并存" };
const SOURCE: Record<string, string> = { rule: "规则", llm: "大模型", "rule+llm": "规则 · 大模型改写" };
</script>

<template>
  <div>
    <AsyncState :s="s" :rows="6">
      <template v-if="s.data.value">
        <div class="page-head">
          <RouterLink :to="{ name: 'operation', params: { ws, brand }, query: { run_date: s.data.value.run_date } }" class="small">← 运营中心</RouterLink>
          <h1>{{ s.data.value.question }}</h1>
          <p class="sub">{{ s.data.value.run_date }} · 当天提及 {{ frac(s.data.value.day.x, s.data.value.day.n) }} · 近 7 日 {{ frac(s.data.value.rolling.x, s.data.value.rolling.n) }} vs 前 7 日 {{ frac(s.data.value.rolling.previous.x, s.data.value.rolling.previous.n) }}（{{ s.data.value.rolling.significant ? pp(s.data.value.rolling.change_pp) : REASON_LABEL[s.data.value.rolling.reason] }}）</p>
        </div>

        <div class="card">
          <h2>① 结果摘要</h2>
          <p class="summary">{{ s.data.value.summary }}</p>
        </div>

        <div class="card" style="margin-top: 12px">
          <div class="spread">
            <h2>② 竞品为什么被提及</h2>
            <div class="head-actions">
              <span v-if="s.data.value.attribution?.confidence" class="tag" :class="'conf-' + s.data.value.attribution.confidence">置信度：{{ CONFIDENCE[s.data.value.attribution.confidence] }}</span>
              <button v-if="canAct && s.data.value.tier === 'core'" :disabled="regen.busy" @click="regenerate">{{ regen.busy ? "生成中…" : s.data.value.attribution ? "重新生成" : "立即生成" }}</button>
            </div>
          </div>
          <p v-if="regen.error" class="notice err small">{{ regen.error }}</p>
          <template v-if="s.data.value.attribution?.status === 'succeeded'">
            <p>{{ s.data.value.attribution.competitor_reason }}</p>
            <p v-if="s.data.value.attribution.gap_type" class="muted small">差距类型：{{ GAP[s.data.value.attribution.gap_type] ?? s.data.value.attribution.gap_type }}</p>
            <p>{{ s.data.value.attribution.gap_analysis }}</p>
            <p v-if="s.data.value.attribution.platform_specific" class="small">平台倾向：{{ s.data.value.attribution.platform_specific }}</p>
            <p v-if="!s.data.value.attribution.has_reasoning" class="notice warn small">各平台都没有推理过程（非深度思考模式），这条结论只是从回答正文推断的，置信度一律记为低，仅供参考</p>
            <ul v-if="s.data.value.attribution.evidence.length" class="small refs">
              <li v-for="e in s.data.value.attribution.evidence" :key="e.index">[{{ e.index }}] <a :href="e.url" target="_blank" rel="noopener noreferrer">{{ e.title || e.url }}</a> <span class="muted">{{ e.domain }} · {{ OWNER_LABEL[e.owner_type ?? "third"] }} · {{ e.platforms.map(platformName).join("、") }} 引用</span></li>
            </ul>
            <p v-if="s.data.value.attribution.suggestion_error" class="muted small">大模型建议这次没生成（{{ s.data.value.attribution.suggestion_error }}），下面只有规则建议。</p>
            <p class="muted small">{{ s.data.value.attribution.model }} · prompt {{ s.data.value.attribution.prompt_version }} · {{ dateTime(s.data.value.attribution.generated_at) }}</p>
          </template>
          <p v-else-if="s.data.value.attribution?.status === 'skipped'" class="muted">当天各平台都把本品排在第一，不需要归因。</p>
          <p v-else-if="s.data.value.attribution?.status === 'failed'" class="notice err small">归因生成失败：{{ s.data.value.attribution.error }}。规则摘要与建议不受影响。</p>
          <p v-else-if="s.data.value.tier === 'core'" class="muted">还没有归因结果：核心层全部检测完成后自动生成，每天还有一次兜底。下面的规则建议不依赖大模型，照常可用。</p>
          <p v-else class="muted">归因只做核心层问题（每个问题每天一次大模型调用）。下面的规则建议照常可用。</p>
        </div>

        <div class="card" style="margin-top: 12px">
          <h2>③ 优化建议</h2>
          <div v-if="task.message.value" class="notice small" style="margin-bottom: 8px">{{ task.message.value }} · <RouterLink :to="{ name: 'tasks', params: { ws, brand } }">查看内容任务</RouterLink></div>
          <div v-if="task.error.value" class="notice err small" style="margin-bottom: 8px">{{ task.error.value }}</div>
          <p v-if="!s.data.value.suggestions.length" class="muted">当天各平台都是理想态（我的内容被引用且品牌被提及），保持即可。</p>
          <div v-for="sg in s.data.value.suggestions" :key="sg.key" class="suggestion">
            <div>
              <div>{{ sg.text }}</div>
              <div class="muted small">{{ SOURCE[sg.source] }}<template v-if="sg.rationale"> · 规则原文：{{ sg.rationale }}</template><template v-if="sg.expected_impact"> · 预期收益 {{ CONFIDENCE[sg.expected_impact] }}</template></div>
            </div>
            <div class="act">
              <button v-if="sg.kind === 'link'" @click="follow(sg.action)">{{ sg.action_label }}</button>
              <RouterLink v-else-if="sg.task_id" :to="{ name: 'tasks', params: { ws, brand } }" class="tag">已建任务 #{{ sg.task_id }}</RouterLink>
              <button v-else-if="canAct" class="primary" :disabled="task.busy.value === sg.key" @click="act(sg.key)">{{ sg.action_label }}</button>
              <span v-else class="muted small">需要运营权限</span>
            </div>
          </div>
        </div>

        <div class="card table-wrap" style="margin-top: 12px">
          <h2>④ 证据链</h2>
          <table class="data">
            <thead><tr><th>平台</th><th class="r">本品位置</th><th>情感</th><th>象限</th><th>排名前 3</th><th>存证</th></tr></thead>
            <tbody>
              <tr v-for="a in s.data.value.answers" :key="a.answer_id">
                <td>{{ a.platform_name }}<div class="muted small">{{ a.mode === "reasoning_search" ? "深度思考" : "联网搜索" }}<template v-if="a.has_reasoning"> · 有推理过程</template></div></td>
                <td class="r">{{ a.mention_position ?? "未提及" }}<div v-if="a.is_corrected" class="muted small">已校正</div><div v-if="a.llm_filled" class="muted small">本地模型补算</div></td>
                <td>{{ a.sentiment ? SENTIMENT_LABEL[a.sentiment] : "—" }}<div v-if="a.negatives.length" class="small neg">{{ a.negatives.join("、") }}</div></td>
                <td>{{ QUADRANT_LABEL[a.quadrant] }}</td>
                <td class="small">{{ a.top_brands.join("、") || "—" }}</td>
                <td class="small">
                  <RouterLink :to="{ name: 'answer', params: { ws, brand, answer: a.answer_id } }">原文快照</RouterLink>
                  <template v-if="a.screenshot_url"> · <a :href="a.screenshot_url" target="_blank" rel="noopener noreferrer">截图</a></template>
                  <span v-else-if="a.screenshot_status === 'pending'" class="muted"> · 截图转存中</span>
                  <template v-if="a.share_url"> · <a :href="a.share_url" target="_blank" rel="noopener noreferrer">分享链接</a></template>
                  <div class="muted">{{ dateTime(a.completed_at) }} · {{ a.provider }}/{{ a.provider_version ?? "-" }}</div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.summary { margin: 0; line-height: 1.8; }
.suggestion { display: flex; justify-content: space-between; gap: 12px; padding: 10px 0; border-bottom: 1px solid var(--grid); }
.suggestion:last-child { border-bottom: 0; }
.act { flex: none; }
.refs { margin: 6px 0; padding-left: 18px; }
.head-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.neg { color: var(--critical); }
.conf-high { color: var(--good-text); }
.conf-low { color: var(--critical); }
@media (max-width: 720px) {
  .suggestion { flex-direction: column; }
}
</style>
