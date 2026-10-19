<script setup lang="ts">
// 竞品与口碑：AI 回答里哪些品牌和你一起被推荐、谁排在你前面；AI 怎么评价你（正面 / 负面的词）
import { ref } from "vue";
import { api, unwrap } from "../../api/client";
import AsyncState from "../../components/AsyncState.vue";
import { useAsync } from "../../lib/async";
import { frac, pct, rank } from "../../lib/format";
import ExportChart from "../ExportChart.vue";
import { ctx } from "../session";

const days = ref(30);
const s = useAsync(
  () => unwrap(api.GET("/api/client/monitor/competitors", { params: { query: { brand_id: ctx.brandId!, days: days.value } } })),
  [() => ctx.brandId, days],
);
const KIND: Record<string, string> = { own: "本品牌", competitor: "竞品", other: "其他品牌" };
</script>

<template>
  <div>
    <div class="page-head spread">
      <div><h1>竞品与口碑</h1><p v-if="s.data.value" class="sub">{{ s.data.value.window.start }} — {{ s.data.value.window.end }}，共 {{ s.data.value.answers }} 条回答</p></div>
      <select v-model.number="days" aria-label="时间范围"><option :value="7">近 7 天</option><option :value="30">近 30 天</option><option :value="90">近 90 天</option></select>
    </div>
    <AsyncState :s="s" :empty="!s.data.value?.answers" empty-text="这段时间还没有监测数据" :rows="6">
      <template v-if="s.data.value">
        <div class="card table-wrap">
          <div class="spread"><h2>品牌出现榜</h2><ExportChart name="品牌出现榜" /></div>
          <table class="data">
            <thead><tr><th>品牌</th><th class="r">出现率</th><th class="r">平均名次</th><th class="r hide-sm">第 1 名</th><th class="r hide-sm">前 3 名</th><th class="r">排在本品牌前</th></tr></thead>
            <tbody>
              <tr v-for="b in s.data.value.board" :key="b.name + b.kind" :class="{ own: b.kind === 'own' }">
                <td>{{ b.name }} <span class="tag">{{ KIND[b.kind] }}</span></td>
                <td class="r">{{ pct(b.appearance.value) }} <span class="muted small">{{ frac(b.appearance.x, b.appearance.n) }}</span></td>
                <td class="r">{{ rank(b.avg_rank) }}</td>
                <td class="r hide-sm">{{ b.top1 }}</td>
                <td class="r hide-sm">{{ b.top3 }}</td>
                <td class="r">{{ b.kind === "own" ? "—" : b.ahead_of_own }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="grid grid-2" style="margin-top: 12px">
          <div v-for="g in [{ t: 'AI 的正面评价', rows: s.data.value.praise }, { t: 'AI 的负面评价', rows: s.data.value.criticism }]" :key="g.t" class="card">
            <div class="spread"><h2>{{ g.t }}</h2><ExportChart :name="g.t" /></div>
            <p v-if="!g.rows.length" class="muted">这段时间没有</p>
            <ul class="words">
              <li v-for="w in g.rows" :key="w.word">
                <b>{{ w.word }}</b> <span class="muted small">{{ w.count }} 条回答<template v-if="w.rising">，比上一期多</template> · {{ w.platforms.join("、") }}</span>
                <div v-if="w.contexts[0]" class="muted small ctx">“{{ w.contexts[0] }}”</div>
              </li>
            </ul>
          </div>
        </div>
        <div class="grid grid-2" style="margin-top: 12px">
          <div v-for="p in s.data.value.by_platform" :key="p.platform_code" class="card">
            <h2>{{ p.platform_name }}</h2>
            <ol class="leaders">
              <li v-for="l in p.leaders" :key="l.name"><span :class="{ strong: l.kind === 'own' }">{{ l.name }}</span> <span class="muted small">{{ frac(l.appearance.x, l.appearance.n) }}</span></li>
            </ol>
          </div>
        </div>
      </template>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
tr.own td { font-weight: 600; }
.words { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 8px; }
.ctx { margin-top: 2px; }
.leaders { margin: 0; padding-left: 20px; }
.strong { font-weight: 600; }
</style>
