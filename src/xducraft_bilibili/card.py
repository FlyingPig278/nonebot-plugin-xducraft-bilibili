# SPDX-License-Identifier: AGPL-3.0-only
# Adapted from StarBot by Starlwr and Little-UNIkeEN-Bot (Copyright 2022 UNIkeEN).
# See resources/NOTICE.txt for attribution and the original source revisions.
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Optional

import httpx
from PIL import Image, ImageDraw, ImageFont

from .models import Video

_RESOURCES = Path(__file__).with_name("resources")
_WIDTH = 740
_TEXT_MARGIN = 25
_IMAGE_MARGIN = 10
_COVER_WIDTH = _WIDTH - 2 * _IMAGE_MARGIN
_HEADER_HEIGHT = 200
_LINE_HEIGHT = 40
_ROW_SPACE = 10
_BACKGROUND_RADIUS = 35
_BLACK = (0, 0, 0)
_WHITE = (255, 255, 255)
_GRAY = (169, 169, 169)
_PINK = (251, 114, 153)
_CHINA_TIME = timezone(timedelta(hours=8))
_MAX_IMAGE_BYTES = 5 * 1024 * 1024
_MAX_IMAGE_PIXELS = 12_000_000
_MAX_IMAGE_SIDE = 4096
_IMAGE_FORMATS = ("JPEG", "PNG", "WEBP", "GIF")
_CDN_DOMAINS = ("hdslb.com", "biliimg.com")


def _cdn_url(raw: str, cover: bool) -> Optional[httpx.URL]:
    if not raw or len(raw) > 2048:
        return None
    try:
        url = httpx.URL(f"https:{raw}" if raw.startswith("//") else raw)
        if (
            url.scheme != "https"
            or not any(url.host == domain or url.host.endswith("." + domain) for domain in _CDN_DOMAINS)
            or url.userinfo
            or url.port not in (None, 443)
        ):
            return None
        if cover:
            path, separator, query = url.raw_path.partition(b"?")
            if b"@" not in path.rsplit(b"/", 1)[-1]:
                url = url.copy_with(raw_path=path + b"@480w.webp" + separator + query)
        return url
    except httpx.InvalidURL:
        return None


async def _read_image(client: httpx.AsyncClient, url: httpx.URL) -> Optional[bytes]:
    request = client.build_request("GET", url, headers={"Accept-Encoding": "identity"})
    # The same client may also be used for authenticated Bilibili API calls.
    request.headers.pop("Authorization", None)
    request.headers.pop("Cookie", None)
    response = await client.send(request, auth=None, follow_redirects=False, stream=True)
    try:
        response.raise_for_status()
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            return None
        length = response.headers.get("content-length", "")
        if length.isascii() and length.isdecimal() and int(length) > _MAX_IMAGE_BYTES:
            return None
        with BytesIO() as data:
            async for chunk in response.aiter_bytes():
                if data.tell() + len(chunk) > _MAX_IMAGE_BYTES:
                    return None
                data.write(chunk)
            return data.getvalue()
    finally:
        await response.aclose()


async def _download(client: httpx.AsyncClient, raw: str, *, cover: bool = False) -> Optional[bytes]:
    url = _cdn_url(raw, cover)
    if url is None:
        return None
    try:
        return await asyncio.wait_for(_read_image(client, url), timeout=10)
    except (httpx.HTTPError, asyncio.TimeoutError, ValueError):
        return None


def _decode(data: Optional[bytes], size: Optional[tuple[int, int]] = None) -> Optional[Image.Image]:
    if not data:
        return None
    try:
        with BytesIO(data) as buffer, Image.open(buffer, formats=_IMAGE_FORMATS) as source:
            width, height = source.size
            if max(width, height) > _MAX_IMAGE_SIDE or width * height > _MAX_IMAGE_PIXELS:
                return None
            if size is None:
                # The original uses two margins for the width, but four in the aspect calculation.
                cover_height = int((_WIDTH - 4 * _IMAGE_MARGIN) / (width / height))
                if not 1 <= cover_height <= 1440:
                    return None
                size = (_COVER_WIDTH, cover_height)
            resized = source.resize(size, Image.Resampling.LANCZOS)
            if resized.mode == "RGBA":
                return resized
            with resized:
                return resized.convert("RGBA")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        return None


