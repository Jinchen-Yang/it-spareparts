"""HTTPS抓图安全边界使用离线连接器验证，不请求公网或云元数据服务。"""

import hashlib
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from app.services.cloud_images import FakeCloudImages
from app.services.cloud_import import (
    RemoteFetchError,
    SafeFetcher,
    _PinnedHTTPSConnection,
    discover_remote_images,
    normalize_url,
)
from app.services.storage import MemoryStorage, ObjectConflict

PUBLIC = "93.184.216.34"
URL = "https://vendor.example/products/pn"


class Response:
    def __init__(self, data=b"image", status=200, headers=None, *, error=None):
        self.data, self.status = BytesIO(data), status
        self.headers, self.error = headers or {}, error
        self.closed, self.reads = False, []

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def read1(self, size):
        self.reads.append(size)
        if self.error:
            raise self.error
        return self.data.read(size)

    def close(self):
        self.closed = True


class FixtureNetwork:
    def __init__(self, responses, addresses=None):
        self.responses = list(responses)
        self.addresses = addresses or [PUBLIC]
        self.connections, self.requests, self.resolutions = [], [], []

    def resolve(self, host, remaining):
        self.resolutions.append(host)
        return list(self.addresses)

    def open(self, url, address, timeout):
        self.requests.append((url, address, timeout))
        connection = SimpleNamespace(close=Mock(), wire_socket=None)
        self.connections.append(connection)
        return connection, self.responses.pop(0)

    def fetcher(self):
        return SafeFetcher(resolver=self.resolve, opener=self.open)


@pytest.mark.parametrize(
    "url",
    [
        "http://vendor.example/a",
        "file:///etc/passwd",
        "https://localhost/a",
        "https://127.0.0.1/a",
        "https://169.254.169.254/latest/meta-data",
        "https://10.1.2.3/a",
        "https://192.168.1.1/a",
        "https://100.100.100.200/",
        "https://[::1]/",
        "https://[fe80::1]/",
        "https://[::ffff:127.0.0.1]/",
        "https://[2002:7f00:1::]/",
        "https://224.0.0.1/a",
        "https://vendor.example:444/a",
        "https://user:password@vendor.example/a",
        "https://vendor.example/a\r\nHeader:x",
        "https://vendor.example\\@127.0.0.1/a",
        "https://[fe80::1%eth0]/a",
    ],
)
def test_unsafe_urls_rejected_before_connection(url):
    network = FixtureNetwork([])
    with pytest.raises(RemoteFetchError):
        network.fetcher().fetch(url, max_bytes=100)
    assert not network.requests


@pytest.mark.parametrize(
    "addresses",
    [
        ["127.0.0.1"],
        [PUBLIC, "10.0.0.1"],
        ["::1", PUBLIC],
        ["169.254.169.254"],
        ["224.0.0.1"],
        ["::ffff:93.184.216.34"],
    ],
)
def test_all_dns_results_must_be_public(addresses):
    network = FixtureNetwork([], addresses)
    with pytest.raises(RemoteFetchError):
        network.fetcher().fetch(URL, max_bytes=100)
    assert not network.requests


def test_pin_resolved_ip_and_do_not_pass_hostname_to_socket(monkeypatch):
    from app.services import cloud_import

    raw, tls = Mock(), Mock()
    connector = Mock(return_value=raw)
    monkeypatch.setattr(cloud_import.socket, "create_connection", connector)
    context = Mock()
    context.wrap_socket.return_value = tls
    monkeypatch.setattr(cloud_import.ssl, "create_default_context", lambda: context)
    connection = _PinnedHTTPSConnection("vendor.example", PUBLIC, 10)
    connection.connect()
    assert connector.call_args.args[0] == (PUBLIC, 443)
    context.wrap_socket.assert_called_once_with(raw, server_hostname="vendor.example")
    connection.close()


def test_redirect_is_rechecked_before_network_and_closes_previous_response():
    response = Response(status=302, headers={"Location": "https://169.254.169.254/latest"})
    network = FixtureNetwork([response])
    with pytest.raises(RemoteFetchError):
        network.fetcher().fetch(URL, max_bytes=100)
    assert len(network.requests) == 1 and response.closed
    network.connections[0].close.assert_called_once()


