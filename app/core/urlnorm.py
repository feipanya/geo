"""URL 规范化（B-18）。信源与自有文章按 url_normalized 比对，规范化不一致 = 四象限诊断全错。

规则：统一 https、主机名小写并去掉 www. 与默认端口、去掉锚点与末尾斜杠、
去掉跟踪参数、剩余参数排序；个别平台只保留能唯一定位内容的参数（如公众号文章）。
短链展开要发网络请求，由调用方传入 resolver（带缓存与超时），本模块保持纯函数。
"""

from collections.abc import Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TRACKING_PARAMS = frozenset({
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "utm_id",
    "spm", "spm_id_from", "from_spmid", "vd_source", "share_source", "share_medium", "share_plat",
    "share_session_id", "share_tag", "share_from", "share_times", "unique_k", "wfr", "for",
    "isappinstalled", "scene", "clicktime", "enterid", "sharer_shareid", "sharer_sharetime",
    "chksm", "xsec_token", "xsec_source", "fbclid", "gclid", "msclkid", "_hsenc", "_hsmi",
})  # fmt: skip

# 只保留这些参数的站点（其余参数都是分享 / 来源痕迹）
KEEP_ONLY = {
    "mp.weixin.qq.com": frozenset({"__biz", "mid", "idx", "sn"}),
    "baijiahao.baidu.com": frozenset({"id"}),
}

SHORT_LINK_HOSTS = frozenset({"t.cn", "dwz.cn", "url.cn", "b23.tv", "v.douyin.com", "xhslink.com", "s.weibo.com"})


def host_of(url: str) -> str:
    """去掉 www. 与端口后的小写主机名，用作 answer_reference.domain。"""
    host = (urlsplit(url.strip()).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def normalize_url(url: str, resolver: Callable[[str], str | None] | None = None) -> str:
    raw = url.strip()
    if "://" not in raw:
        raw = "https://" + raw
    if resolver and host_of(raw) in SHORT_LINK_HOSTS:
        raw = resolver(raw) or raw

    parts = urlsplit(raw)
    host = host_of(raw)
    port = parts.port
    netloc = host if port in (None, 80, 443) else f"{host}:{port}"

    keep_only = KEEP_ONLY.get(host)
    params = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if (k in keep_only if keep_only is not None else k.lower() not in TRACKING_PARAMS)
    ]
    path = parts.path.rstrip("/") or ""
    return urlunsplit(("https", netloc, path, urlencode(sorted(params)), ""))
