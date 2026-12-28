"""独立云端 HTTPS 抓取：固定已核验 DNS 地址，逐跳检查，拒绝私网与不受控解压。"""

import hashlib
import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import suppress
from dataclasses import dataclass
from html.parser import HTMLParser
from io import BytesIO
from threading import BoundedSemaphore, Timer
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from PIL import Image

from app.services.cloud_images import (
    MAX_IMAGE_BYTES,
    MAX_IMAGE_PIXELS,
    MAX_RESPONSE_BYTES,
    object_key,
)
from app.services.image_processing import ImageValidationError, inspect_image
from app.services.storage import ObjectConflict, ObjectNotFound, Storage, StorageUnavailable

MAX_HTML_BYTES = 1024 * 1024
_FETCH_SECONDS = 45
_DNS_WORKERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cloud-public-dns")
_DNS_SLOTS = BoundedSemaphore(2)
_MIME = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}


class RemoteFetchError(StorageUnavailable):
    """不回显 URL、查询参数、远端响应或网络错误。"""


def _public_ip(value: str) -> str:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        raise RemoteFetchError("来源地址不是有效公网地址") from None
    if (
        not address.is_global
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
        or address.is_loopback
        or address.is_link_local
        or (
            isinstance(address, ipaddress.IPv6Address)
            and (
                address.ipv4_mapped is not None
                or address.sixtofour is not None
                or address.teredo is not None
            )
        )
    ):
        raise RemoteFetchError("来源地址必须是公网地址")
    return str(address)


def normalize_url(value: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 4096:
        raise RemoteFetchError("来源链接无效")
    if any(ord(c) <= 32 or ord(c) == 127 or c == "\\" for c in value):
        raise RemoteFetchError("来源链接无效")
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in {None, 443}
        ):
            raise ValueError
        hostname = parsed.hostname.rstrip(".").encode("idna").decode("ascii").lower()
        if "%" in hostname or not hostname:
            raise ValueError
        try:
            ip = ipaddress.ip_address(hostname)
        except ValueError:
            if (
                len(hostname) > 253
                or "." not in hostname
                or any(
                    not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                    for label in hostname.split(".")
                )
            ):
                raise ValueError
        else:
            _public_ip(str(ip))
        host = f"[{hostname}]" if ":" in hostname else hostname
        # 原始路径保留百分号转义；不接受 fragment，避免同一抓图有多个无意义指纹。
        normalized = urlunsplit(
            (
                "https",
                host,
                quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~"),
                quote(parsed.query, safe="%:@!$&'()*+,;=/?-._~"),
                "",
            )
        )
        if len(normalized) > 4096:
            raise ValueError
        return normalized
    except (ValueError, UnicodeError):
        raise RemoteFetchError("来源链接必须是有效的公网 HTTPS 地址") from None


def _resolve_public(hostname: str, remaining: float) -> list[str]:
    try:
        return [_public_ip(str(ipaddress.ip_address(hostname)))]
    except ValueError:
        pass
    if not _DNS_SLOTS.acquire(blocking=False):
        raise RemoteFetchError("来源地址解析繁忙，请稍后重试")
    try:
        future = _DNS_WORKERS.submit(socket.getaddrinfo, hostname, 443, 0, socket.SOCK_STREAM)
    except Exception:
        _DNS_SLOTS.release()
        raise RemoteFetchError("暂时无法解析来源地址") from None
    future.add_done_callback(lambda _: _DNS_SLOTS.release())
    try:
        resolved = future.result(timeout=min(5, remaining))
    except (FutureTimeout, OSError):
        raise RemoteFetchError("来源地址解析超时或失败") from None
    addresses = list(dict.fromkeys(_public_ip(item[4][0]) for item in resolved))
    if not addresses:
        raise RemoteFetchError("来源地址没有有效公网解析结果")
    return addresses


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """连接固定 IP，证书验证和 SNI 仍使用原域名，不再次解析域名。"""

    def __init__(self, hostname: str, address: str, timeout: float):
        super().__init__(hostname, port=443, timeout=timeout, context=ssl.create_default_context())
        self._address = address
        self.wire_socket = None
        self._deadline = time.monotonic() + timeout
        self._timer = None

    def _remaining(self):
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return remaining

    def arm_deadline(self):
        def abort():
            if self.wire_socket is not None:
                with suppress(OSError):
                    self.wire_socket.shutdown(socket.SHUT_RDWR)

        self._timer = Timer(self._remaining(), abort)
        self._timer.daemon = True
        self._timer.start()

    def close(self):
        # HTTPResponse 对 Connection: close 会调用这里但仍在读 response 文件。
        # deadline timer 由抓取 finally 显式停止，防止提前取消读体时限。
        super().close()

    def stop_deadline(self):
        if self._timer is not None:
            self._timer.cancel()

    def connect(self):
        raw = socket.create_connection((self._address, 443), timeout=self._remaining())
        try:
            raw.settimeout(self._remaining())
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
            self.wire_socket = self.sock
            self.sock.settimeout(self._remaining())
        except BaseException:
            raw.close()
            raise


