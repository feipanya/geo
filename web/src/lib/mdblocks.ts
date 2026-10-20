// 报告正文的 Markdown：只认安全的子集——二 / 三级标题、段落、列表、**加粗**。
// 不渲染 HTML（模板里一律文本插值，不用 v-html），正文里的尖括号原样显示。与 PPTX 生成的解析规则一致。

export interface Span {
  text: string;
  bold: boolean;
}

export type Block =
  | { kind: "h2" | "h3" | "p"; spans: Span[] }
  | { kind: "ul" | "ol"; items: Span[][] };

export interface Section {
  heading: string | null;
  blocks: Block[];
}

const LIST = /^\s*(?:([-*+])|(\d+)[.、)）])\s+/;

export function spans(text: string): Span[] {
  return text
    .split(/\*\*(.+?)\*\*/)
    .map((part, i) => ({ text: part, bold: i % 2 === 1 }))
    .filter((s) => s.text);
}

export function blocks(md: string): Block[] {
  const out: Block[] = [];
  for (const raw of md.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line) continue;
    const heading = /^(#{1,6})\s+(.*)$/.exec(line);
    if (heading) {
      out.push({ kind: heading[1].length <= 2 ? "h2" : "h3", spans: spans(heading[2]) });
      continue;
    }
    const item = LIST.exec(line);
    if (item) {
      const kind = item[1] ? "ul" : "ol";
      const last = out[out.length - 1];
      const text = spans(line.slice(item[0].length));
      if (last && last.kind === kind) last.items.push(text);
      else out.push({ kind, items: [text] });
      continue;
    }
    out.push({ kind: "p", spans: spans(line) });
  }
  return out;
}

/** 按二级标题分节；第一个二级标题之前的内容归到 heading = null 的一节 */
export function sections(md: string): Section[] {
  const out: Section[] = [];
  for (const b of blocks(md)) {
    if (b.kind === "h2") out.push({ heading: b.spans.map((s) => s.text).join(""), blocks: [] });
    else {
      if (!out.length) out.push({ heading: null, blocks: [] });
      out[out.length - 1].blocks.push(b);
    }
  }
  return out;
}
