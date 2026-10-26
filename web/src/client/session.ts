// 客户视图的登录态：当前账号、交付品牌（白标）、当前品牌。只调 /api/client，不碰管理端接口。
import { reactive } from "vue";
import { accessUserType, api, refreshAccessToken, setAccessToken, unwrap, type Schemas } from "../api/client";

type Me = Schemas["ClientMeOut"];

export const ctx = reactive({
  me: null as Me | null,
  brandId: null as number | null,
  internal: false, // 内部账号打开了客户视图：送回管理端
  ready: false,
});

const BRAND_KEY = "client.brand";

export async function bootstrap(): Promise<void> {
  if (await refreshAccessToken()) await loadMe();
  ctx.ready = true;
}

export async function loadMe(): Promise<void> {
  if (accessUserType() !== "client") {
    ctx.internal = true;
    return;
  }
  const me = await unwrap(api.GET("/api/client/me"));
  ctx.me = me;
  let saved: number | null = null;
  try {
    saved = Number(localStorage.getItem(BRAND_KEY)) || null;
  } catch {
    /* 隐私模式存不了，无所谓 */
  }
  ctx.brandId = me.brands.find((b) => b.id === saved)?.id ?? me.brands[0]?.id ?? null;
}

export async function signedIn(accessToken: string, userType: string): Promise<void> {
  setAccessToken(accessToken, userType);
  await loadMe();
}

export async function signOut(): Promise<void> {
  try {
    await api.POST("/api/auth/logout");
  } finally {
    setAccessToken(null);
    ctx.me = null;
  }
}

export function chooseBrand(id: number): void {
  ctx.brandId = id;
  try {
    localStorage.setItem(BRAND_KEY, String(id));
  } catch {
    /* 同上 */
  }
}

/** 白标名称：没设置时是后端给的中性名称 */
export function deliveryName(): string {
  return ctx.me?.delivery.name ?? "";
}
