import time
from types import SimpleNamespace

import httpx
import pytest

from xducraft_bilibili import source as source_module
from xducraft_bilibili.models import Video
from xducraft_bilibili.source import BilibiliSource, SourceError


_NAV = "/x/web-interface/nav"
_UPLOADS = "/x/space/wbi/arc/search"
_VIEW = "/x/web-interface/view"
_KEYS = {
    "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
    "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
}
_UPLOAD = {
    "bvid": "BV18t411q7zz",
    "title": "新投稿",
    "created": 1544469671,
    "pic": "//i2.hdslb.com/bfs/archive/cover.jpg",
    "length": "1:02:03",
    "author": "UP 主",
    "description": "列表简介",
}
_VIDEO = Video(
    bvid="BV18t411q7zz",
    title="新投稿",
    published_at=1544469671,
    cover="https://i2.hdslb.com/bfs/archive/cover.jpg",
    duration=3723,
    author="UP 主",
    description="列表简介",
)


def _nav() -> httpx.Response:
    return httpx.Response(200, json={"code": -101, "data": {"wbi_img": _KEYS}})


def _uploads(rows) -> httpx.Response:
    return httpx.Response(200, json={"code": 0, "data": {"list": {"vlist": rows}}})


def _transport(uploads: httpx.Response) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == _NAV:
            return _nav()
        assert request.url.path == _UPLOADS
        return uploads

    return httpx.MockTransport(handle)


@pytest.mark.asyncio
async def test_recent_accepts_guest_navigation_keys_and_parses_signed_uploads(monkeypatch):
    monkeypatch.setattr(
        source_module, "time", SimpleNamespace(time=lambda: 1702204169, monotonic=time.monotonic)
    )

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == _NAV:
            return _nav()
        assert request.method == "GET"
        assert request.url.path == _UPLOADS
        assert request.headers["referer"] == "https://space.bilibili.com/2/"
        params = request.url.params
        assert dict(params) == {
            "mid": "2",
            "order": "pubdate",
            "pn": "1",
            "ps": "30",
            "wts": "1702204169",
            # Calculated with the WBI documentation's example keys and fixed timestamp.
            "w_rid": "dae46e53edc238ce9b88f6daeb0885a5",
        }
        return _uploads([_UPLOAD, {**_UPLOAD, "bvid": "BV1pK4y1K7vA", "is_self_view": True}])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        assert await BilibiliSource(client).recent("2") == [_VIDEO]


@pytest.mark.asyncio
async def test_recent_accepts_an_explicit_empty_upload_list():
    async with httpx.AsyncClient(transport=_transport(_uploads([]))) as client:
        assert await BilibiliSource(client).recent("2") == []


@pytest.mark.asyncio
async def test_missing_cover_and_duration_do_not_hide_upload():
    row = {**_UPLOAD, "pic": "", "length": ""}
    async with httpx.AsyncClient(transport=_transport(_uploads([row]))) as client:
        [video] = await BilibiliSource(client).recent("2")
    assert (video.bvid, video.cover, video.duration) == (_VIDEO.bvid, "", 0)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>not JSON</html>"),
        httpx.Response(200, json={"code": 0, "data": {"list": {}}}),
        _uploads(None),
        _uploads({}),
        _uploads([_UPLOAD, {**_UPLOAD, "length": "1:70"}]),
        _uploads([{**_UPLOAD, "created": True}]),
        _uploads([{**_UPLOAD, "bvid": "av123"}]),
    ],
    ids=["html", "missing", "null", "not-list", "partial", "bad-date", "bad-id"],
)
@pytest.mark.asyncio
async def test_recent_rejects_malformed_payload_instead_of_reporting_no_uploads(response):
    async with httpx.AsyncClient(transport=_transport(response)) as client:
        with pytest.raises(SourceError) as error:
            await BilibiliSource(client).recent("2")
    assert error.value.backoff is False


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(412, text="blocked"),
        httpx.Response(429),
        httpx.Response(200, json={"code": -352, "data": None}),
        httpx.Response(200, json={"code": -509}),
        httpx.Response(200, json={"code": 0, "data": {"v_voucher": "challenge"}}),
        httpx.Response(200, json={"code": 0, "data": {"is_risk": True, "list": {"vlist": []}}}),
    ],
    ids=["http-block", "http-rate-limit", "api-block", "api-rate-limit", "voucher", "risk"],
)
@pytest.mark.asyncio
async def test_recent_exposes_upstream_backoff(response):
    async with httpx.AsyncClient(transport=_transport(response)) as client:
        with pytest.raises(SourceError, match=_UPLOADS) as error:
            await BilibiliSource(client).recent("2")
    assert error.value.backoff is True


async def test_navigation_block_reports_its_endpoint_and_stops():
    def handle(request):
        assert request.url.path == _NAV
        return httpx.Response(412)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(SourceError, match=f"{_NAV}: .*HTTP 412") as error:
            await BilibiliSource(client).recent("2")
    assert error.value.backoff


@pytest.mark.parametrize("buvid3,cookie_header,expected", [
    ("", "", "SESSDATA=explicit%2Ccredential"),
    ("example-device", "", "SESSDATA=explicit%2Ccredential; buvid3=example-device"),
    ("example-device", "SESSDATA=full%2Ccookie; other=1", "SESSDATA=full%2Ccookie; other=1"),
])
@pytest.mark.asyncio
async def test_credentials_are_not_forwarded_on_redirect(buvid3, cookie_header, expected):
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.bilibili.com"
        assert request.method == "GET"
        assert request.headers["cookie"] == expected
        if request.url.path == _NAV:
            return _nav()
        assert request.url.path == _UPLOADS
        return httpx.Response(302, headers={"location": "https://elsewhere.example/"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle), follow_redirects=True) as client:
        with pytest.raises(SourceError, match="HTTP 302"):
            await BilibiliSource(client, "explicit%2Ccredential", buvid3=buvid3, cookie_header=cookie_header).recent("2")


@pytest.mark.asyncio
async def test_render_enrichment_uses_matching_owner_and_preserves_upload_identity():
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == _VIEW
        assert request.url.params["bvid"] == _VIDEO.bvid
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "bvid": _VIDEO.bvid,
                    "desc": "完整简介",
                    "owner": {"mid": 2, "name": _VIDEO.author, "face": "http://i0.hdslb.com/face.jpg"},
                    "staff": [
                        {"mid": 3, "official": {"role": 3}, "vip": {"status": 0}},
                        {"mid": 2, "official": {"role": 7}, "vip": {"status": 1}},
                    ],
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        actual = await BilibiliSource(client).enrich(_VIDEO)
    assert actual == Video(
        bvid=_VIDEO.bvid,
        title=_VIDEO.title,
        published_at=_VIDEO.published_at,
        cover=_VIDEO.cover,
        duration=_VIDEO.duration,
        author=_VIDEO.author,
        avatar="https://i0.hdslb.com/face.jpg",
        description="完整简介",
        official=0,
        vip=True,
    )


@pytest.mark.asyncio
async def test_render_enrichment_falls_back_on_transport_failure_without_retry():
    calls = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("simulated timeout", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        assert await BilibiliSource(client).enrich(_VIDEO) is _VIDEO
    assert calls == 1


@pytest.mark.asyncio
async def test_render_enrichment_exposes_block_for_poller_cooldown():
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(429))) as client:
        with pytest.raises(SourceError) as error:
            await BilibiliSource(client).enrich(_VIDEO)
    assert error.value.backoff is True
