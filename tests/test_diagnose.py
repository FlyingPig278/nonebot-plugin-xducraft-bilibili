import os
import re
import runpy
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "diagnose.py"
diagnose = runpy.run_path(str(SCRIPT))
probe = diagnose["probe"]
read_input = diagnose["read_input"]
NAV = "/x/web-interface/nav"
UPLOADS = "/x/space/wbi/arc/search"
SESSDATA = "dummy%2Csecret"
FULL = f"SESSDATA={SESSDATA}; buvid3=private-device"
KEYS = {
    "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
    "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
}


@pytest.mark.parametrize("mode", ["sessdata", "with-buvid3", "full-session"])
async def test_reports_login_and_upload_count_without_echoing_cookie(mode, capsys):
    full_session = mode == "full-session"
    buvid3 = "private-device" if mode == "with-buvid3" else ""
    expected = f"SESSDATA={SESSDATA}"
    if full_session:
        expected = FULL + "; bili_jct=private-csrf"
    elif buvid3:
        expected = FULL

    def handle(request):
        assert request.method == "GET" and request.url.host == "api.bilibili.com"
        assert request.headers["cookie"] == expected
        if request.url.path == NAV:
            return httpx.Response(200, json={"code": 0, "data": {"isLogin": True, "wbi_img": KEYS}})
        assert request.url.path == UPLOADS
        return httpx.Response(200, json={"code": 0, "data": {"list": {"vlist": []}}})

    value = expected if full_session else SESSDATA
    assert await probe(
        "2", value, full_session=full_session, buvid3=buvid3, transport=httpx.MockTransport(handle),
    ) == 0
    output = capsys.readouterr().out
    assert f"{NAV}：HTTP 200，code=0，isLogin=true" in output
    assert f"{UPLOADS}：HTTP 200，code=0" in output
    assert "读到 0 条" in output
    assert all(secret not in output for secret in (SESSDATA, "private-device", "private-csrf"))


@pytest.mark.parametrize("paths,status", [([NAV], 302), ([NAV], 412), ([NAV, UPLOADS], 412)])
async def test_block_or_redirect_never_leads_to_another_request(paths, status, capsys):
    requests = []

    def handle(request):
        requests.append(request.url.path)
        if len(paths) == 2 and request.url.path == NAV:
            return httpx.Response(200, json={"code": 0, "data": {"wbi_img": KEYS}})
        return httpx.Response(status, headers={"Location": "https://elsewhere.example/"}, text=FULL)

    assert await probe("2", FULL, full_session=True, transport=httpx.MockTransport(handle)) == 1
    assert requests == paths
    output = capsys.readouterr().out
    assert f"{paths[-1]}：HTTP {status}" in output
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


def collect(monkeypatch, values, *, with_buvid3=False, check_only=False):
    values = iter(values)
    monkeypatch.setitem(read_input.__globals__, "getpass", lambda _: next(values))
    return read_input(SimpleNamespace(
        uid="2", full_session=False, with_buvid3=with_buvid3, check_only=check_only,
    ))


@pytest.mark.parametrize("value,error", [
    ("", "没有收到字符"),
    (SESSDATA + "\x1b", "U+001B"),
    (" " + SESSDATA, "U+0020"),
    (SESSDATA + "\t", "U+0009"),
    (SESSDATA + "\u200b", "U+200B"),
    (SESSDATA + "\n", "U+000A"),
])
def test_hidden_paste_feedback_identifies_invalid_input_without_showing_value(value, error, monkeypatch, capsys):
    with pytest.raises(ValueError, match=re.escape(error)) as exc:
        collect(monkeypatch, [value])
    assert SESSDATA not in str(exc.value) + capsys.readouterr().out


@pytest.mark.parametrize("answers,check_only,confirmed", [
    ([], True, False), ([""], False, False), (["RUN"], False, True),
])
def test_hidden_inputs_require_explicit_confirmation(answers, check_only, confirmed, monkeypatch, capsys):
    device = "private-device"
    result = collect(monkeypatch, [SESSDATA, device, *answers], with_buvid3=True, check_only=check_only)
    assert result == ((SESSDATA, device) if confirmed else None)
    feedback = capsys.readouterr().out
    assert f"SESSDATA：收到 {len(SESSDATA)} 个字符" in feedback
    assert f"buvid3：收到 {len(device)} 个字符" in feedback
    assert SESSDATA not in feedback and device not in feedback
