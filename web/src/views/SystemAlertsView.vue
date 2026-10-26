<script setup lang="ts">
// H-10 告警规则：全局一条 + 按客户覆盖（客户级优先）；阈值按规则类型给出可填项与范围，写错的后端拒绝。
// 停用的规则不再推送（critical 级如余额耗尽除外）。下面是近期告警记录。
import { computed, reactive, ref } from "vue";
import { ApiError, api, unwrap, type Schemas } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";
import { LEVEL_COLOR, LEVEL_LABEL, dateTime } from "../lib/format";
import { session } from "../lib/session";

type Rule = Schemas["AlertRuleOut"];
type FieldSchema = { type?: string; anyOf?: { type: string }[]; minimum?: number; maximum?: number; exclusiveMinimum?: number; exclusiveMaximum?: number; default?: unknown; description?: string };

const s = useAsync(() => unwrap(api.GET("/api/system/alert-rules")));
const level = ref<"" | "low" | "medium" | "high" | "critical">("");
const days = ref(7);
const logs = useAsync(
  () => unwrap(api.GET("/api/system/alert-logs", { params: { query: { days: days.value, level: level.value || null } } })),
  [level, days],
);
const CHANNEL_LABEL: Record<string, string> = { wecom: "企业微信", feishu: "飞书", email: "邮件" };
const FIELD_LABEL: Record<string, string> = {
  runway_days: "余额可用天数低于", percents: "配额已用（%，逗号分隔）", window_days: "对比窗口（天）", min_samples: "每个窗口最少回答数",
  min_z: "显著性 |z| 至少", min_change_pp: "变化至少（百分点）", min_new: "最近一天新增负面回答 ≥", max_rate: "负面率超过（0–1）",
  rate: "失败率超过（0–1）", count: "超时任务数 ≥", percent: "磁盘已用（%）≥", days: "提前提醒（天，逗号分隔）",
};

const types = computed(() => Object.fromEntries((s.data.value?.types ?? []).map((t) => [t.rule_type, t])));
const grouped = computed(() => {
  const out: Record<string, Rule[]> = {};
  for (const r of s.data.value?.rules ?? []) (out[r.rule_type] ??= []).push(r);
  return out;
});
function describe(r: Rule): string {
  // 按阈值字段的定义顺序列出；没填的写默认值并注明，免得以为「没阈值」
  const parts = fieldsOf(r.rule_type).flatMap(([k, f]) => {
    const own = r.threshold[k];
    const v = own ?? f.default;
    if (v === undefined || v === null) return [];
    return [`${FIELD_LABEL[k] ?? k} ${Array.isArray(v) ? v.join("、") : v}${own === undefined ? "（默认）" : ""}`];
  });
  return parts.length ? parts.join("；") : "触发即告警";
}
function kind(f: FieldSchema): string {
  return f.type ?? f.anyOf?.find((x) => x.type !== "null")?.type ?? "number";
}

// 编辑（同一时间只编辑一条）
const editing = ref<number | "new" | null>(null);
const form = reactive({ rule_type: "", workspace_id: 0, values: {} as Record<string, string>, channels: [] as string[], recipients: "", silence_minutes: 60, is_active: true });
const error = ref("");
const busy = ref(false);