def _cutout(image: Image.Image, radius: Optional[int] = None) -> None:
    with Image.new("L", image.size) as mask:
        draw = ImageDraw.Draw(mask)
        box = (0, 0, image.width, image.height)
        if radius is None:
            draw.ellipse(box, fill=255)
        else:
            draw.rounded_rectangle(box, radius, fill=255)
        image.putalpha(mask)


_Glyph = tuple[int, str, bool]


@lru_cache(maxsize=1)
def _emoji_characters() -> frozenset[str]:
    return frozenset((_RESOURCES / "emoji-characters.txt").read_text(encoding="utf-8").strip())


def _text_rows(
    text: str, font: ImageFont.FreeTypeFont, margin: int, max_chars: int, max_lines: int
) -> list[list[_Glyph]]:
    if not text:
        return []
    truncated = len(text) > max_chars
    text = text[:max_chars].replace("\u200b", "").replace("\ufe0f", "").replace("\r\n", "\n")
    width = _WIDTH - 2 * margin
    rows: list[list[_Glyph]] = [[]]
    emoji_characters = _emoji_characters()
    x = 0
    for char in text:
        emoji = char in emoji_characters
        advance = 30 if emoji else font.getlength(char) if char != "\n" else 0
        if char == "\n" or x + advance > width:
            if len(rows) == max_lines:
                truncated = True
                break
            rows.append([])
            x = 0
        if char != "\n":
            rows[-1].append((x, char, emoji))
            x = int(x + advance)
    if truncated:
        ellipsis_width = font.getlength("…")
        while rows[-1] and x + ellipsis_width > width:
            x, _, _ = rows[-1].pop()
        rows[-1].append((x, "…", False))
    return rows


def _draw_rows(
    canvas: Image.Image, rows: list[list[_Glyph]], font: ImageFont.FreeTypeFont, margin: int, y: int
) -> None:
    if not rows:
        return
    width = _WIDTH - 2 * margin
    emoji_font = None
    with Image.new("RGBA", (width, _LINE_HEIGHT)) as line:
        draw = ImageDraw.Draw(line)
        for row in rows:
            if row:
                line.paste(0, (0, 0, width, _LINE_HEIGHT))
                for x, char, emoji in row:
                    if emoji:
                        if emoji_font is None:
                            emoji_font = ImageFont.truetype(_RESOURCES / "emoji.ttf", 109)
                        with Image.new("RGBA", (130, 130)) as bitmap:
                            ImageDraw.Draw(bitmap).text((0, 0), char, font=emoji_font, embedded_color=True)
                            with bitmap.resize((30, 30), Image.Resampling.LANCZOS) as glyph:
                                line.paste(glyph, (x, 0), glyph)
                    else:
                        draw.text((x, 0), char, _BLACK, font)
                canvas.paste(line, (margin, y), line)
            y += _LINE_HEIGHT + _ROW_SPACE


