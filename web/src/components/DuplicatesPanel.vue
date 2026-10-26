<script setup lang="ts">
// F-04 问题相似度去重：规则算法、零成本，按需检查。只给建议：每组建议保留层级最高、最早建的一条，
// 合并要人工确认（被合并的软删除，历史检测数据保留）。相似度是去掉标点后相邻两字的重合度，不是语义判断
import { reactive, ref } from "vue";
import { ApiError, api, unwrap, type Schemas } from "../api/client";
import { useBrand } from "../lib/brand";
import { TIER_LABEL } from "../lib/format";

const props = withDefaults(defineProps<{ canEdit?: boolean }>(), { canEdit: true });
const emit = defineEmits<{ merged: [] }>();
const { path } = useBrand();
const P = "/api/admin/workspaces/{workspace_id}/brands/{brand_id}/questions" as const;
const threshold = ref(0.5);
const result = ref<Schemas["DuplicatesOut"] | null>(null);
const keep = reactive<Record<number, number>>({});
const busy = ref(false);
const error = ref("");

async function check() {
  busy.value = true;
  error.value = "";
  try {
    result.value = await unwrap(api.GET(`${P}/duplicates`, { params: { path: path.value, query: { threshold: threshold.value } } }));
    result.value.groups.forEach((g, i) => (keep[i] = g.keep_id));
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "检查失败";
  } finally {
    busy.value = false;
  }
}
async function merge(i: number) {
  const g = result.value!.groups[i];
  const keepId = keep[i];
  const removeIds = g.members.map((m) => m.id).filter((id) => id !== keepId);
  if (!confirm(`保留 1 条，合并掉 ${removeIds.length} 条？被合并的问题停止监测，历史数据保留`)) return;
  busy.value = true;
  try {
    await unwrap(api.POST(`${P}/dedupe`, { params: { path: path.value }, body: { keep_id: keepId, remove_ids: removeIds } }));
    result.value!.groups.splice(i, 1);
    emit("merged");
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "合并失败";
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="card">
    <div class="spread">
      <h2>重复问题检查</h2>
      <div class="row">
        <label class="small">相似度 ≥
          <select v-model.number="threshold" aria-label="相似度门槛"><option v-for="t in [0.4, 0.5, 0.6, 0.7, 0.8]" :key="t" :value="t">{{ t * 100 }}%</option></select>
        </label>
        <button :disabled="busy" @click="check">{{ busy ? "检查中…" : "检查" }}</button>
      </div>
    </div>
    <p class="muted small">语义重复的问题重复监测就是重复花钱。按字面相似度找，门槛越低找得越多、误报也越多，合并前请确认</p>
    <p v-if="error" class="notice err small" role="alert">{{ error }}</p>
    <template v-if="result">
      <p v-if="!result.groups.length" class="muted">检查了 {{ result.checked }} 个问题，没有发现相似度 ≥ {{ result.threshold * 100 }}% 的重复</p>
      <p v-else class="muted small">检查了 {{ result.checked }} 个问题，发现 {{ result.groups.length }} 组疑似重复</p>
      <div v-for="(g, i) in result.groups" :key="g.keep_id" class="group">
        <label v-for="m in g.members" :key="m.id" class="member">
          <input v-model="keep[i]" type="radio" :name="`keep-${i}`" :value="m.id" :disabled="!props.canEdit" />
          <span>{{ m.text }}</span>
          <span class="muted small">{{ TIER_LABEL[m.tier] }}<template v-if="m.id !== g.keep_id"> · 相似 {{ Math.round(m.similarity * 100) }}%</template><template v-else> · 建议保留</template></span>
        </label>
        <button v-if="props.canEdit" :disabled="busy" @click="merge(i)">保留选中的，合并其余</button>
      </div>
    </template>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.group { border-top: 1px solid var(--grid); padding: 10px 0; display: grid; gap: 6px; justify-items: start; }
.member { display: flex; gap: 8px; align-items: baseline; flex-wrap: wrap; }
</style>
