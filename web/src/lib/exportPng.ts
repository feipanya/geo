// D-11 图表导出 PNG（客户报告要用）。不引入依赖：克隆卡片、把计算后的样式逐个内联（CSS 变量随之解析成
// 当前主题的实际颜色），放进 SVG foreignObject，按 2 倍分辨率画到 canvas 上，再加一行说明（品牌 · 页面 · 时间）。
// 标了 data-export-ignore 的元素（导出按钮本身、输入框之类）不进图片。

const SKIP = new Set(["transition", "animation", "cursor", "caret-color", "will-change", "pointer-events"]);

function inline(src: Element, dst: Element): void {
  const cs = getComputedStyle(src);
  const style: string[] = [];
  for (let i = 0; i < cs.length; i++) {
    const prop = cs[i];
    if (SKIP.has(prop) || prop.startsWith("transition") || prop.startsWith("animation")) continue;
    style.push(`${prop}:${cs.getPropertyValue(prop)}`);
  }
  if (cs.position === "sticky" || cs.position === "fixed") style.push("position:static");
  dst.setAttribute("style", style.join(";"));
  const kids = Array.from(src.children);
  const copies = Array.from(dst.children);
  kids.forEach((child, i) => {
    const copy = copies[i];
    if (!copy) return;
    if (child.hasAttribute("data-export-ignore")) copy.remove();
    else inline(child, copy);
  });
}

function download(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.style.display = "none";
  document.body.appendChild(a);
  a.click();
  setTimeout(() => {
    a.remove(); // 立刻移除会让部分浏览器丢掉 download 文件名
    URL.revokeObjectURL(url);
  }, 1000);
}

export async function exportPng(el: HTMLElement, filename: string, caption: string): Promise<void> {
  const rect = el.getBoundingClientRect();
  const width = Math.ceil(rect.width);
  const clone = el.cloneNode(true) as HTMLElement;
  inline(el, clone);
  clone.style.margin = "0";
  const bg = getComputedStyle(el).backgroundColor;
  const note = document.createElement("div");
  note.textContent = caption;
  const ink = getComputedStyle(document.documentElement).getPropertyValue("--muted").trim() || "#898781";
  note.setAttribute("style", `font:12px ${getComputedStyle(el).fontFamily};color:${ink};padding:6px 16px 10px;background:${bg}`);
  const wrap = document.createElement("div");
  wrap.setAttribute("xmlns", "http://www.w3.org/1999/xhtml");
  wrap.setAttribute("style", `width:${width}px;background:${bg};`);
  wrap.append(clone, note);
  const height = Math.ceil(rect.height) + 30;
  const xhtml = new XMLSerializer().serializeToString(wrap);
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}"><foreignObject x="0" y="0" width="100%" height="100%">${xhtml}</foreignObject></svg>`;
  const img = new Image();
  img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg);
  await img.decode();
  const scale = 2;
  const canvas = document.createElement("canvas");
  canvas.width = width * scale;
  canvas.height = height * scale;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("浏览器不支持画布导出");
  ctx.scale(scale, scale);
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, width, height);
  ctx.drawImage(img, 0, 0);
  const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/png"));
  if (!blob) throw new Error("导出失败");
  download(blob, filename);
}
