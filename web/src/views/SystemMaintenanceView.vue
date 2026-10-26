<script setup lang="ts">
// 备份与分区（H-16 / H-17，仅 owner）：备份每天跑完自动写记录，失败会告警；恢复演练每月一次，在这里登记；
// 分区已建到哪个月、子分区有没有漏收 geo_app 的权限（漏了 = 直查子分区绕过 RLS）。
import { reactive, ref } from "vue";
import { ApiError, api, unwrap, type Schemas } from "../api/client";
import AsyncState from "../components/AsyncState.vue";
import { useAsync } from "../lib/async";
import { CHECK_COLOR, CHECK_LABEL, dateTime, fromBizInput, toBizInput } from "../lib/format";

const error = ref("");
const info = ref("");
const busy = ref(false);
async function act(fn: () => Promise<unknown>, done: string) {
  busy.value = true;
  error.value = "";
  info.value = "";
  try {
    await fn();
    info.value = done;
  } catch (e) {
    error.value = e instanceof ApiError ? e.message : "操作失败";
  } finally {
    busy.value = false;
  }
}
const size = (n: number | null | undefined) =>
  n == null ? "—" : n >= 1 << 30 ? `${(n / (1 << 30)).toFixed(1)} GB` : n >= 1 << 20 ? `${(n / (1 << 20)).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`;
const when = (iso: string | null | undefined) => (iso ? dateTime(iso).slice(0, -3) : "—");

// ---- 备份与恢复演练 ------------------------------------------------------------------------
const b = useAsync(() => unwrap(api.GET("/api/system/backups")));
const drill = reactive({ status: "succeeded" as "succeeded" | "failed", file_name: "", started_at: "", finished_at: toBizInput(new Date()), rows_checked: true, privileges_ok: true, note: "" });
const drillOpen = ref(false);
function saveDrill() {
  act(async () => {
    b.data.value = await unwrap(api.POST("/api/system/backups/drills", {
      body: {
        status: drill.status, file_name: drill.file_name.trim() || null, rows_checked: drill.rows_checked, privileges_ok: drill.privileges_ok,
        started_at: drill.started_at ? fromBizInput(drill.started_at) : null, finished_at: drill.finished_at ? fromBizInput(drill.finished_at) : null,
        note: drill.note.trim(),
      },
    }));
    drillOpen.value = false;
    drill.note = "";
  }, "已登记恢复演练");
}

// ---- 分区 -----------------------------------------------------------------------------------
const parts = useAsync(() => unwrap(api.GET("/api/system/partitions")));
const months = ref(3);
const expanded = ref<string | null>(null);
const total = (p: Schemas["PartitionParentOut"]) => p.partitions.reduce((s, x) => s + x.size_bytes, 0);
function createPartitions() {
  if (!confirm(`用迁移角色补建到本月之后第 ${months.value} 个月的分区？（幂等，已有的分区会再收回一次 geo_app 的权限）`)) return;
  act(async () => {
    parts.data.value = await unwrap(api.POST("/api/system/partitions/create", { body: { months: months.value } }));
  }, "已补建分区");
}
</script>

