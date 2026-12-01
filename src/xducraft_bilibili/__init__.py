import json
from pathlib import Path

import httpx
from nonebot import get_bots, require
from nonebot.adapters.onebot.v11 import Bot
from nonebot.plugin import PluginMetadata

require("xducraft_config")
require("nonebot_plugin_apscheduler")

from nonebot_plugin_apscheduler import scheduler
from platformdirs import user_data_path
from xducraft_bot.shared.configuration import PROTOCOL_KEY, get_config, is_plugin_enabled, plugin_control
from xducraft_bot.shared.data_paths import plugin_data_dir

from .configuration import DECLARATION, PLUGIN_ID, PLUGIN_NAME, SubscriptionConfig
from .polling import POLL_SECONDS, Poller
from .state import Subscription

__plugin_meta__ = PluginMetadata(
    name=PLUGIN_NAME,
    description="订阅 UP 主的新视频，发送卡片和视频链接",
    usage="在管理面板的群聊页面启用插件，填写要订阅的 UP 主 UID。",
    config=SubscriptionConfig,
    supported_adapters={"~onebot.v11"},
    extra={PROTOCOL_KEY: DECLARATION},
)

_poller = Poller()


def _group_subscription(group_id: int):
    control = plugin_control(PLUGIN_ID, group_id)
    if not control["effective"]:
        return (), None
    config = get_config(PLUGIN_ID, "group", group_id)
    return config.uids, json.dumps(control["raw"], separators=(",", ":"))


def _generation(key: Subscription):
    group_id, uid = key
    uids, generation = _group_subscription(group_id)
    return generation if uid in uids else None


def _state_path() -> Path:
    fallback = user_data_path("xducraft", appauthor=False) / "plugins" / PLUGIN_ID
    return plugin_data_dir(PLUGIN_ID, fallback) / "delivery.sqlite3"


@scheduler.scheduled_job("interval", seconds=POLL_SECONDS, id="xducraft_bilibili", max_instances=1, coalesce=True)
async def check_videos():
    if not is_plugin_enabled(PLUGIN_ID):
        return
    bots = [bot for bot in get_bots().values() if isinstance(bot, Bot)]
    if not bots:
        return
    active = {}
    for group_id in DECLARATION.list_groups():
        uids, generation = _group_subscription(group_id)
        for uid in uids:
            active[group_id, uid] = generation
    path = _state_path()
    if not active and not path.exists():
        return
    config = get_config(PLUGIN_ID)
    async with httpx.AsyncClient(timeout=10.0) as client:
        await _poller.tick(
            path, active, _generation, bots, client, config.sessdata.get_secret_value(),
            buvid3=config.buvid3.get_secret_value(),
            cookie_header=config.cookie_header.get_secret_value(),
        )
