// 数字与日期的展示。比率一律带分子分母（《技术方案》§9.3：所有比率旁显示样本量 n）。

export function pct(value: number | null | undefined, digits = 1): string {
  return value === null || value === undefined ? "—" : `${(value * 100).toFixed(digits)}%`;
}

export function frac(x: number, n: number): string {
  return `${x}/${n}`;
}

export function pp(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  const sign = value > 0 ? "+" : value < 0 ? "−" : "±";
  return `${sign}${Math.abs(value).toFixed(1)} 个百分点`;
}

export function rank(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : value.toFixed(1);
}

export function money(value: string | null | undefined): string {
  if (value === null || value === undefined) return "—";
  const n = Number(value);
  return Number.isFinite(n) ? `¥${n.toLocaleString("zh-CN", { maximumFractionDigits: 2 })}` : value;
}

export function compact(n: number): string {
  if (n >= 10000) return `${(n / 10000).toFixed(n >= 100000 ? 0 : 1)}万`;
  return n.toLocaleString("zh-CN");
}

export function shortDate(iso: string): string {
  const [, m, d] = iso.split("-");
  return `${Number(m)}/${Number(d)}`;
}

export function dateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString("zh-CN", { hour12: false, timeZone: "Asia/Shanghai" });
}

// 业务时间一律按北京时间（与后端 BIZ_TZ 一致）：浏览器不在国内时，datetime-local 也按北京时间理解
const BIZ_TZ = "Asia/Shanghai";
const isoParts = (d: Date) => d.toLocaleString("sv-SE", { timeZone: BIZ_TZ, hour12: false }); // "YYYY-MM-DD HH:mm:ss"

/** 北京时间的业务日 "YYYY-MM-DD"。 */
export function bizDay(iso: string | Date): string {
  return isoParts(new Date(iso)).slice(0, 10);
}

/** 北京时间 "HH:mm"。 */
export function bizTime(iso: string | Date): string {
  return isoParts(new Date(iso)).slice(11, 16);
}

/** 时间点 → datetime-local 输入框的值（北京时间）。 */
export function toBizInput(iso: string | Date): string {
  return isoParts(new Date(iso)).slice(0, 16).replace(" ", "T");
}

/** datetime-local 输入框的值（北京时间）→ 带时区的 ISO，交给后端。 */
export function fromBizInput(value: string): string {
  return `${value.length === 16 ? value + ":00" : value}+08:00`;
}

export const TIER_LABEL: Record<string, string> = {
  core: "核心层",
  important: "重要层",
  longtail: "长尾层",
  control: "对照组",
};

export const SENTIMENT_LABEL: Record<string, string> = { positive: "正面", neutral: "中性", negative: "负面" };

export const QUADRANT_LABEL: Record<string, string> = {
  ideal: "理想态",
  cited_no_brand: "被采信但品牌隐形",
  found_not_cited: "搜到没被引用",
  not_found: "没被搜到",
};

export const OWNER_LABEL: Record<string, string> = { own: "我的内容", competitor: "竞品内容", third: "第三方" };

export const REASON_LABEL: Record<string, string> = {
  significant: "显著变化",
  within_noise: "波动范围内",
  insufficient_samples: "样本不足",
  no_data: "无对比数据",
};

// 状态色一律配图标点 + 文字，颜色从不单独传达信息
export const LEVEL_LABEL: Record<string, string> = { critical: "严重", high: "高", medium: "中", low: "低" };
export const LEVEL_COLOR: Record<string, string> = {
  critical: "var(--critical)",
  high: "var(--serious)",
  medium: "var(--warning)",
  low: "var(--muted)",
};
export const CHECK_LABEL: Record<string, string> = { ok: "正常", warn: "注意", error: "异常" };
export const CHECK_COLOR: Record<string, string> = { ok: "var(--good)", warn: "var(--warning)", error: "var(--critical)" };
export const TASK_STATUS_LABEL: Record<string, string> = {
  pending: "待提交",
  submitting: "提交中",
  submitted: "已提交",
  processing: "处理中",
  completed: "已完成",
  partial_completed: "部分失败",
  failed: "失败",
  timeout: "超时",
  dead: "已放弃",
};
export const TASK_STATUS_COLOR: Record<string, string> = {
  completed: "var(--good)",
  partial_completed: "var(--warning)",
  failed: "var(--critical)",
  dead: "var(--critical)",
  timeout: "var(--serious)",
};