<template>
  <div>
    <div class="page-head"><h1>备份与分区</h1><p class="sub">备份每天 05:00 跑完自动写记录、失败会告警；恢复演练每月一次，做完在这里登记。分区每月 25 日自动建，这里看是否建到了、权限是否收干净</p></div>
    <p v-if="error" class="notice err" role="alert">{{ error }}</p>
    <p v-if="info" class="notice" role="status">{{ info }}</p>

    <AsyncState :s="b" :rows="3">
      <div v-if="b.data.value" class="grid grid-2">
        <div class="card table-wrap">
          <h2>数据库备份</h2>
          <p><span class="tag"><span class="dot" :style="{ background: CHECK_COLOR[b.data.value.backup_level] }" />{{ CHECK_LABEL[b.data.value.backup_level] }}</span> {{ b.data.value.backup_detail }}</p>
          <p class="muted small">没有记录或长时间没有成功：先手动备份一次（《运维手册》§5.1），再看计划任务与外部心跳</p>
          <table v-if="b.data.value.backups.length" class="data">
            <thead><tr><th>完成时间</th><th>结果</th><th>文件 / 出错的步骤</th><th class="r">大小</th></tr></thead>
            <tbody>
              <tr v-for="r in b.data.value.backups" :key="r.id">
                <td class="num small nowrap">{{ when(r.finished_at) }}</td>
                <td class="nowrap"><span class="dot" :style="{ background: r.status === 'succeeded' ? 'var(--good)' : 'var(--critical)' }" /> {{ r.status === "succeeded" ? "成功" : "失败" }}</td>
                <td class="small">{{ r.status === "succeeded" ? r.file_name ?? "—" : (r.detail as { failed_step?: string } | null)?.failed_step ?? "—" }}</td>
                <td class="r num small">{{ size(r.size_bytes) }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <div class="card table-wrap">
          <div class="spread">
            <h2>恢复演练</h2>
            <button class="primary" @click="drillOpen = !drillOpen">{{ drillOpen ? "收起" : "登记一次演练" }}</button>
          </div>
          <p><span class="tag"><span class="dot" :style="{ background: CHECK_COLOR[b.data.value.drill_level] }" />{{ CHECK_LABEL[b.data.value.drill_level] }}</span> {{ b.data.value.drill_detail }}</p>
          <form v-if="drillOpen" class="stack drill" @submit.prevent="saveDrill">
            <div class="form-grid">
              <label class="field">结果<select v-model="drill.status"><option value="succeeded">成功</option><option value="failed">失败</option></select></label>
              <label class="field">用的哪份备份<input v-model="drill.file_name" maxlength="200" placeholder="geo_2026-10-01.dump.age" /></label>
              <label class="field">开始（北京时间）<input v-model="drill.started_at" type="datetime-local" /></label>
              <label class="field">结束（北京时间）<input v-model="drill.finished_at" type="datetime-local" /></label>
            </div>
            <label class="small"><input v-model="drill.rows_checked" type="checkbox" /> 关键表行数核对过</label>
            <label class="small"><input v-model="drill.privileges_ok" type="checkbox" /> 权限自检（check_privileges.sql）通过</label>
            <label class="field">过程与问题 *<textarea v-model="drill.note" maxlength="1000" rows="3" placeholder="恢复到临时库；私钥解密正常；raw_answer 行数与线上一致" /></label>
            <div><button class="primary" :disabled="busy || !drill.note.trim()">登记</button></div>
          </form>
          <table v-if="b.data.value.drills.length" class="data">
            <thead><tr><th>完成时间</th><th>结果</th><th>备份文件</th><th>核对</th><th>登记人</th></tr></thead>
            <tbody>
              <tr v-for="r in b.data.value.drills" :key="r.id" :title="r.note ?? ''">
                <td class="num small nowrap">{{ when(r.finished_at) }}</td>
                <td class="nowrap"><span class="dot" :style="{ background: r.status === 'succeeded' ? 'var(--good)' : 'var(--critical)' }" /> {{ r.status === "succeeded" ? "成功" : "失败" }}</td>
                <td class="small">{{ r.file_name ?? "—" }}</td>
                <td class="small nowrap">
                  {{ (r.detail as { rows_checked?: boolean } | null)?.rows_checked ? "行数 ✓" : "行数 —" }} · {{ (r.detail as { privileges_ok?: boolean } | null)?.privileges_ok ? "权限 ✓" : "权限 —" }}
                  <template v-if="(r.detail as { minutes?: number } | null)?.minutes != null"> · {{ (r.detail as { minutes: number }).minutes }} 分钟</template>
                </td>
                <td class="small">{{ r.created_by ?? "—" }}</td>
              </tr>
            </tbody>
          </table>
          <p v-else class="muted small">还没有登记过演练。没演练过的备份等于没有备份：私钥丢了、加密配错了，只有真恢复一次才知道</p>
        </div>
      </div>
    </AsyncState>

    <div class="card table-wrap" style="margin-top: 12px">
      <div class="spread">
        <h2>分区</h2>
        <div class="row">
          <select v-model.number="months" aria-label="建到第几个月"><option :value="3">建到 3 个月后</option><option :value="6">建到 6 个月后</option><option :value="12">建到 12 个月后</option></select>
          <button :disabled="busy" @click="createPartitions">补建未来分区</button>
        </div>
      </div>
      <p class="muted small">只用 create_monthly_partitions() 建分区（会收回子分区上 geo_app 的权限）；12 个月以前的分区由每月的 archive-partitions 按客户导出到对象存储并校验，标「已归档」的再按《运维手册》§5.3 手工删除</p>
      <AsyncState :s="parts" :rows="4">
        <table class="data">
          <thead><tr><th>父表</th><th>状态</th><th>已建到</th><th class="r">子分区</th><th class="r">合计大小</th><th /></tr></thead>
          <tbody>
            <template v-for="p in parts.data.value ?? []" :key="p.table">
              <tr>
                <td class="nowrap"><code>{{ p.table }}</code></td>
                <td class="small"><span class="dot" :style="{ background: CHECK_COLOR[p.level] }" /> {{ CHECK_LABEL[p.level] }} · {{ p.detail }}</td>
                <td class="num nowrap">{{ p.latest ? p.latest.slice(0, 7) : "—" }}</td>
                <td class="r num">{{ p.partitions.length }}</td>
                <td class="r num small">{{ size(total(p)) }}</td>
                <td class="r"><button class="link" @click="expanded = expanded === p.table ? null : p.table">{{ expanded === p.table ? "收起" : "明细" }}</button></td>
              </tr>
              <tr v-if="expanded === p.table" class="sub-row">
                <td colspan="6">
                  <table class="data inner">
                    <thead><tr><th>子分区</th><th class="r">行数（估计）</th><th class="r">大小</th><th>geo_app 权限</th><th>归档</th></tr></thead>
                    <tbody>
                      <tr v-for="x in p.partitions" :key="x.name">
                        <td><code>{{ x.name }}</code></td><td class="r num">{{ x.rows.toLocaleString() }}</td><td class="r num small">{{ size(x.size_bytes) }}</td>
                        <td class="small"><span v-if="x.leaked"><span class="dot" style="background: var(--critical)" /> 有权限（应收回）</span><span v-else class="muted">无（正确）</span></td>
                        <td class="small"><span v-if="x.archived_rows !== null" class="tag">已归档 {{ x.archived_rows.toLocaleString() }} 行</span><span v-else class="muted">—</span></td>
                      </tr>
                    </tbody>
                  </table>
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </AsyncState>
    </div>
  </div>
</template>

<style scoped>
.small { font-size: 12px; }
.nowrap { white-space: nowrap; }
.drill { margin: 8px 0 12px; padding: 12px; background: var(--surface-2); border-radius: 6px; }
.sub-row > td { background: var(--surface-2); }
.inner { margin: 4px 0; }
code { font-size: 12px; }
</style>
