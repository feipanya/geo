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