def _open(url: str, address: str, timeout: float):
    parsed = urlsplit(url)
    connection = _PinnedHTTPSConnection(parsed.hostname, address, timeout)
    target = urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
    try:
        connection.arm_deadline()
        connection.request(
            "GET",
            target,
            headers={
                "Accept": "text/html,image/jpeg,image/png,image/webp;q=0.9,*/*;q=0.1",
                "Accept-Encoding": "identity",
                "User-Agent": "SparepartsShopImageFetcher/1.0",
            },
        )
        if connection.wire_socket is not None:
            connection.wire_socket.settimeout(connection._remaining())
        return connection, connection.getresponse()
    except BaseException:
        connection.stop_deadline()
        connection.close()
        raise


@dataclass(frozen=True)
class FetchResult:
    data: bytes
    content_type: str
    final_url: str
    charset: str = "utf-8"


class SafeFetcher:
    """只在云运行端使用；测试显式注入解析器与连接器，不发真实网络请求。"""

    def __init__(self, *, resolver=None, opener=None, clock=None):
        self.resolver = resolver or _resolve_public
        self.opener = opener or _open
        self.clock = clock or time.monotonic

    def fetch(self, url: str, *, max_bytes: int, image_header: bool = False) -> FetchResult:
        current = normalize_url(url)
        deadline = self.clock() + _FETCH_SECONDS
        for hop in range(4):
            remaining = deadline - self.clock()
            if remaining <= 0:
                raise RemoteFetchError("来源读取超时")
            hostname = urlsplit(current).hostname
            addresses = self.resolver(hostname, remaining)
            # 即使测试/替代解析器也必须验证所有结果，不能挑一个公网结果忽略内网结果。
            if not addresses:
                raise RemoteFetchError("来源地址没有有效解析结果")
            addresses = [_public_ip(address) for address in addresses]
            connection = response = None
            try:
                remaining = deadline - self.clock()
                if remaining <= 0:
                    raise RemoteFetchError("来源读取超时")
                connection, response = self.opener(current, addresses[0], remaining)
                if deadline <= self.clock():
                    raise RemoteFetchError("来源读取超时")
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.getheader("Location")
                    if (
                        not location
                        or hop == 3
                        or any(ord(c) <= 32 or ord(c) == 127 or c == "\\" for c in location)
                    ):
                        raise RemoteFetchError("来源重定向无效或次数过多")
                    current = normalize_url(urljoin(current, location))
                    continue
                if response.status != 200:
                    raise RemoteFetchError("来源未返回可读取的内容")
                if response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise RemoteFetchError("来源必须返回未压缩的传输内容")
                content_type = (
                    response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
                )
                if image_header and content_type in _MIME.values():
                    return FetchResult(b"", content_type, current)
                length = response.getheader("Content-Length")
                if length is not None and (not length.isdigit() or int(length) > max_bytes):
                    raise RemoteFetchError("来源内容超过大小限制")
                data = bytearray()
                while True:
                    remaining = deadline - self.clock()
                    if remaining <= 0:
                        raise RemoteFetchError("来源读取超时")
                    wire = getattr(connection, "wire_socket", None)
                    if wire is not None:
                        wire.settimeout(min(5, remaining))
                    chunk = response.read1(min(65536, max_bytes + 1 - len(data)))
                    if deadline <= self.clock():
                        raise RemoteFetchError("来源读取超时")
                    if not chunk:
                        break
                    data.extend(chunk)
                    if len(data) > max_bytes:
                        raise RemoteFetchError("来源内容超过大小限制")
                if not data:
                    raise RemoteFetchError("来源内容为空")
                return FetchResult(bytes(data), content_type, current)
            except (OSError, ValueError, http.client.HTTPException):
                raise RemoteFetchError("来源读取失败，请稍后重试") from None
            finally:
                if response is not None:
                    with suppress(OSError, http.client.HTTPException):
                        response.close()
                if connection is not None:
                    if hasattr(connection, "stop_deadline"):
                        connection.stop_deadline()
                    with suppress(OSError):
                        connection.close()
        raise RemoteFetchError("来源重定向次数过多")


def _srcset_urls(value: str) -> list[str]:
    # URL token 可以包含逗号（尤其 data:）；不能简单split(',')把Base64尾部猜成相对URL。
    urls, index, length = [], 0, len(value)
    while index < length and len(urls) < 20:
        while index < length and (value[index].isspace() or value[index] == ","):
            index += 1
        start = index
        while index < length and not value[index].isspace():
            index += 1
        token = value[start:index]
        if not token:
            break
        if token.endswith(","):
            urls.append(token.rstrip(","))
            continue
        start = index
        while index < length and value[index] != ",":
            index += 1
        descriptor = value[start:index].strip()
        if not descriptor or re.fullmatch(
            r"(?:[1-9][0-9]*w|(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)x)", descriptor
        ):
            urls.append(token)
        index += 1
    return urls


