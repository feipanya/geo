// 平台代码 → 中文名：整个前端共用一份，首次用到时拉一次字典并缓存（字典很小，改动极少）。
import { reactive } from "vue";
import { api, unwrap } from "../api/client";

const names = reactive<Record<string, string>>({});
let loading: Promise<void> | null = null;

export function usePlatformNames(): (code: string) => string {
  loading ??= unwrap(api.GET("/api/admin/dicts/platforms"))
    .then((rows) => rows.forEach((p) => (names[p.code] = p.name)))
    .catch(() => {
      loading = null; // 失败了下次再试；拿不到名字时显示代码，不影响页面
    });
  return (code: string) => names[code] ?? code;
}
