"""按文件头判断图片类型（配图上传、交付品牌 logo 共用）。不信文件名与浏览器给的 Content-Type。

只认 jpg / png / webp：不收 SVG（可以带脚本），不收 GIF（用不上）。
"""

_MAGIC = {b"\xff\xd8\xff": ("jpg", "image/jpeg"), b"\x89PNG": ("png", "image/png")}


def sniff(data: bytes) -> tuple[str, str] | None:
    """返回 (扩展名, Content-Type)；不认识的返回 None。"""
    for magic, kind in _MAGIC.items():
        if data.startswith(magic):
            return kind
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None