class _ImageHTML(HTMLParser):
    def __init__(self, page_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = page_url
        self._base_seen = False
        self.candidates: list[tuple[str, str]] = []

    def handle_starttag(self, tag, attrs):
        if len(self.candidates) >= 100:
            return
        attrs = dict(attrs)
        if tag == "base" and not self._base_seen and attrs.get("href"):
            self._base_seen = True
            self.base_url = urljoin(self.base_url, attrs["href"])
        elif (
            tag == "meta"
            and (attrs.get("property") or attrs.get("name") or "").lower()
            in {
                "og:image",
                "og:image:url",
                "og:image:secure_url",
                "twitter:image",
            }
            and attrs.get("content")
        ):
            self.candidates.append((urljoin(self.base_url, attrs["content"]), ""))
        elif tag in {"img", "source"}:
            caption = (attrs.get("alt") or "")[:500]
            if tag == "img" and attrs.get("src"):
                self.candidates.append((urljoin(self.base_url, attrs["src"]), caption))
            if attrs.get("srcset"):
                for candidate in _srcset_urls(attrs["srcset"]):
                    self.candidates.append((urljoin(self.base_url, candidate), caption))


def discover_remote_images(source_url: str, *, fetcher: SafeFetcher | None = None):
    from app.services.cloud_images import RemoteImageCandidate

    normalized_source = normalize_url(source_url)
    # 归一化只用于抓取；来源证据须原样返回，供 AI 编排与提供方引用逐值核对。
    response = (fetcher or SafeFetcher()).fetch(
        normalized_source, max_bytes=MAX_HTML_BYTES, image_header=True
    )
    if response.content_type in _MIME.values():
        return [RemoteImageCandidate(response.final_url, source_url)]
    if response.content_type not in {"text/html", "application/xhtml+xml"}:
        raise RemoteFetchError("来源不是可解析的网页或图片")
    parser = _ImageHTML(response.final_url)
    try:
        parser.feed(response.data.decode("utf-8", errors="replace"))
        parser.close()
    except (ValueError, RecursionError):
        raise RemoteFetchError("来源网页格式无法解析") from None
    found, seen, response_size = [], set(), 32
    for url, caption in parser.candidates:
        try:
            normalized = normalize_url(url)
        except RemoteFetchError:
            continue
        if normalized not in seen:
            candidate_size = (
                len(
                    json.dumps(
                        {
                            "url": normalized,
                            "source_url": source_url,
                            "caption": caption,
                        },
                        ensure_ascii=True,
                    ).encode()
                )
                + 2
            )
            if response_size + candidate_size > MAX_RESPONSE_BYTES:
                break
            found.append(RemoteImageCandidate(normalized, source_url, caption))
            seen.add(normalized)
            response_size += candidate_size
        if len(found) == 20:
            break
    return found


def import_remote_image(
    storage: Storage,
    url: str,
    staging_key: str,
    *,
    fetcher: SafeFetcher | None = None,
):
    from app.services.cloud_images import RemoteImportedImage

    object_key(staging_key, ("uploads/ai/",))
    url = normalize_url(url)
    fingerprint = hashlib.sha256(url.encode()).hexdigest()
    try:
        existing = storage.head(staging_key)
    except ObjectNotFound:
        existing = None
    if existing is not None:
        if existing.request_fingerprint != fingerprint:
            raise ObjectConflict("远程抓图目标已绑定其他来源")
        data = storage.read_limited(staging_key, MAX_IMAGE_BYTES, source_etag=existing.etag)
        info = inspect_image(data, existing.content_type)
        return RemoteImportedImage(**info.__dict__, source_etag=existing.etag, key=staging_key)
    response = (fetcher or SafeFetcher()).fetch(url, max_bytes=MAX_IMAGE_BYTES)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(response.data), formats=list(_MIME)) as image:
                content_type = _MIME[image.format]
    except (
        OSError,
        ValueError,
        KeyError,
        Image.DecompressionBombWarning,
        Image.DecompressionBombError,
    ):
        raise ImageValidationError("远程内容不是支持的图片") from None
    info = inspect_image(
        response.data, content_type, max_bytes=MAX_IMAGE_BYTES, max_pixels=MAX_IMAGE_PIXELS
    )
    storage.put_file_if_absent(
        staging_key, BytesIO(response.data), content_type, request_fingerprint=fingerprint
    )
    actual = storage.head(staging_key)
    if (
        actual.request_fingerprint != fingerprint
        or actual.sha256 != info.sha256
        or actual.size_bytes != info.bytes
        or actual.content_type != info.content_type
    ):
        raise ObjectConflict("远程抓图目标内容不一致")
    return RemoteImportedImage(**info.__dict__, source_etag=actual.etag, key=staging_key)
