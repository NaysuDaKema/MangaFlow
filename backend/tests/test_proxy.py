"""Image proxy SSRF guard and signed local-file streaming."""

from __future__ import annotations

from pathlib import Path

import pytest
from app.core.config import Settings
from app.core.errors import SSRFBlockedError
from app.core.tokens import create_file_token
from app.services.images import validate_image_url

PRIVATE_URLS = [
    "http://127.0.0.1/secret.png",
    "http://127.0.0.1:8080/secret.png",
    "http://localhost/x.png",
    "http://10.1.2.3/a.png",
    "http://172.16.5.5/a.png",
    "http://192.168.0.10/a.png",
    "http://169.254.169.254/latest/meta-data/",
    "http://0.0.0.0/a.png",
    "http://[::1]/a.png",
    "http://[fe80::1]/a.png",
    "http://100.64.0.1/a.png",
]

FORBIDDEN_SCHEMES = [
    "ftp://example.com/a.png",
    "file:///C:/Windows/win.ini",
    "file:///etc/passwd",
    "gopher://example.com/a.png",
    "data:image/png;base64,AAAA",
    "javascript:alert(1)",
]


@pytest.mark.parametrize("url", PRIVATE_URLS)
async def test_proxy_rejects_private_hosts(client, url: str) -> None:
    """Private/loopback/link-local targets are ``400`` by default."""
    response = await client.get("/image", params={"url": url})
    assert response.status_code == 400
    assert "detail" in response.json()


@pytest.mark.parametrize("url", FORBIDDEN_SCHEMES)
async def test_proxy_rejects_non_http_schemes(client, url: str) -> None:
    """Only http(s) reaches the outbound client."""
    response = await client.get("/image", params={"url": url})
    assert response.status_code == 400
    assert "detail" in response.json()


async def test_proxy_requires_url_parameter(client) -> None:
    """A missing ``url`` is a validation error (422), never a fetch."""
    assert (await client.get("/image")).status_code == 422
    assert (await client.get("/image", params={"url": "   "})).status_code == 400


@pytest.mark.parametrize("url", PRIVATE_URLS + FORBIDDEN_SCHEMES)
async def test_validate_image_url_blocks_directly(url: str) -> None:
    """The guard lives in the service layer, not only in the route."""
    with pytest.raises(SSRFBlockedError):
        await validate_image_url(url, Settings(allow_private_image_hosts=False))


async def test_private_hosts_can_be_allowed_explicitly() -> None:
    """``MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS=true`` unlocks LAN mirrors."""
    settings = Settings(allow_private_image_hosts=True)
    target = await validate_image_url("http://127.0.0.1/a.png", settings)
    assert target.host == "127.0.0.1"
    assert target.scheme == "http"


async def test_credentials_in_url_are_rejected() -> None:
    """URLs smuggling credentials are refused even for public hosts."""
    with pytest.raises(SSRFBlockedError):
        await validate_image_url("http://user:pass@example.com/a.png", Settings())


async def test_local_file_endpoint_serves_configured_root(app, client, tmp_path: Path) -> None:
    """A signed locator inside a configured local source streams the bytes."""
    library = tmp_path / "library"
    library.mkdir()
    image = library / "page.png"
    payload = b"\x89PNG\r\n\x1a\nfake-image-bytes"
    image.write_bytes(payload)

    configured = await client.post(
        "/sources/localfolder/config", json={"path": str(library)}
    )
    assert configured.status_code == 200
    assert configured.json()["requires_config"] is True

    secret = app.state.settings.secret_key
    token = create_file_token(str(image), secret)
    response = await client.get(f"/local/file/{token}")
    assert response.status_code == 200
    assert response.content == payload
    assert response.headers["content-type"] == "image/png"


async def test_local_file_endpoint_rejects_outside_paths(app, client, tmp_path: Path) -> None:
    """A valid signature for a file outside the configured root is ``404``."""
    library = tmp_path / "library"
    library.mkdir()
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"nope")
    await client.post("/sources/localfolder/config", json={"path": str(library)})
    secret = app.state.settings.secret_key
    token = create_file_token(str(outside), secret)
    assert (await client.get(f"/local/file/{token}")).status_code == 404


async def test_local_file_endpoint_rejects_bad_token(client) -> None:
    """Unsigned locators never reach the filesystem."""
    response = await client.get("/local/file/not-a-signed-token")
    assert response.status_code == 400
