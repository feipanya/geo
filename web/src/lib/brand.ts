import { computed } from "vue";
import { useRoute } from "vue-router";

/** 当前路由上的客户与品牌，作为 API 的路径参数。 */
export function useBrand() {
  const route = useRoute();
  const ws = computed(() => Number(route.params.ws));
  const brand = computed(() => Number(route.params.brand));
  const path = computed(() => ({ workspace_id: ws.value, brand_id: brand.value }));
  return { ws, brand, path };
}
