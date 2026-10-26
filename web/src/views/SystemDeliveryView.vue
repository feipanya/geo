<script setup lang="ts">
// 交付与白标（G-07，仅 owner）：客户视图的页头、浏览器标题、图表导出的页脚用「交付品牌」。
// 全局设一个（你的公司名与 logo），个别客户可以单独换；都没设置时客户看到中性的名称，不出现任何系统名
import { reactive, ref, watch } from "vue";
import { ApiError, api, unwrap, type Schemas } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";
import { blobToDataUrl } from "../lib/files";

type Page = Schemas["DeliveryPageOut"];
const s = useAsync(() => unwrap(api.GET("/api/system/delivery")));
const error = ref("");
const info = ref("");
const busy = ref(false);
const brandName = ref<string | null>(null); // null = 还没动过输入框，显示服务器上的值
const names = reactive<Record<number, string>>({});
// logo 预览带登录态取字节（不给存储地址）。键：0 = 全局，其余为客户 id
const logos = reactive<Record<number, string>>({});
async function loadLogo(wsId: number | null) {
  try {
    const blob = await unwrap(api.GET("/api/system/delivery/logo", { params: { query: { ws_id: wsId } }, parseAs: "blob" }));
    logos[wsId ?? 0] = await blobToDataUrl(blob as unknown as Blob);
  } catch {
    delete logos[wsId ?? 0];
  }
}
watch(() => s.data.value, (page) => {
  if (!page) return;
  for (const k of Object.keys(logos)) delete logos[Number(k)];
  if (page.brand.has_logo) void loadLogo(null);
  for (const o of page.overrides) if (o.has_logo) void loadLogo(o.workspace_id);
});

async function act(fn: () => Promise<Page>, done: string) {
  busy.value = true;
  error.value = "";
  info.value = "";
  try {
    s.data.value = await fn();
    info.value = done;
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "保存失败";
  } finally {
    busy.value = false;
  }
}
function picked(ev: Event): File | null {
  const input = ev.target as HTMLInputElement;
  const file = input.files?.[0] ?? null;
  input.value = "";
  return file;
}
// 上传走 multipart：openapi-fetch 默认把 body 序列化成 JSON，FormData 要经 bodySerializer 原样交出去
function form(file: File): FormData {
  const fd = new FormData();
  fd.append("file", file);
  return fd;
}

function saveBrand() {
  act(() => unwrap(api.PUT("/api/system/delivery-brand", { body: { name: (brandName.value ?? s.data.value?.brand.name ?? "").trim() } })), "已保存交付品牌名称");
}
function uploadBrandLogo(ev: Event) {
  const file = picked(ev);
  if (file) act(() => unwrap(api.POST("/api/system/delivery-brand/logo", { body: { file: "" }, bodySerializer: () => form(file) })), "已更换 logo");
}
function removeBrandLogo() {
  act(() => unwrap(api.DELETE("/api/system/delivery-brand/logo")), "已去掉 logo");
}
function saveName(o: Schemas["DeliveryOverrideOut"]) {
  const value = (names[o.workspace_id] ?? o.display_name ?? "").trim();
  act(() => unwrap(api.PUT("/api/system/workspaces/{ws_id}/delivery", { params: { path: { ws_id: o.workspace_id } }, body: { display_name: value || null } })), value ? `「${o.workspace_name}」改用「${value}」` : `「${o.workspace_name}」沿用全局名称`);
}
function uploadLogo(o: Schemas["DeliveryOverrideOut"], ev: Event) {
  const file = picked(ev);
  if (file) act(() => unwrap(api.POST("/api/system/workspaces/{ws_id}/delivery/logo", { params: { path: { ws_id: o.workspace_id } }, body: { file: "" }, bodySerializer: () => form(file) })), `已更换「${o.workspace_name}」的 logo`);
}
function removeLogo(o: Schemas["DeliveryOverrideOut"]) {
  act(() => unwrap(api.DELETE("/api/system/workspaces/{ws_id}/delivery/logo", { params: { path: { ws_id: o.workspace_id } } })), `「${o.workspace_name}」沿用全局 logo`);
}

// 报告周期与客户推送渠道（G-06）：地址与密钥加密存、不回显——输入框留空 = 不改，勾「清除」= 删掉
type Override = Schemas["DeliveryOverrideOut"];
const CYCLE: Record<string, string> = { off: "不自动起草", weekly: "每周起草", monthly: "每月起草" };
const editing = ref<number | null>(null);
const push = reactive({ report_cycle: "off" as "off" | "weekly" | "monthly", wecom: "", feishu: "", feishu_secret: "", emails: "",
  clearWecom: false, clearFeishu: false, clearSecret: false });
