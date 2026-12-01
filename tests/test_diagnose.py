import os
import runpy
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "diagnose.py"
probe = runpy.run_path(str(SCRIPT))["probe"]
NAV = "/x/web-interface/nav"
UPLOADS = "/x/space/wbi/arc/search"
SESSDATA = "dummy%2Csecret"
FULL = f"SESSDATA={SESSDATA}; buvid3=private-device"
KEYS = {
    "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
    "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
}


@pytest.mark.parametrize("full_session", [False, True])
async def test_reports_login_and_upload_count_without_echoing_cookie(full_session, capsys):
    def handle(request):
        assert request.method == "GET" and request.url.host == "api.bilibili.com"
        assert request.headers["cookie"] == (FULL if full_session else f"SESSDATA={SESSDATA}")
        if request.url.path == NAV:
            return httpx.Response(200, json={"code": 0, "data": {"isLogin": True, "wbi_img": KEYS}})
        assert request.url.path == UPLOADS
        return httpx.Response(200, json={"code": 0, "data": {"list": {"vlist": []}}})

    value = FULL if full_session else SESSDATA
    assert await probe("2", value, full_session=full_session, transport=httpx.MockTransport(handle)) == 0
    output = capsys.readouterr().out
    assert f"{NAV}：HTTP 200，code=0，isLogin=true" in output
    assert f"{UPLOADS}：HTTP 200，code=0" in output
    assert "读到 0 条" in output
    assert SESSDATA not in output and "private-device" not in output


@pytest.mark.parametrize("status", [302, 412])
async def test_block_or_redirect_never_leads_to_another_request(status, capsys):
    requests = []

    def handle(request):
        requests.append(request.url.path)
        return httpx.Response(status, headers={"Location": "https://elsewhere.example/"}, text=FULL)

    assert await probe("2", FULL, full_session=True, transport=httpx.MockTransport(handle)) == 1
    assert requests == [NAV]
    output = capsys.readouterr().out
    assert f"{NAV}：HTTP {status}" in output
    assert SESSDATA not in output and "private-device" not in output
    assert ("至少等 15 分钟" in output) == (status == 412)


@pytest.mark.parametrize("value,full_session", [
    (FULL, False),
    ("buvid3=device", True),
    ("abc\r\nX: injected", True),
    (f"Cookie: buvid3=device; SESSDATA={SESSDATA}", True),
    (f"{FULL}; SESSDATA=duplicate", True),
])
async def test_invalid_credentials_never_go_to_network(value, full_session):
    async def reject(_):
        pytest.fail("invalid input must not trigger a request")

    with pytest.raises(ValueError):
        await probe("2", value, full_session=full_session, transport=httpx.MockTransport(reject))


def test_cli_refuses_to_read_a_secret_from_stdin():
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "2"], input=SESSDATA + "\n",
        text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True, timeout=5,
    )
    assert result.returncode == 2
    assert "不能从管道读取凭据" in result.stderr
    assert SESSDATA not in result.stdout + result.stderr
