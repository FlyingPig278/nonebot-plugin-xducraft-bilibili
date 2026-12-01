from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Callable, Iterable
from pathlib import Path
from time import monotonic

import httpx
from nonebot import logger
from nonebot.adapters.onebot.v11 import Bot, MessageSegment
from nonebot.exception import AdapterException

from .card import render_card
from .models import Video
from .source import BilibiliSource, SourceError
from .state import State, Subscription

POLL_SECONDS = 180
BLOCKED_SECONDS = 900
BOT_TIMEOUT = 15


class Poller:
    def __init__(self) -> None:
        self.backoff_until = 0.0
        self._sessdata = ""

    async def tick(
        self,
        path: Path,
        active: dict[Subscription, str],
        generation: Callable[[Subscription], str | None],
        bots: Iterable[Bot],
        client: httpx.AsyncClient,
        sessdata: str,
        *,
        buvid3: str = "",
        cookie_header: str = "",
    ) -> None:
        if self._sessdata != sessdata:
            self._sessdata = sessdata
            if not cookie_header:
                self.backoff_until = 0.0
        source = BilibiliSource(client, sessdata, buvid3=buvid3, cookie_header=cookie_header)
        with State(path) as state:
            state.align(active)
            by_uid: dict[str, list[Subscription]] = defaultdict(list)
            for key in active:
                by_uid[key[1]].append(key)
            if monotonic() >= self.backoff_until:
                for uid, keys in by_uid.items():
                    if not any(generation(key) == active[key] for key in keys):
                        continue
                    try:
                        videos = await source.recent(uid)
                    except SourceError as exc:
                        logger.warning(f"[B 站订阅] UID {uid} 查询失败：{exc}")
                        if exc.backoff:
                            self.backoff_until = monotonic() + BLOCKED_SECONDS
                            break
                        continue
                    for key in keys:
                        if generation(key) == active[key]:
                            state.observe(key, active[key], videos)
            await self._deliver(state, active, generation, bots, client, source)

    async def _deliver(self, state, active, generation, bots, client, source):
        messages = {}
        group_bots = None
        for delivery in state.pending():
            group_id, uid, video = delivery.group_id, delivery.uid, delivery.video
            key = group_id, uid
            if key not in active or generation(key) != active[key]:
                continue
            if group_bots is None:
                group_bots = await _group_bots(bots)
            bot = group_bots.get(group_id)
            if bot is None:
                continue
            if video.bvid not in messages:
                messages[video.bvid] = await self._message(client, source, video)
            if generation(key) != active[key]:
                continue
            try:
                await asyncio.wait_for(
                    bot.send_group_msg(group_id=group_id, message=messages[video.bvid]), BOT_TIMEOUT,
                )
            except (AdapterException, asyncio.TimeoutError) as exc:
                logger.warning(f"[B 站订阅] QQ 群 {group_id} 发送 {video.bvid} 失败"
                               f"，第 {delivery.attempts + 1} 次：{type(exc).__name__}")
                state.finish_attempt(delivery, sent=False)
            else:
                state.finish_attempt(delivery, sent=True)

    async def _message(self, client: httpx.AsyncClient, source: BilibiliSource, video: Video):
        updated = video
        if monotonic() >= self.backoff_until:
            try:
                updated = await source.enrich(video)
            except SourceError as exc:
                if exc.backoff:
                    self.backoff_until = monotonic() + BLOCKED_SECONDS
        try:
            png = await render_card(client, updated)
        except Exception as exc:
            logger.warning(f"[B 站订阅] {video.bvid} 卡片渲染失败，改发文字：{type(exc).__name__}")
            return MessageSegment.text(f"{video.author} 投稿了新视频：{video.title}\n{video.url}")
        return MessageSegment.image(png) + MessageSegment.text(f"\n{video.url}")


async def _group_bots(bots: Iterable[Bot]) -> dict[int, Bot]:
    result = {}
    for bot in bots:
        try:
            groups = await asyncio.wait_for(bot.get_group_list(), BOT_TIMEOUT)
        except (AdapterException, asyncio.TimeoutError) as exc:
            logger.warning(f"[B 站订阅] QQ {bot.self_id} 获取群列表失败：{type(exc).__name__}")
            continue
        for group in groups:
            result.setdefault(int(group["group_id"]), bot)
    return result