const tested = ref<Record<string, Schemas["PushChannelResultOut"]> | null>(null);
function channels(o: Override): string {
  const parts = [o.wecom && "企业微信", o.feishu && (o.feishu_signed ? "飞书（签名）" : "飞书"), o.push_emails.length && `${o.push_emails.length} 个邮箱`].filter(Boolean);
  return parts.length ? parts.join(" · ") : "未配置推送";
}
function fill(o: Override) {
  Object.assign(push, { report_cycle: o.report_cycle, wecom: "", feishu: "", feishu_secret: "", emails: o.push_emails.join("\n"),
    clearWecom: false, clearFeishu: false, clearSecret: false });
}
function openPush(o: Override) {
  editing.value = editing.value === o.workspace_id ? null : o.workspace_id;
  fill(o);
  tested.value = null;
}
const secretField = (value: string, clear: boolean) => (clear ? "" : value.trim() || null);
function savePush(o: Override) {
  const body = {
    report_cycle: push.report_cycle, push_emails: push.emails.split(/[\s,，;；]+/).map((x) => x.trim()).filter(Boolean),
    wecom_webhook: secretField(push.wecom, push.clearWecom), feishu_webhook: secretField(push.feishu, push.clearFeishu),
    feishu_secret: secretField(push.feishu_secret, push.clearSecret),
  };
  act(() => unwrap(api.PUT("/api/system/workspaces/{ws_id}/delivery/push", { params: { path: { ws_id: o.workspace_id } }, body })), `已保存「${o.workspace_name}」的报告周期与推送渠道`)
    .then(() => {
      const fresh = s.data.value?.overrides.find((x) => x.workspace_id === o.workspace_id);
      if (!error.value && fresh) fill(fresh); // 输入框清空：已保存的地址不回显
    });
}
async function testPush(o: Override) {
  if (!confirm(`会往「${o.workspace_name}」已配置的群和邮箱各发一条测试消息（客户能看到）。继续？`)) return;
  busy.value = true;
  error.value = "";
  try {
    tested.value = await unwrap(api.POST("/api/system/workspaces/{ws_id}/delivery/push-test", { params: { path: { ws_id: o.workspace_id } } }));
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "发送失败";
  } finally {
    busy.value = false;
  }
}
const CHANNEL: Record<string, string> = { wecom: "企业微信", feishu: "飞书", email: "邮件", none: "推送" };
</script>

