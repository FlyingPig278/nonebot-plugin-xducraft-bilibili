from __future__ import annotations

import asyncio
from dataclasses import replace
from hashlib import md5
from itertools import islice
import re
import time
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import httpx

from .models import Video


_API = "https://api.bilibili.com"
_HOME = "https://www.bilibili.com/"
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_TIMEOUT = 8.0
_PAGE_SIZE = 30
_KEY_TTL = 3600
_BLOCK_HTTP = {401, 403, 412, 429}
_BLOCK_API = {-101, -352, -403, -412, -429, -509}
_BVID = re.compile(r"BV[a-zA-Z0-9]{10}")
_KEY = re.compile(r"[a-zA-Z0-9]{32}")
_DURATION = re.compile(r"(?:[0-9]{1,6}|[0-9]{1,6}:[0-5][0-9]):[0-5][0-9]")
_OFFICIAL_ROLES = {1: 0, 2: 0, 3: 1, 4: 1, 5: 1, 6: 1, 7: 0, 9: 0}

# WBI uses the first 32 indices of its documented navigation-key permutation.
_MIXIN_INDICES = (
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
)
_WBI_FILTER = str.maketrans("", "", "!'()*")


class SourceError(Exception):
    def __init__(self, message: str, *, backoff: bool = False) -> None:
        super().__init__(message)
        self.backoff = backoff


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SourceError("Malformed Bilibili API response")
    return value


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _image(value: Any) -> str:
    url = _text(value)
    if url.startswith("//"):
        url = f"https:{url}"
    elif url.startswith("http://"):
        url = f"https://{url[7:]}"
    try:
        parts = urlsplit(url)
        if parts.scheme == "https" and parts.hostname and parts.username is None:
            return url
    except ValueError:
        pass
    return ""


def _sign(params: dict[str, str], mixin: str) -> str:
    params["wts"] = str(int(time.time()))
    query = urlencode(
        sorted((key, value.translate(_WBI_FILTER)) for key, value in params.items()),
        quote_via=quote,
    )
    signature = md5(f"{query}{mixin}".encode(), usedforsecurity=False).hexdigest()
    return f"{query}&w_rid={signature}"


def _parse_video(row: dict[str, Any]) -> Video:
    bvid = _text(row.get("bvid"))
    title = _text(row.get("title"))
    cover = _image(row.get("pic"))
    published_at = row.get("created")
    author = _text(row.get("author"))
    length = _text(row.get("length"))
    if (
        not _BVID.fullmatch(bvid)
        or not title.strip()
        or type(published_at) is not int
        or published_at <= 0
        or not author.strip()
        or (length and not _DURATION.fullmatch(length))
    ):
        raise SourceError("Malformed video in Bilibili uploads")
    duration = 0
    for part in length.split(":") if length else ():
        duration = duration * 60 + int(part)
    return Video(
        bvid=bvid,
        title=title,
        published_at=published_at,
        cover=cover,
        duration=duration,
        author=author,
        description=_text(row.get("description")),
    )