function fieldsOf(ruleType: string): [string, FieldSchema][] {
  return Object.entries((types.value[ruleType]?.fields ?? {}) as Record<string, FieldSchema>);
}
function startEdit(r: Rule) {
  editing.value = r.id;
  error.value = "";
  Object.assign(form, {
    rule_type: r.rule_type, workspace_id: r.workspace_id ?? 0, channels: [...r.channels], recipients: r.recipients.join("、"),
    silence_minutes: r.silence_minutes, is_active: r.is_active,
    values: Object.fromEntries(fieldsOf(r.rule_type).map(([k]) => {
      const v = r.threshold[k];
      return [k, v === undefined || v === null ? "" : Array.isArray(v) ? v.join(",") : String(v)];
    })),
  });
}
function startNew() {
  editing.value = "new";
  error.value = "";
  Object.assign(form, { rule_type: "mention_drop", workspace_id: 0, values: {}, channels: ["wecom"], recipients: "", silence_minutes: 1440, is_active: true });
}
function threshold(): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [k, f] of fieldsOf(form.rule_type)) {
    const raw = (form.values[k] ?? "").trim();
    if (!raw) continue;
    out[k] = kind(f) === "array" ? raw.split(/[,，、\s]+/).filter(Boolean).map(Number) : Number(raw);
  }
  return out;
}
async function save() {
  busy.value = true;
  error.value = "";
  const common = {
    threshold: threshold(), channels: form.channels, silence_minutes: form.silence_minutes, is_active: form.is_active,
    recipients: form.recipients.split(/[,，、\s]+/).filter(Boolean),
  };
  try {
    if (editing.value === "new") {
      if (!form.workspace_id) throw new ApiError(0, "validation", "选择要覆盖的客户（全局规则已存在，直接编辑）");
      await unwrap(api.POST("/api/system/alert-rules", { body: { ...common, rule_type: form.rule_type as Schemas["AlertRuleIn"]["rule_type"], workspace_id: form.workspace_id } }));
    } else if (editing.value !== null) {
      await unwrap(api.PATCH("/api/system/alert-rules/{rule_id}", { params: { path: { rule_id: editing.value } }, body: common }));
    }
    editing.value = null;
    await s.reload();
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "保存失败";
  } finally {
    busy.value = false;
  }
}
async function toggle(r: Rule) {
  try {
    await unwrap(api.PATCH("/api/system/alert-rules/{rule_id}", { params: { path: { rule_id: r.id } }, body: { is_active: !r.is_active } }));
    await s.reload();
  } catch (e) {
    alert(e instanceof ApiError ? e.message : "操作失败");
  }
}
// 推送渠道实测（M5）：按真实链路发一条测试消息；企业微信、飞书出错时 HTTP 也是 200，要看错误码
type ChannelResult = Schemas["ChannelResultOut"];
const testing = ref<string | null>(null);
const tested = reactive<Record<string, ChannelResult>>({});
async function sendTest(channel: "wecom" | "feishu" | "email" | null) {
  testing.value = channel ?? "all";
  try {
    Object.assign(tested, await unwrap(api.POST("/api/system/alert-rules/test", { body: { channel } })));
  } catch (e) {
    alert(e instanceof ApiError ? e.message : "发送失败");
  } finally {
    testing.value = null;
  }
}
function resultText(r: ChannelResult): string {
  if (r.ok) return "已送达";
  const code = r.errcode !== null && r.errcode !== undefined ? `错误码 ${r.errcode}` : r.status ? `HTTP ${r.status}` : "";
  return [code, r.errmsg, r.error].filter(Boolean).join("，") || "失败";
}
function pushDetail(result: Record<string, unknown> | null | undefined): string {
  return Object.entries(result ?? {})
    .map(([k, v]) => `${CHANNEL_LABEL[k] ?? k}：${typeof v === "object" && v ? resultText(v as ChannelResult) : ""}`)
    .join("；");
}

async function remove(r: Rule) {
  if (!confirm(`删除「${r.workspace_name}」的「${r.label}」覆盖？删除后这个客户沿用全局规则。`)) return;
  try {
    await unwrap(api.DELETE("/api/system/alert-rules/{rule_id}", { params: { path: { rule_id: r.id } } }));
    await s.reload();
  } catch (e) {
    alert(e instanceof ApiError ? e.message : "删除失败");
  }
}
</script>