def _draw_header(
    canvas: Image.Image,
    video: Video,
    font: ImageFont.FreeTypeFont,
    tip_font: ImageFont.FreeTypeFont,
    face_data: Optional[bytes],
    pendant_data: Optional[bytes],
) -> None:
    face = _decode(face_data, (100, 100))
    if face is not None:
        with face:
            _cutout(face)
            canvas.paste(face, (50, 50), face)

    x = 175
    pendant = _decode(pendant_data, (170, 170))
    if pendant is not None:
        with pendant:
            canvas.paste(pendant, (15, 15), pendant)
        x += 15

    badge = {0: "personal.png", 1: "business.png"}.get(video.official)
    if badge is None and video.vip:
        badge = "vip.png"
    if badge:
        with Image.open(_RESOURCES / badge) as icon:
            canvas.paste(icon, (118, 118), icon)

    draw = ImageDraw.Draw(canvas)
    author = video.author[:96].replace("\n", " ").replace("\r", " ")
    draw.text((x, 60), author, _PINK if video.vip else _BLACK, font)
    published = datetime.fromtimestamp(video.published_at, _CHINA_TIME).strftime("%Y-%m-%d %H:%M")
    draw.text((x, 115), published, _GRAY, tip_font)


def _draw_cover(canvas: Image.Image, cover: Image.Image, y: int, duration: int, font: ImageFont.FreeTypeFont) -> None:
    _cutout(cover, radius=10)
    with Image.open(_RESOURCES / "mask.png") as mask:
        cover.paste(mask, (0, cover.height - mask.height - 1), mask)
    with Image.open(_RESOURCES / "time.png") as time_badge, Image.open(_RESOURCES / "tv.png") as tv:
        cover.paste(time_badge, (13, cover.height - time_badge.height - 14), time_badge)
        cover.paste(tv, (cover.width - tv.width - 16, cover.height - tv.height - 5), tv)
        hours, remainder = divmod(duration % 86400, 3600)
        minutes, seconds = divmod(remainder, 60)
        ImageDraw.Draw(cover).text(
            (21, cover.height - time_badge.height - 11), f"{hours:02d}:{minutes:02d}:{seconds:02d}", _WHITE, font
        )
    canvas.paste(cover, (_IMAGE_MARGIN, y), cover)


def _render(video: Video, face: Optional[bytes], cover_data: Optional[bytes], pendant: Optional[bytes]) -> bytes:
    font_path = _RESOURCES / "normal.ttf"
    font = ImageFont.truetype(font_path, 30)
    tip_font = ImageFont.truetype(font_path, 25)
    description = _text_rows(video.description, font, _TEXT_MARGIN, max_chars=2048, max_lines=24)
    title = _text_rows(video.title, font, _IMAGE_MARGIN, max_chars=200, max_lines=8)
    row_pitch = _LINE_HEIGHT + _ROW_SPACE
    cover_y = _HEADER_HEIGHT + len(description) * row_pitch
    cover = _decode(cover_data)
    title_y = cover_y + (cover.height + _ROW_SPACE if cover is not None else 0)
    footer_y = title_y + len(title) * row_pitch + 15
    height = footer_y + font.size + _ROW_SPACE + _BACKGROUND_RADIUS

    try:
        with Image.new("RGBA", (_WIDTH, height)) as canvas, BytesIO() as data:
            draw = ImageDraw.Draw(canvas)
            draw.rounded_rectangle((0, 0, _WIDTH, height), _BACKGROUND_RADIUS, _WHITE)
            _draw_header(canvas, video, font, tip_font, face, pendant)
            _draw_rows(canvas, description, font, _TEXT_MARGIN, _HEADER_HEIGHT)
            if cover is not None:
                _draw_cover(canvas, cover, cover_y, video.duration, tip_font)
            _draw_rows(canvas, title, font, _IMAGE_MARGIN, title_y)
            footer = "Designed By StarBot"
            draw.text((_WIDTH - _TEXT_MARGIN - font.getlength(footer), footer_y), footer, _GRAY, font)
            canvas.save(data, format="PNG")
            return data.getvalue()
    finally:
        if cover is not None:
            cover.close()


async def render_card(client: httpx.AsyncClient, video: Video) -> bytes:
    """Render the StarBot video card, omitting unavailable CDN images."""
    face, cover, pendant = await asyncio.gather(
        _download(client, video.avatar), _download(client, video.cover, cover=True), _download(client, video.pendant)
    )
    return await asyncio.to_thread(_render, video, face, cover, pendant)
