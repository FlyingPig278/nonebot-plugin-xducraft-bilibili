import sqlite3
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from nonebot.adapters.onebot.v11.exception import ActionFailed


@pytest.fixture
def plugin():
    import xducraft_bilibili
    return xducraft_bilibili


async def test_discovery_scope_defaults_and_group_validation(plugin):
    from nonebot import get_loaded_plugins
    from xducraft_bot.shared.configuration import (
        ConfigurationError, discover_configurations, get_config, set_plugin_enabled, update_config,
    )

    registered, declaration = discover_configurations(get_loaded_plugins())["bilibili"]
    assert registered.metadata.name == "B 站订阅"
    assert set(declaration.resources["group"].json_schema()["properties"]) == {"uids"}
    with pytest.raises(ConfigurationError):
        await update_config("bilibili", {"set": {"uids": ["946974"]}})
    assert not plugin._generation((50, "946974"))
    set_plugin_enabled("bilibili", True, 50)
    for invalid in [["0"], ["1", "1"], [str(i) for i in range(1, 12)]]:
        with pytest.raises(ConfigurationError):
            await update_config("bilibili", {"uids": invalid}, "group", 50)
    await update_config("bilibili", {"uids": ["946974"]}, "group", 50)
    assert get_config("bilibili", "group", 51).uids == []
    assert plugin._generation((50, "946974")) is None
    set_plugin_enabled("bilibili", True)
    token = plugin._generation((50, "946974"))
    assert token is not None
    set_plugin_enabled("bilibili", False)
    assert plugin._generation((50, "946974")) is None
    set_plugin_enabled("bilibili", True)
    assert plugin._generation((50, "946974")) != token
    assert get_config("bilibili", "group", 50).uids == ["946974"]
    for invalid in ("SESSDATA=token", "token; autre=x", "非凭据"):
        with pytest.raises(ConfigurationError):
            await update_config("bilibili", {"set": {"sessdata": invalid}})
    await update_config("bilibili", {"set": {"sessdata": "example%2Ctest-token"}})
    properties = declaration.resources["global"].json_schema()["properties"]
    assert properties["sessdata"]["writeOnly"] is True
    assert get_config("bilibili").sessdata.get_secret_value() == "example%2Ctest-token"
    assert not get_config("bilibili").buvid3.get_secret_value()
    for invalid in ("buvid3=device", "device; SESSDATA=other", "embedded\nnewline"):
        with pytest.raises(ConfigurationError):
            await update_config("bilibili", {"set": {"buvid3": invalid}})
    assert properties["buvid3"]["writeOnly"] is True
    assert properties["cookie_header"]["writeOnly"] is True
    for invalid in (
        "Cookie: SESSDATA=token", "buvid3=device", "SESSDATA=", "SESSDATA=a; SESSDATA=b",
        "SESSDATA=token\r\n", "SESSDATA=has space", "SESSDATA=非凭据", "SESSDATA=" + "x" * 16384,
    ):
        with pytest.raises(ConfigurationError):
            await update_config("bilibili", {"set": {"cookie_header": invalid}})


async def test_scheduled_requests_apply_cookie_precedence_and_restore_fallback(plugin, monkeypatch):
    from nonebot.adapters.onebot.v11 import Bot
    from xducraft_bot.shared.configuration import set_plugin_enabled, update_config

    monkeypatch.setattr(plugin, "get_bots", lambda: {"77": Mock(spec=Bot)})
    monkeypatch.setattr(plugin, "_poller", plugin.Poller())
    set_plugin_enabled("bilibili", True)
    set_plugin_enabled("bilibili", True, 50)
    await update_config("bilibili", {"uids": ["2"]}, "group", 50)
    await update_config("bilibili", {"set": {"sessdata": "example%2Ctest-token"}})
    received = []

    def handle(request):
        received.append((request.url.path, request.headers["cookie"]))
        if request.url.path == "/x/web-interface/nav":
            keys = {
                "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
                "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
            }
            return httpx.Response(200, json={"code": 0, "data": {"wbi_img": keys}})
        assert request.url.path == "/x/space/wbi/arc/search"
        return httpx.Response(200, json={"code": 0, "data": {"list": {"vlist": []}}})

    monkeypatch.setattr(plugin, "httpx", Mock(AsyncClient=lambda **kw: httpx.AsyncClient(
        transport=httpx.MockTransport(handle), **kw,
    )))
    await plugin.check_videos()
    await update_config("bilibili", {"set": {"buvid3": "  example-device  "}})
    await plugin.check_videos()
    legacy = "SESSDATA=example%2Ctest-token; buvid3=example-device"
    complete = "buvid3=other-device; SESSDATA=other%2Ctoken; DedeUserID=42"
    await update_config("bilibili", {"set": {"cookie_header": f"  {complete} "}})
    await plugin.check_videos()
    await update_config("bilibili", {"unset": ["cookie_header"]})
    await plugin.check_videos()
    await update_config("bilibili", {"unset": ["buvid3"]})
    await plugin.check_videos()
    base = "SESSDATA=example%2Ctest-token"
    assert received == [
        (path, cookie)
        for cookie in (base, legacy, complete, legacy, base)
        for path in ("/x/web-interface/nav", "/x/space/wbi/arc/search")
    ]