def test_dns_rebinding_on_redirect_cannot_bypass_ip_check():
    network = FixtureNetwork([Response(status=302, headers={"Location": "/next"})])
    count = 0

    def resolve(host, remaining):
        nonlocal count
        count += 1
        return [PUBLIC] if count == 1 else ["127.0.0.1"]

    fetcher = SafeFetcher(resolver=resolve, opener=network.open)
    with pytest.raises(RemoteFetchError):
        fetcher.fetch(URL, max_bytes=100)
    assert len(network.requests) == 1


def test_redirect_cap_no_cookie_or_authorization_forwarding():
    responses = [Response(status=302, headers={"Location": f"/next-{index}"}) for index in range(4)]
    network = FixtureNetwork(responses)
    with pytest.raises(RemoteFetchError):
        network.fetcher().fetch(URL, max_bytes=100)
    assert len(network.requests) == 4 and all(item.closed for item in responses)


@pytest.mark.parametrize(
    "headers,data",
    [
        ({"Content-Encoding": "gzip"}, b"zipped"),
        ({"Content-Length": "101"}, b"small"),
        ({"Content-Length": "garbage"}, b"small"),
        ({"Content-Length": "2"}, b"x" * 101),
    ],
)
def test_declared_or_actual_size_and_compression_are_bounded(headers, data):
    response = Response(data, headers=headers)
    with pytest.raises(RemoteFetchError):
        FixtureNetwork([response]).fetcher().fetch(URL, max_bytes=100)
    assert response.closed
    assert response.data.tell() <= 101


def test_errors_never_expose_signed_url_or_body():
    private = URL + "?token=secret"
    response = Response(error=OSError(private))
    with pytest.raises(RemoteFetchError) as caught:
        FixtureNetwork([response]).fetcher().fetch(private, max_bytes=100)
    assert "secret" not in str(caught.value) and response.closed


def test_total_deadline_not_just_per_read_timeout():
    network = FixtureNetwork([Response(b"image")])
    values = iter([0, 0, 0, 46])
    fetcher = SafeFetcher(resolver=network.resolve, opener=network.open, clock=lambda: next(values))
    with pytest.raises(RemoteFetchError, match="超时"):
        fetcher.fetch(URL, max_bytes=100)
    assert network.connections[0].close.called


def test_html_uses_real_relative_og_img_srcset_with_dedup_and_limit():
    body = b"""<html><base href="https://cdn.example/assets/">
    <meta property="og:image" content="hero.png">
    <img src="hero.png" alt="PN-A"><img src="/a.png" alt="front"
    srcset="small.png 1x, large.png 2x"><img src="http://127.0.0.1/no">
    <img src="data:image/png;base64,AAAA"><img src="https://169.254.169.254/no">
    </html>"""
    response = Response(body, headers={"Content-Type": "text/html; charset=utf-8"})
    candidates = discover_remote_images(URL, fetcher=FixtureNetwork([response]).fetcher())
    assert [item.url for item in candidates] == [
        "https://cdn.example/assets/hero.png",
        "https://cdn.example/a.png",
        "https://cdn.example/assets/small.png",
        "https://cdn.example/assets/large.png",
    ]
    assert all(item.source_url == URL for item in candidates)
    assert candidates[1].caption == "front"


def test_html_limit_and_maximum_twenty_candidates():
    body = "".join(f'<img src="/images/{index}.png">' for index in range(1000)).encode()
    network = FixtureNetwork([Response(body, headers={"Content-Type": "text/html"})])
    assert len(discover_remote_images(URL, fetcher=network.fetcher())) == 20
    network = FixtureNetwork(
        [Response(b"x" * (1024 * 1024 + 1), headers={"Content-Type": "text/html"})]
    )
    with pytest.raises(RemoteFetchError):
        discover_remote_images(URL, fetcher=network.fetcher())


def test_import_real_decode_hash_and_retry_never_refetches_changed_url(monkeypatch):
    output = BytesIO()
    Image.new("RGB", (80, 60), "blue").save(output, "PNG")
    image = output.getvalue()
    # MIME 可以是常见下载流；真实格式始终由完整图片解码决定。
    network = FixtureNetwork(
        [Response(image, headers={"Content-Type": "application/octet-stream"})]
    )
    storage = MemoryStorage()
    cloud = FakeCloudImages(storage, fetcher=network.fetcher())
    result = cloud.import_remote_image(URL, "uploads/ai/run/image")
    assert result.sha256 == hashlib.sha256(image).hexdigest()
    assert result.content_type == "image/png" and result.bytes == len(image)
    assert cloud.import_remote_image(URL, result.key) == result
    assert len(network.requests) == 1
    with pytest.raises(ObjectConflict):
        cloud.import_remote_image("https://other.example/photo", result.key)


