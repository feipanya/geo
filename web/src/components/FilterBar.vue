<script setup lang="ts">
// 一行筛选，放在它所作用的全部内容上方：时间窗口在前，其后是层级与平台
import { onMounted, ref } from "vue";
import { api, unwrap, type Schemas } from "../api/client";

const days = defineModel<number>("days", { required: true });
const tiers = defineModel<string>("tiers", { default: "" });
const platforms = defineModel<string>("platforms", { default: "" });
// 布尔 prop 缺省时 Vue 会当成 false，所以显式给默认值
const props = withDefaults(defineProps<{ dayOptions?: number[]; showTiers?: boolean; showPlatforms?: boolean }>(), {
  dayOptions: () => [7, 14, 30],
  showTiers: true,
  showPlatforms: true,
});
const options = ref<Schemas["PlatformOut"][]>([]);
onMounted(async () => {
  if (props.showPlatforms) options.value = await unwrap(api.GET("/api/admin/dicts/platforms")).catch(() => []);
});
</script>

<template>
  <div class="row filters">
    <select v-model.number="days" aria-label="时间窗口">
      <option v-for="d in props.dayOptions" :key="d" :value="d">近 {{ d }} 日</option>
    </select>
    <select v-if="props.showTiers" v-model="tiers" aria-label="层级">
      <option value="">客户问题（不含对照组）</option>
      <option value="core">核心层</option>
      <option value="important">重要层</option>
      <option value="longtail">长尾层</option>
      <option value="control">对照组（基线）</option>
    </select>
    <select v-if="props.showPlatforms" v-model="platforms" aria-label="平台">
      <option value="">全部平台</option>
      <option v-for="p in options" :key="p.code" :value="p.code">{{ p.name }}</option>
    </select>
  </div>
</template>

<style scoped>
.filters { margin-bottom: 12px; }
</style>
