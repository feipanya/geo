"""抓取用户提交的网址（知识库「链接」来源，F-01），防 SSRF。

链接是运营人员填的，服务器却在内网旁边：不加限制就能让服务器去读 127.0.0.1 上的数据库、Redis，
或云厂商的元数据地址（169.254.169.254）。规则：
- 只允许 http / https、默认端口，网址里不能带账号密码
- 域名解析出的每个地址都必须是公网地址；随后**直接连这个已校验的 IP**（Host 头与 TLS 证书校验仍用原域名），
  防止「校验时解析到公网、连接时又解析到内网」的 DNS 重绑定
- 不自动跟随跳转：每一跳都重新走上面的校验，最多 3 跳
- 只收网页与纯文本，正文最多 2 MB，超时 10 秒

信源短链展开（B-18，M6）走同一套校验：resolve_redirects 只跟跳转、不读正文。
"""

import ipaddress
import re
import socket
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

MAX_BYTES = 2 * 1024 * 1024
TIMEOUT = 10.0
MAX_REDIRECTS = 3
SHORT_LINK_TIMEOUT = 3.0
SHORT_LINK_HOPS = 5
TEXT_TYPES = ("text/html", "application/xhtml+xml", "text/plain")
USER_AGENT = "Mozilla/5.0 (compatible; GEO-KB/1.0)"
_META_CHARSET = re.compile(rb"""<meta[^>]+charset=["']?([\w-]+)""", re.I)

Resolver = Callable[[str, int], list[str]]


class FetchError(ValueError):
    """给用户看的原因。"""


@dataclass(frozen=True)
class Fetched:
    url: str  # 跳转后的最终地址
    content_type: str
    text: str


def _system_resolver(host: str, port: int) -> list[str]:
    try:
        return sorted({info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)})
    except socket.gaierror as exc:
        raise FetchError(f"域名 {host} 解析失败") from exc


def check_public(ip: str) -> None:
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    if not addr.is_global or addr.is_multicast:
        raise FetchError("不允许访问内网或保留地址")


def _target(url: str, resolver: Resolver) -> tuple[str, str, str]:
    """校验网址，返回 (连接用的网址, Host 头, 原域名)。"""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise FetchError("只支持 http / https 网址")
    if parts.username or parts.password:
        raise FetchError("网址里不能带账号密码")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise FetchError("网址缺少域名")
    default = 443 if parts.scheme == "https" else 80
    if parts.port not in (None, default):
        raise FetchError("只支持默认端口（80 / 443）")
    try:
        ipaddress.ip_address(host)
        ips = [host]
    except ValueError:
        ips = resolver(host, default)
    if not ips:
        raise FetchError(f"域名 {host} 没有解析结果")
    for ip in ips:
        check_public(ip)
    ip = ips[0]
    netloc = f"[{ip}]" if ":" in ip else ip
    path = parts.path or "/"
    pinned = f"{parts.scheme}://{netloc}{path}" + (f"?{parts.query}" if parts.query else "")
    return pinned, host, host


def _decode(data: bytes, content_type: str) -> str:
    m = re.search(r"charset=([\w-]+)", content_type, re.I)
    candidates = [m.group(1)] if m else []
    if sniff := _META_CHARSET.search(data[:4096]):
        candidates.append(sniff.group(1).decode("ascii", "ignore"))
    for enc in [*candidates, "utf-8", "gb18030"]:
        try:
            return data.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", errors="replace")


def fetch(url: str, *, resolver: Resolver | None = None, transport: httpx.BaseTransport | None = None) -> Fetched:
    resolve = resolver or _system_resolver
    # trust_env=False：不走环境变量里的代理（否则连接的是代理，上面固定 IP 的校验就失去意义）
    with httpx.Client(timeout=TIMEOUT, follow_redirects=False, transport=transport, trust_env=False) as client:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            pinned, host_header, sni = _target(current, resolve)
            extensions = {"sni_hostname": sni} if current.lower().startswith("https") else {}
            headers = {"Host": host_header, "User-Agent": USER_AGENT, "Accept": "text/html,text/plain;q=0.9"}
            try:
                with client.stream("GET", pinned, headers=headers, extensions=extensions) as resp:
                    if resp.is_redirect:
                        location = resp.headers.get("location")
                        if not location:
                            raise FetchError(f"网址返回跳转（{resp.status_code}）但没有目标地址")
                        current = urljoin(current, location)
                        continue
                    if resp.status_code != 200:
                        raise FetchError(f"网址返回 {resp.status_code}")
                    content_type = resp.headers.get("content-type", "").lower()
                    if not content_type.startswith(TEXT_TYPES):
                        raise FetchError("只支持网页与纯文本（PDF、Word 请下载后上传）")
                    data = bytearray()
                    for block in resp.iter_bytes():
                        data += block
                        if len(data) > MAX_BYTES:
                            raise FetchError(f"页面超过 {MAX_BYTES // 1024 // 1024} MB")
                    return Fetched(current, content_type, _decode(bytes(data), content_type))
            except httpx.TimeoutException as exc:
                raise FetchError("网址访问超时") from exc
            except httpx.HTTPError as exc:
                raise FetchError(f"网址访问失败：{type(exc).__name__}") from exc
        raise FetchError(f"跳转超过 {MAX_REDIRECTS} 次")


def resolve_redirects(
    url: str, *, resolver: Resolver | None = None, transport: httpx.BaseTransport | None = None,
    max_hops: int = SHORT_LINK_HOPS, timeout: float = SHORT_LINK_TIMEOUT,
) -> str:  # fmt: skip
    """短链展开（B-18）：一跳一跳地跟，每跳都按 fetch 的同一套规则校验（公网地址、默认端口、不带账号密码、
    连已校验的 IP、不走代理）。只发 HEAD，服务端不支持时退回 GET 且不读正文；返回最终地址。不合规抛 FetchError。"""
    resolve = resolver or _system_resolver
    with httpx.Client(timeout=timeout, follow_redirects=False, transport=transport, trust_env=False) as client:
        current = url
        for _ in range(max_hops + 1):
            pinned, host_header, sni = _target(current, resolve)
            kwargs = {
                "headers": {"Host": host_header, "User-Agent": USER_AGENT},
                "extensions": {"sni_hostname": sni} if current.lower().startswith("https") else {},
            }
            try:
                resp = client.head(pinned, **kwargs)
                if resp.status_code in (405, 501):  # 不支持 HEAD
                    with client.stream("GET", pinned, **kwargs) as resp:
                        pass  # 只看状态码与跳转地址，不读正文
            except httpx.TimeoutException as exc:
                raise FetchError("短链访问超时") from exc
            except httpx.HTTPError as exc:
                raise FetchError(f"短链访问失败：{type(exc).__name__}") from exc
            location = resp.headers.get("location") if resp.is_redirect else None
            if not location:
                return current
            current = urljoin(current, location)
        raise FetchError(f"跳转超过 {max_hops} 次")
