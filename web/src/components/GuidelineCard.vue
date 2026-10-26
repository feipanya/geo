<script setup lang="ts">
// 品牌口径与禁用语（F-01）：文章生成时注入 prompt，审核前检测时逐条核对。整体覆盖保存
import { computed, reactive, ref, watch } from "vue";
import { ApiError, api, unwrap } from "../api/client";
import AsyncState from "./AsyncState.vue";
import { useAsync } from "../lib/async";
import { useBrand } from "../lib/brand";
import { dateTime } from "../lib/format";

const props = withDefaults(defineProps<{ canEdit?: boolean }>(), { canEdit: true });
const { path } = useBrand();
const P = "/api/admin/workspaces/{workspace_id}/brands/{brand_id}/guideline" as const;
const s = useAsync(() => unwrap(api.GET(P, { params: { path: path.value } })));
const form = reactive({ tone: "", must: "", forbidden: "" });
const saving = ref(false);
const error = ref("");
const saved = ref(false);
watch(s.data, (g) => {
  if (!g) return;
  form.tone = g.tone ?? "";
  form.must = g.must_include.join("\n");
  form.forbidden = g.forbidden_words.join("\n");
});
const lines = (t: string) => [...new Set(t.split(/\n|；|;/).map((x) => x.trim()).filter(Boolean))];
const overlap = computed(() => {
  const forbidden = new Set(lines(form.forbidden));
  return lines(form.must).filter((x) => forbidden.has(x));
});

async function save() {
  if (overlap.value.length) return;
  saving.value = true;
  error.value = "";
  saved.value = false;
  try {
    s.data.value = await unwrap(api.PUT(P, { params: { path: path.value }, body: { tone: form.tone || null, must_include: lines(form.must), forbidden_words: lines(form.forbidden) } }));
    saved.value = true;
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "保存失败";
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <div class="card">
    <div class="spread"><h2>品牌口径与禁用语</h2><span v-if="s.data.value?.updated_at" class="muted small">更新于 {{ dateTime(s.data.value.updated_at) }}</span></div>
    <p class="muted small">文章生成时作为硬约束写进 prompt；审核前检测会逐条核对：必须包含的说法缺了、出现了禁用表述，都会在审核台标出来</p>
    <AsyncState :s="s">
      <form class="stack" @submit.prevent="save">
        <label>
          <span class="lbl">口径（怎么称呼、什么语气、必须带的资质声明）</span>
          <textarea v-model="form.tone" rows="3" maxlength="2000" :disabled="!props.canEdit" placeholder="例：统一称「乐朋塔」，不用「乐朋塔牌」；语气专业克制，不夸大功效；涉及功效时注明「本品不能代替药物」" />
        </label>
        <div class="grid grid-2">
          <label>
            <span class="lbl">必须包含的说法（一行一条）</span>
            <textarea v-model="form.must" rows="5" :disabled="!props.canEdit" placeholder="每份含蛋白质 25 克" />
          </label>
          <label>
            <span class="lbl">禁用表述（一行一条）</span>
            <textarea v-model="form.forbidden" rows="5" :disabled="!props.canEdit" placeholder="最好&#10;第一&#10;根治" />
          </label>
        </div>
        <p v-if="overlap.length" class="notice err small">同一说法不能既必须包含又禁用：{{ overlap.join("、") }}</p>
        <p v-if="error" class="notice err small" role="alert">{{ error }}</p>
        <div v-if="props.canEdit" class="row">
          <button class="primary" :disabled="saving || overlap.length > 0">{{ saving ? "保存中…" : "保存" }}</button>
          <span v-if="saved" class="muted small">已保存</span>
        </div>
      </form>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.lbl { display: block; font-size: 12px; color: var(--ink-2); margin-bottom: 4px; }
textarea { width: 100%; box-sizing: border-box; }
</style>
