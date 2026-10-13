// 页面数据加载（D-12：空态 / 加载态完整，跨境延迟下不能像卡死）
// - 首次加载显示骨架；超过 3 秒提示「网络较慢，仍在加载」
// - 重新加载时保留上一次的内容（降低透明度），不闪白、不跳布局
import { onMounted, ref, shallowRef, watch, type Ref, type WatchSource } from "vue";
import { ApiError } from "../api/client";

export const SLOW_AFTER_MS = 3000;

export interface AsyncState<T> {
  data: Ref<T | null>;
  error: Ref<string | null>;
  loading: Ref<boolean>;
  slow: Ref<boolean>;
  reload: () => Promise<void>;
}

export function useAsync<T>(load: () => Promise<T>, deps: WatchSource[] = []): AsyncState<T> {
  const data = shallowRef<T | null>(null) as Ref<T | null>;
  const error = ref<string | null>(null);
  const loading = ref(false);
  const slow = ref(false);
  let seq = 0;

  async function reload(): Promise<void> {
    const mine = ++seq;
    loading.value = true;
    error.value = null;
    slow.value = false;
    const timer = setTimeout(() => mine === seq && (slow.value = true), SLOW_AFTER_MS);
    try {
      const result = await load();
      if (mine === seq) data.value = result;
    } catch (e) {
      if (mine === seq) error.value = e instanceof ApiError ? e.message : "加载失败，请重试";
    } finally {
      clearTimeout(timer);
      if (mine === seq) {
        loading.value = false;
        slow.value = false;
      }
    }
  }

  onMounted(reload);
  if (deps.length) watch(deps, reload);
  return { data, error, loading, slow, reload };
}