def test_url_unicode_path_is_encoded_without_reencoding_existing_escapes():
    assert normalize_url("https://例子.com/图片%20a.png?q=中文#view") == (
        "https://xn--fsqu00a.com/%E5%9B%BE%E7%89%87%20a.png?q=%E4%B8%AD%E6%96%87"
    )


def test_connection_wall_timer_interrupts_slow_headers_independent_of_read_progress():
    from threading import Event

    interrupted = Event()
    connection = _PinnedHTTPSConnection("vendor.example", PUBLIC, 0.03)
    connection.wire_socket = SimpleNamespace(shutdown=lambda *_: interrupted.set())
    try:
        connection.arm_deadline()
        assert interrupted.wait(0.5)
    finally:
        connection.stop_deadline()


def test_fetch_supports_final_direct_image_candidate_without_body_download():
    response = Response(b"never-read", headers={"Content-Type": "image/jpeg"})
    result = discover_remote_images(URL, fetcher=FixtureNetwork([response]).fetcher())
    assert result[0].url == URL and not response.reads
    assert response.closed


def test_import_rejects_html_disguised_as_jpeg_and_animation():
    from app.services.image_processing import ImageValidationError

    false_jpeg = Response(b"<html>not an image</html>", headers={"Content-Type": "image/jpeg"})
    cloud = FakeCloudImages(MemoryStorage(), fetcher=FixtureNetwork([false_jpeg]).fetcher())
    with pytest.raises(ImageValidationError):
        cloud.import_remote_image(URL, "uploads/ai/run/invalid")
    output = BytesIO()
    frame = Image.new("RGB", (50, 50), "red")
    frame.save(
        output,
        "WEBP",
        save_all=True,
        append_images=[Image.new("RGB", (50, 50), "blue")],
        duration=100,
        loop=0,
    )
    animated = Response(output.getvalue(), headers={"Content-Type": "image/webp"})
    cloud = FakeCloudImages(MemoryStorage(), fetcher=FixtureNetwork([animated]).fetcher())
    with pytest.raises(ImageValidationError):
        cloud.import_remote_image(URL, "uploads/ai/run/animation")


def test_discovery_preserves_exact_evidence_url_while_fetching_normalized_address():
    evidence = "https://Vendor.Example:443#product"
    network = FixtureNetwork(
        [Response(b'<img src="/actual.png">', headers={"Content-Type": "text/html"})]
    )
    result = discover_remote_images(evidence, fetcher=network.fetcher())
    assert result[0].source_url == evidence
    assert network.requests[0][0] == "https://vendor.example/"


def test_cloud_ram_template_allows_only_ai_staging_writes():
    import json
    from pathlib import Path

    policy = json.loads(
        (Path(__file__).parents[2] / "deploy/cloud-images/ram-processor.json.example").read_text()
    )
    writes = [
        statement for statement in policy["Statement"] if "oss:PutObject" in statement["Action"]
    ]
    resources = {resource for statement in writes for resource in statement["Resource"]}
    assert "acs:oss:*:*:REPLACE_WITH_BUCKET/uploads/ai/*" in resources
    assert "acs:oss:*:*:REPLACE_WITH_BUCKET/uploads/*" not in resources
    assert all(resource.startswith("acs:oss:*:*:REPLACE_WITH_BUCKET/") for resource in resources)
    assert all("oss:DeleteObject" not in statement["Action"] for statement in policy["Statement"])


def test_srcset_data_url_payload_is_not_invented_as_relative_image_address():
    network = FixtureNetwork(
        [
            Response(
                b'<img srcset="data:image/png;base64,AAAA 1x, /actual.png 2x">',
                headers={"Content-Type": "text/html"},
            )
        ]
    )
    found = discover_remote_images(URL, fetcher=network.fetcher())
    assert [item.url for item in found] == ["https://vendor.example/actual.png"]