<template>
  <div>
    <div class="page-head"><h1>交付与白标</h1><p class="sub">客户视图的页头、浏览器标题、导出图片的页脚都用交付品牌。logo 支持 jpg / png / webp，不超过 1 MB</p></div>
    <p v-if="error" class="notice err" role="alert">{{ error }}</p>
    <p v-if="info" class="notice" role="status">{{ info }}</p>
    <AsyncState :s="s" :rows="4">
      <template v-if="s.data.value">
        <div class="card stack">
          <h2>全局交付品牌</h2>
          <div class="brand-row">
            <div class="preview">
              <img v-if="logos[0]" :src="logos[0]" alt="当前 logo" />
              <span v-else class="muted small">没有 logo</span>
            </div>
            <form class="row grow" @submit.prevent="saveBrand">
              <input :value="brandName ?? s.data.value.brand.name ?? ''" maxlength="40" :placeholder="`不填则显示「${s.data.value.neutral_name}」`" aria-label="交付品牌名称" @input="brandName = ($event.target as HTMLInputElement).value" />
              <button class="primary" :disabled="busy">保存名称</button>
            </form>
          </div>
          <div class="row">
            <label class="upload"><input type="file" accept="image/png,image/jpeg,image/webp" :disabled="busy" @change="uploadBrandLogo" />上传 logo</label>
            <button v-if="s.data.value.brand.has_logo" class="link danger" :disabled="busy" @click="removeBrandLogo">去掉 logo</button>
          </div>
        </div>

        <div class="card table-wrap" style="margin-top: 12px">
          <h2>按客户覆盖</h2>
          <p class="muted small">留空表示沿用全局。适合客户要求在报告和视图里用他们自己的 logo 的情况。报告周期只决定自动起草（审阅、发布仍由人来）；发布后推送到客户配置的群和邮箱</p>
          <table class="data">
            <thead><tr><th>客户</th><th>显示名称</th><th>logo</th><th>报告与推送</th></tr></thead>
            <tbody>
              <template v-for="o in s.data.value.overrides" :key="o.workspace_id">
              <tr>
                <td class="nowrap">{{ o.workspace_name }}</td>
                <td>
                  <form class="row" @submit.prevent="saveName(o)">
                    <input :value="names[o.workspace_id] ?? o.display_name ?? ''" maxlength="40" :placeholder="s.data.value.brand.name || s.data.value.neutral_name" :aria-label="`${o.workspace_name} 的显示名称`" @input="names[o.workspace_id] = ($event.target as HTMLInputElement).value" />
                    <button :disabled="busy">保存</button>
                  </form>
                </td>
                <td>
                  <div class="row">
                    <img v-if="logos[o.workspace_id]" :src="logos[o.workspace_id]" alt="" class="thumb" />
                    <span v-if="!o.has_logo" class="muted small">沿用全局</span>
                    <label class="upload small"><input type="file" accept="image/png,image/jpeg,image/webp" :disabled="busy" @change="uploadLogo(o, $event)" />上传</label>
                    <button v-if="o.has_logo" class="link danger small" :disabled="busy" @click="removeLogo(o)">去掉</button>
                  </div>
                </td>
                <td>
                  <div class="small">{{ CYCLE[o.report_cycle] }}</div>
                  <div class="muted small">{{ channels(o) }}</div>
                  <button class="link small" :aria-expanded="editing === o.workspace_id" @click="openPush(o)">{{ editing === o.workspace_id ? "收起" : "设置" }}</button>
                </td>
              </tr>
              <tr v-if="editing === o.workspace_id" class="push-row">
                <td colspan="4">
                  <form class="push-form" @submit.prevent="savePush(o)">
                    <label class="field">报告周期
                      <select v-model="push.report_cycle"><option value="off">不自动起草</option><option value="weekly">每周（周一起草上周）</option><option value="monthly">每月（1 日起草上月）</option></select>
                    </label>
                    <label class="field">企业微信群机器人地址
                      <input v-model="push.wecom" type="url" autocomplete="off" :disabled="push.clearWecom" :placeholder="o.wecom ? '已配置；留空不改' : 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=…'" />
                      <span v-if="o.wecom" class="check"><input v-model="push.clearWecom" type="checkbox" />清除</span>
                    </label>
                    <label class="field">飞书群机器人地址
                      <input v-model="push.feishu" type="url" autocomplete="off" :disabled="push.clearFeishu" :placeholder="o.feishu ? '已配置；留空不改' : 'https://open.feishu.cn/open-apis/bot/v2/hook/…'" />
                      <span v-if="o.feishu" class="check"><input v-model="push.clearFeishu" type="checkbox" />清除</span>
                    </label>
                    <label class="field">飞书签名密钥（机器人开了签名校验时填）
                      <input v-model="push.feishu_secret" type="password" autocomplete="new-password" :disabled="push.clearSecret" :placeholder="o.feishu_signed ? '已配置；留空不改' : '可不填'" />
                      <span v-if="o.feishu_signed" class="check"><input v-model="push.clearSecret" type="checkbox" />清除</span>
                    </label>
                    <label class="field wide">收件邮箱（每行一个，最多 10 个）<textarea v-model="push.emails" rows="2" /></label>
                    <div class="row wide">
                      <button class="primary" :disabled="busy">保存</button>
                      <button type="button" :disabled="busy || (!o.wecom && !o.feishu && !o.push_emails.length)" @click="testPush(o)">发测试消息</button>
                      <span class="muted small">只推标题、本期结论与客户视图的登录链接；不带附件，不发免登录链接</span>
                    </div>
                    <ul v-if="tested" class="results wide">
                      <li v-for="(r, k) in tested" :key="k">
                        <b>{{ CHANNEL[k] ?? k }}</b>：{{ r.ok ? "成功" : "失败" }}<span v-if="r.errcode !== null && r.errcode !== undefined && !r.ok" class="muted">（错误码 {{ r.errcode }}<template v-if="r.errmsg">：{{ r.errmsg }}</template>）</span><span v-if="r.error" class="muted">（{{ r.error }}）</span>
                      </li>
                    </ul>
                  </form>
                </td>
              </tr>
              </template>
            </tbody>
          </table>
        </div>
      </template>
    </AsyncState>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
.brand-row { display: flex; gap: 16px; align-items: center; flex-wrap: wrap; }
.preview { width: 160px; height: 56px; border: 1px dashed var(--axis); border-radius: var(--radius); display: grid; place-items: center; background: var(--surface-2); }
.preview img { max-width: 150px; max-height: 48px; object-fit: contain; }
.grow { flex: 1; min-width: 220px; }
.grow input { flex: 1; min-width: 0; }
.thumb { height: 24px; max-width: 80px; object-fit: contain; }
/* 文件框藏在按钮文字后面：absolute 要有定位的祖先，否则参照整页，不受表格横向滚动容器的裁剪，手机上把页面撑宽 */
.upload { cursor: pointer; color: var(--accent); position: relative; overflow: hidden; }
.upload input { position: absolute; inset: 0; width: 100%; height: 100%; opacity: 0; cursor: pointer; }
td form input { width: 100%; min-width: 120px; }
.push-row td { background: var(--surface-2); }
.push-form { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 12px; }
.push-form .wide { grid-column: 1 / -1; }
.push-form textarea { min-height: 56px; }
.check { display: inline-flex; align-items: center; gap: 4px; font-size: 12px; }
.check input { width: auto; min-width: 0; }
.results { margin: 0; padding-left: 18px; font-size: 13px; }
</style>