<template>
  <div>
    <div class="page-head spread">
      <div>
        <h1>告警规则</h1>
        <p class="sub">客户级规则优先于全局规则；同一条告警在静默期内只推一次。提及率骤降按 7 日滚动 + 显著性判定，不按固定百分比。</p>
      </div>
      <button class="primary" @click="startNew">新增客户覆盖</button>
    </div>

    <AsyncState :s="s" :rows="6">
      <div v-if="s.data.value" class="card" style="margin-bottom: 12px">
        <div class="spread">
          <h2>推送渠道</h2>
          <button :disabled="testing !== null" @click="sendTest(null)">{{ testing === "all" ? "发送中…" : "给已配置的渠道各发一条" }}</button>
        </div>
        <p class="muted small">渠道在服务器 .env 里配置（不在这里填）。配好后逐个发测试消息，看到「已送达」才算通；规则里的渠道一个都没配置时，告警改推已配置的渠道，不会丢</p>
        <div class="channels">
          <div v-for="c in s.data.value.channels" :key="c" class="channel">
            <div class="row">
              <span class="dot" :style="{ background: s.data.value.configured[c] ? 'var(--good)' : 'var(--deemph)' }" />
              <strong>{{ CHANNEL_LABEL[c] ?? c }}</strong>
              <span class="muted small">{{ s.data.value.configured[c] ? "已配置" : "未配置" }}</span>
            </div>
            <div class="row">
              <button class="link" :disabled="testing !== null" @click="sendTest(c as 'wecom' | 'feishu' | 'email')">{{ testing === c ? "发送中…" : "发测试消息" }}</button>
              <span v-if="tested[c]" class="small" role="status"><span class="dot" :style="{ background: tested[c].ok ? 'var(--good)' : 'var(--critical)' }" /> {{ resultText(tested[c]) }}</span>
            </div>
          </div>
        </div>
      </div>
      <form v-if="editing !== null" class="card stack" style="margin-bottom: 12px" @submit.prevent="save">
        <h2>{{ editing === "new" ? "新增客户覆盖" : "编辑规则" }}</h2>
        <div v-if="editing === 'new'" class="form-grid">
          <label class="field">客户<select v-model.number="form.workspace_id" required><option :value="0" disabled>选择客户</option><option v-for="w in session.workspaces" :key="w.id" :value="w.id">{{ w.name }}</option></select></label>
          <label class="field">类型<select v-model="form.rule_type"><option v-for="t in s.data.value?.types" :key="t.rule_type" :value="t.rule_type">{{ t.label }}</option></select></label>
        </div>
        <div class="form-grid">
          <label v-for="[k, f] in fieldsOf(form.rule_type)" :key="k" class="field">
            {{ FIELD_LABEL[k] ?? k }}
            <input v-model="form.values[k]" :inputmode="kind(f) === 'array' ? 'text' : 'decimal'" :placeholder="f.default !== undefined && f.default !== null ? `默认 ${Array.isArray(f.default) ? f.default.join(',') : f.default}` : ''" />
          </label>
          <label class="field">静默期（分钟）<input v-model.number="form.silence_minutes" type="number" min="0" max="10080" /></label>
          <label class="field">接收人（逗号分隔；名字写进消息，邮箱另收邮件）<input v-model="form.recipients" /></label>
        </div>
        <p v-if="!fieldsOf(form.rule_type).length" class="muted small">这一类没有阈值：触发即告警。</p>
        <div class="row">
          <span class="muted small">渠道：</span>
          <label v-for="c in s.data.value?.channels" :key="c" class="row small"><input v-model="form.channels" type="checkbox" :value="c" />{{ CHANNEL_LABEL[c] ?? c }}</label>
          <label class="row small"><input v-model="form.is_active" type="checkbox" />启用</label>
        </div>
        <div class="row">
          <button class="primary" :disabled="busy">保存</button>
          <button type="button" @click="editing = null">取消</button>
          <span v-if="error" class="notice err small">{{ error }}</span>
        </div>
      </form>

      <div class="card table-wrap">
        <table class="data">
          <thead><tr><th>类型</th><th>范围</th><th>阈值</th><th>渠道</th><th class="r">静默期</th><th>状态</th><th /></tr></thead>
          <tbody>
            <template v-for="(rules, t) in grouped" :key="t">
              <tr v-for="r in rules" :key="r.id" :class="{ off: !r.is_active }">
                <td>{{ r.workspace_id === null ? r.label : "" }}</td>
                <td>{{ r.workspace_id === null ? "全局" : `↳ ${r.workspace_name}` }}</td>
                <td class="small">{{ describe(r) }}</td>
                <td class="small">{{ r.channels.map((c) => CHANNEL_LABEL[c] ?? c).join("、") }}</td>
                <td class="r small">{{ r.silence_minutes >= 60 ? `${r.silence_minutes / 60} 小时` : `${r.silence_minutes} 分钟` }}</td>
                <td><span class="tag"><span class="dot" :style="{ background: r.is_active ? 'var(--good)' : 'var(--muted)' }" />{{ r.is_active ? "启用中" : "已停用" }}</span></td>
                <td class="nowrap">
                  <button class="link" @click="startEdit(r)">编辑</button>
                  <button class="link" style="margin-left: 10px" @click="toggle(r)">{{ r.is_active ? "停用" : "启用" }}</button>
                  <button v-if="r.workspace_id !== null" class="link danger" style="margin-left: 10px" @click="remove(r)">删除</button>
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>
    </AsyncState>

    <div class="card" style="margin-top: 12px">
      <div class="spread">
        <h2>告警记录</h2>
        <div class="row">
          <select v-model="level" aria-label="级别"><option value="">全部级别</option><option v-for="(label, k) in LEVEL_LABEL" :key="k" :value="k">{{ label }}</option></select>
          <select v-model.number="days" aria-label="时间范围"><option :value="1">近 1 天</option><option :value="7">近 7 天</option><option :value="30">近 30 天</option></select>
        </div>
      </div>
      <AsyncState :s="logs" :rows="4" :empty="!logs.data.value?.length" empty-text="这段时间没有告警">
        <div class="table-wrap">
          <table class="data">
            <thead><tr><th>时间</th><th>级别</th><th>客户</th><th>内容</th><th>推送</th></tr></thead>
            <tbody>
              <tr v-for="a in logs.data.value" :key="a.id">
                <td class="small nowrap">{{ dateTime(a.triggered_at) }}</td>
                <td><span class="tag"><span class="dot" :style="{ background: LEVEL_COLOR[a.level] }" />{{ LEVEL_LABEL[a.level] ?? a.level }}</span></td>
                <td class="small">{{ a.workspace_name ?? "系统" }}</td>
                <td>{{ a.title }}<div v-if="a.message" class="muted small msg">{{ a.message }}</div></td>
                <td class="small nowrap" :title="pushDetail(a.channel_result)"><span class="dot" :style="{ background: a.notified ? 'var(--good)' : 'var(--critical)' }" /> {{ a.notified ? "已送达" : "未送达" }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </AsyncState>
    </div>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
.off td { color: var(--muted); }
.msg { white-space: pre-line; max-width: 520px; }
.channels { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 12px; margin-top: 8px; }
.channel { border: 1px solid var(--grid); border-radius: var(--radius); padding: 10px 12px; display: flex; flex-direction: column; gap: 6px; }
</style>
