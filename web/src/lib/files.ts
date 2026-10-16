// 浏览器端的文件小工具：下载 Blob、Blob 转 data URL（CSP 只放行 data: 图片，不放行 blob:）、复制富文本。

export function downloadBlob(blob: Blob, filename: string): void {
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

export function blobToDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}

/** 复制：HTML 同时放富文本与纯文本两份，粘进公众号编辑器保留格式，粘进纯文本框也不乱。 */
export async function copyText(text: string, html?: string): Promise<void> {
  if (html && typeof ClipboardItem !== "undefined" && navigator.clipboard?.write) {
    await navigator.clipboard.write([new ClipboardItem({ "text/html": new Blob([html], { type: "text/html" }), "text/plain": new Blob([text], { type: "text/plain" }) })]);
    return;
  }
  await navigator.clipboard.writeText(text);
}