@pytest.fixture
def rig(plugin, tmp_path, monkeypatch):
    from xducraft_bilibili import polling
    from xducraft_bilibili.models import Video

    active = {}
    path = tmp_path / "delivery.sqlite3"
    source = AsyncMock()
    source.enrich.side_effect = lambda video: video
    monkeypatch.setattr(polling, "BilibiliSource", lambda *_, **__: source)
    card = AsyncMock(return_value=b"rendered PNG")
    monkeypatch.setattr(polling, "render_card", card)
    bot = AsyncMock()
    bot.get_group_list.return_value = [{"group_id": 50}, {"group_id": 51}, {"group_id": 52}]

    def video(last, date):
        return Video("BV1xx411c7M" + last, f"标题 {last}", date, "", 120, "作者")

    async def tick(*, poller=None, bots=None, sessdata="", buvid3="", cookie_header=""):
        async with httpx.AsyncClient() as client:
            await (poller or polling.Poller()).tick(
                path, dict(active), active.get, [bot] if bots is None else bots, client, sessdata,
                buvid3=buvid3, cookie_header=cookie_header,
            )

    return active, source, card, bot, video, tick, path


async def test_baseline_order_overlap_and_retry_after_restart(rig):
    active, source, card, bot, video, tick, _ = rig
    uid = "946974"
    old, second, third = video("A", 100), video("B", 101), video("C", 101)
    active[50, uid] = active[51, uid] = "on"
    source.recent.return_value = [old]
    await tick()
    source.recent.assert_awaited_once_with(uid)
    bot.send_group_msg.assert_not_called()

    active[52, uid] = "on"
    failed = True
    sent = []

    async def send(group_id, message):
        nonlocal failed
        assert message[0].type == "image"
        sent.append((group_id, message[1].data["text"].split("/")[-1]))
        if group_id == 51 and failed:
            failed = False
            raise ActionFailed(retcode=100)

    bot.send_group_msg.side_effect = send
    source.recent.return_value = [third, old, second]
    await tick()
    assert sent == [(50, second.bvid), (51, second.bvid), (50, third.bvid), (51, third.bvid)]
    assert card.await_count == 2
    await tick()
    await tick()
    assert sent[4:] == [(51, second.bvid)]


async def test_inflight_disable_and_resume_does_not_send(rig):
    active, source, card, bot, video, tick, _ = rig
    key = 50, "946974"
    active[key] = "on"
    source.recent.return_value = []
    await tick()
    source.recent.return_value = [video("A", 100)]

    async def disable_during_render(*_):
        del active[key]
        return b"card"

    card.side_effect = disable_during_render
    await tick()
    bot.send_group_msg.assert_not_called()
    active[key] = "resumed"
    await tick()
    bot.send_group_msg.assert_not_called()


async def test_bad_source_keeps_baseline_and_terminal_failure_is_not_retried(rig):
    from xducraft_bilibili.source import SourceError

    active, source, card, bot, video, tick, path = rig
    active[50, "946974"] = "on"
    source.recent.side_effect = SourceError("query failed")
    await tick()
    source.recent.side_effect = None
    source.recent.return_value = [video("A", 100)]
    await tick()
    bot.send_group_msg.assert_not_called()
    source.recent.return_value = [video("B", 101)]
    card.side_effect = ValueError("bad image")
    bot.send_group_msg.side_effect = ActionFailed(retcode=100)
    await tick(bots=[])
    for _ in range(4):
        await tick()
    assert bot.send_group_msg.await_count == 3
    assert bot.send_group_msg.await_args.kwargs["message"].type == "text"
    with sqlite3.connect(path) as conn:
        attempts, payload = conn.execute("SELECT attempts,payload FROM delivery WHERE bvid LIKE '%B'").fetchone()
        assert (attempts, payload) == (3, None)


async def test_same_collaboration_is_delivered_once_per_group(rig):
    active, source, _, bot, video, tick, _ = rig
    active[50, "946974"] = active[50, "2"] = "on"
    source.recent.return_value = []
    await tick()
    source.recent.return_value = [video("A", 100)]
    await tick()
    await tick()
    assert bot.send_group_msg.await_count == 1


async def test_rate_limit_skips_other_uids_until_credential_changes(rig):
    from xducraft_bilibili.polling import Poller
    from xducraft_bilibili.source import SourceError

    active, source, _, _, _, tick, _ = rig
    active[50, "2"] = active[50, "946974"] = "on"
    source.recent.side_effect = SourceError("rate limited", backoff=True)
    poller = Poller()
    await tick(poller=poller)
    await tick(poller=poller, buvid3="new-device")
    await tick(poller=poller, cookie_header="SESSDATA=another-session")
    await tick(poller=poller, sessdata="other-fallback", cookie_header="SESSDATA=another-session")
    source.recent.assert_awaited_once_with("2")
    source.recent.side_effect = None
    source.recent.return_value = []
    await tick(poller=poller, sessdata="new-token")
    assert [call.args for call in source.recent.await_args_list] == [("2",), ("2",), ("946974",)]
