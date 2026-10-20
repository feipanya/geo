// 登录态与全局上下文（当前用户、可访问的客户与品牌）。不用状态库：几项全局状态，一个 reactive 足够。
import { reactive } from "vue";
import { accessUserType, api, refreshAccessToken, setAccessToken, unwrap, type Schemas } from "../api/client";

type Me = Schemas["MeOut"];
type WorkspaceBrief = Schemas["WorkspaceBrief"];

export const session = reactive({
  me: null as Me | null,
  workspaces: [] as WorkspaceBrief[],
  ready: false,
});

export async function bootstrap(): Promise<boolean> {
  // 刷新页面后内存里的 token 没了，用 Cookie 换一个；换不到就是未登录
  if (!(await refreshAccessToken())) {
    session.ready = true;
    return false;
  }
  await loadContext();
  return true;
}

export async function loadContext(): Promise<void> {
  // 两个请求并行：跨境每个来回约 200ms，首屏少等一轮（I-01）。客户账号不调管理端接口（对它一律 403，浏览器会记成控制台错误）
  const internal = accessUserType() !== "client";
  const [me, workspaces] = await Promise.all([
    unwrap(api.GET("/api/auth/me")),
    internal ? unwrap(api.GET("/api/admin/workspaces")).catch(() => [] as WorkspaceBrief[]) : Promise.resolve([] as WorkspaceBrief[]),
  ]);
  session.me = me;
  session.workspaces = me.user_type === "internal" ? workspaces : [];
  session.ready = true;
}

export async function signedIn(accessToken: string, userType: string | null = null): Promise<void> {
  setAccessToken(accessToken, userType);
  await loadContext();
}

export async function signOut(): Promise<void> {
  try {
    await api.POST("/api/auth/logout");
  } finally {
    setAccessToken(null);
    session.me = null;
    session.workspaces = [];
  }
}

export function workspaceById(id: number): WorkspaceBrief | undefined {
  return session.workspaces.find((w) => w.id === id);
}

const LAST_KEY = "geo.last";

export function rememberContext(ws: number, brand: number): void {
  try {
    localStorage.setItem(LAST_KEY, JSON.stringify({ ws, brand }));
  } catch {
    /* 隐私模式等情况下存不了，无所谓 */
  }
}

export function lastContext(): { ws: number; brand: number } | null {
  try {
    const v = JSON.parse(localStorage.getItem(LAST_KEY) ?? "null");
    return v && typeof v.ws === "number" && typeof v.brand === "number" ? v : null;
  } catch {
    return null;
  }
}

/** 能否从诊断一键建内容任务（与后端的 GENERATE_ARTICLE 功能点一致：owner / operator）。按钮只是提示，权限以后端为准。 */
export function canCreateTasks(wsId: number): boolean {
  if (session.me?.is_owner) return true;
  const roles = workspaceById(wsId)?.roles ?? [];
  return roles.includes("owner") || roles.includes("operator");
}

/** 能否审核（后端 REVIEW_ARTICLE：owner / reviewer）：文章审核与复盘报告的「标记已审」。 */
export function canReview(wsId: number): boolean {
  if (session.me?.is_owner) return true;
  const roles = workspaceById(wsId)?.roles ?? [];
  return roles.includes("owner") || roles.includes("reviewer");
}

/** 能否改知识库与品牌口径（后端 EDIT_KNOWLEDGE：owner / operator）。审核员与客户只读。 */
export function canEditKnowledge(wsId: number): boolean {
  return canCreateTasks(wsId);
}