class BilibiliSource:
    def __init__(
        self, client: httpx.AsyncClient, sessdata: str = "", *, buvid3: str = "", cookie_header: str = "",
    ) -> None:
        self._client = client
        self._headers = {
            "User-Agent": _USER_AGENT,
            "Accept": "application/json",
        }
        if cookie_header:
            self._headers["Cookie"] = cookie_header
        elif sessdata:
            cookie = f"SESSDATA={sessdata}"
            if buvid3:
                cookie += f"; buvid3={buvid3}"
            self._headers["Cookie"] = cookie
        self._mixin = ""
        self._key_expires = 0.0

    async def _get(
        self, path: str, *, referer: str = _HOME, allow_guest: bool = False
    ) -> dict[str, Any]:
        endpoint = path.partition("?")[0]
        try:
            response = await asyncio.wait_for(
                self._client.get(
                    f"{_API}{path}",
                    headers={**self._headers, "Referer": referer},
                    follow_redirects=False,
                    timeout=_TIMEOUT,
                ),
                timeout=_TIMEOUT,
            )
        except (asyncio.TimeoutError, httpx.RequestError):
            raise SourceError(f"{endpoint}: Bilibili API request failed") from None
        if not response.is_success:
            raise SourceError(
                f"{endpoint}: Bilibili API returned HTTP {response.status_code}",
                backoff=response.status_code in _BLOCK_HTTP,
            )
        try:
            envelope = _object(response.json())
        except ValueError:
            raise SourceError(f"{endpoint}: Bilibili API did not return JSON") from None
        code = envelope.get("code")
        if type(code) is not int:
            raise SourceError(f"{endpoint}: Bilibili API response has no valid status code")
        if code != 0 and not (allow_guest and code == -101):
            raise SourceError(f"{endpoint}: Bilibili API returned code {code}", backoff=code in _BLOCK_API)
        data = _object(envelope.get("data"))
        if data.get("v_voucher") or data.get("is_risk") is True:
            raise SourceError(f"{endpoint}: Bilibili API requires verification", backoff=True)
        return data

    async def _navigation_key(self) -> str:
        if time.monotonic() < self._key_expires:
            return self._mixin
        data = await self._get("/x/web-interface/nav", allow_guest=True)
        images = _object(data.get("wbi_img"))
        keys = []
        for field in ("img_url", "sub_url"):
            filename = _text(images.get(field)).rsplit("/", 1)[-1]
            key, _, suffix = filename.partition(".")
            if not suffix or not _KEY.fullmatch(key):
                raise SourceError("Bilibili API returned an invalid WBI navigation key")
            keys.append(key)
        raw = "".join(keys)
        self._mixin = "".join(raw[index] for index in _MIXIN_INDICES)
        self._key_expires = time.monotonic() + _KEY_TTL
        return self._mixin

    async def recent(self, uid: str) -> list[Video]:
        if not (uid.isascii() and uid.isdecimal() and uid.strip("0")):
            raise SourceError("Invalid Bilibili UID")
        mixin = await self._navigation_key()
        query = _sign({"mid": uid, "order": "pubdate", "pn": "1", "ps": str(_PAGE_SIZE)}, mixin)
        try:
            data = await self._get(
                f"/x/space/wbi/arc/search?{query}", referer=f"https://space.bilibili.com/{uid}/"
            )
        except SourceError as exc:
            if exc.backoff:
                self._key_expires = 0.0
            raise
        rows = _object(data.get("list")).get("vlist")
        if not isinstance(rows, list):
            raise SourceError("Bilibili API response has no uploads list")
        videos = []
        for value in islice(rows, _PAGE_SIZE):
            row = _object(value)
            if row.get("is_self_view") is not True:
                videos.append(_parse_video(row))
        return videos

    async def enrich(self, video: Video) -> Video:
        if video.avatar:
            return video
        try:
            data = await self._get(f"/x/web-interface/view?{urlencode({'bvid': video.bvid})}")
            if data.get("bvid") != video.bvid:
                return video
            owner = _object(data.get("owner"))
        except SourceError as exc:
            if exc.backoff:
                raise
            return video
        avatar = _image(owner.get("face"))
        cover = video.cover or _image(data.get("pic"))
        description = _text(data.get("desc")) or video.description
        source_duration = data.get("duration")
        duration = video.duration
        if not duration and type(source_duration) is int and source_duration > 0:
            duration = source_duration
        official = video.official
        vip = video.vip
        staff = data.get("staff")
        if isinstance(staff, list) and type(owner.get("mid")) is int:
            for member in staff:
                if not isinstance(member, dict) or member.get("mid") != owner["mid"]:
                    continue
                verification = member.get("official")
                if isinstance(verification, dict):
                    role = verification.get("role")
                    if type(role) is int:
                        official = _OFFICIAL_ROLES.get(role, -1)
                membership = member.get("vip")
                if isinstance(membership, dict) and type(membership.get("status")) is int:
                    vip = membership["status"] == 1
                break
        return replace(video, avatar=avatar, cover=cover, description=description,
                       duration=duration, official=official, vip=vip)
