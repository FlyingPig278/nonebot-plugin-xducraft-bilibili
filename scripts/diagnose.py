"""Run a single read-only probe against the installed Bilibili plugin."""
from __future__ import annotations

import argparse
import asyncio
from getpass import GetPassWarning, getpass
import os
from pathlib import Path
import re
import sys
import tempfile
import warnings

import httpx

_NAV = "/x/web-interface/nav"
_UPLOADS = "/x/space/wbi/arc/search"
_COOKIE_NAME = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
_COOKIE_VALUE = re.compile(r'[^ ;"\\]*')


def sessdata_from(value: str, full_session: bool) -> str:
    if not value or len(value) > 16384 or not value.isascii() or not value.isprintable():
        raise ValueError
    if not full_session:
        if not _COOKIE_VALUE.fullmatch(value) or value.startswith("SESSDATA="):
            raise ValueError
        return value
    sessdata = None
    for part in value.split(";"):
        name, separator, cookie_value = part.strip().partition("=")
        if not separator or not _COOKIE_NAME.fullmatch(name) or not _COOKIE_VALUE.fullmatch(cookie_value):
            raise ValueError
        if name == "SESSDATA":
            if sessdata is not None:
                raise ValueError
            sessdata = cookie_value
    if not sessdata:
        raise ValueError
    return sessdata


async def probe(uid: str, value: str, *, full_session: bool, transport=None) -> int:
    from xducraft_bilibili.source import BilibiliSource, SourceError

    sessdata = sessdata_from(value, full_session)

    async def scoped_request(request: httpx.Request) -> None:
        url = request.url
        if (request.method != "GET" or url.scheme != "https" or url.host != "api.bilibili.com"
                or url.port not in (None, 443) or url.path not in (_NAV, _UPLOADS)):
            raise RuntimeError("诊断拒绝发送预期外的请求")
        if full_session:
            request.headers["Cookie"] = value
        print(f"{url.path}：开始查询", flush=True)

    async def observe(response: httpx.Response) -> None:
        endpoint = response.request.url.path
        line = f"{endpoint}：HTTP {response.status_code}"
        if response.status_code == 200:
            await response.aread()
            try:
                body = response.json()
            except (ValueError, UnicodeError):
                body = None
            if isinstance(body, dict):
                if type(body.get("code")) is int:
                    line += f"，code={body['code']}"
                data = body.get("data")
                if endpoint == _NAV and isinstance(data, dict) and type(data.get("isLogin")) is bool:
                    line += f"，isLogin={str(data['isLogin']).lower()}"
        print(line, flush=True)

    async with httpx.AsyncClient(
        timeout=10.0, transport=transport, event_hooks={"request": [scoped_request], "response": [observe]},
    ) as client:
        try:
            videos = await BilibiliSource(client, sessdata).recent(uid)
        except SourceError as exc:
            print(f"未取得投稿列表：{exc}")
            if exc.backoff:
                print("停止查询。遇到 412 或限流后，至少等 15 分钟，不要连续重试。")
            return 1
    print(f"UID {uid}：读到 {len(videos)} 条近期公开视频。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("uid", help="Bilibili UP 主的数字 UID")
    parser.add_argument("--full-session", action="store_true", help="对照模式：隐藏输入浏览器 Cookie 请求头的值")
    args = parser.parse_args()
    if not re.fullmatch(r"[1-9][0-9]{0,17}", args.uid):
        parser.error("UID 须为正整数")
    if not sys.stdin.isatty():
        parser.error("请在有终端的 SSH 会话中运行，不能从管道读取凭据")
    prompt = "浏览器 Cookie 请求头的值：" if args.full_session else "SESSDATA 的值："
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            value = getpass(prompt).strip()
    except (EOFError, GetPassWarning):
        parser.error("请在有终端的 SSH 会话中运行，不能从管道读取凭据")
    try:
        sessdata_from(value, args.full_session)
    except ValueError:
        parser.error("凭据格式不正确，未发送请求；请只粘贴提示要求的值")

    import nonebot

    with tempfile.TemporaryDirectory(prefix="xducraft-bili-probe-") as root:
        cwd = Path.cwd()
        os.environ["XDUCRAFT_DATA_DIR"] = str(Path(root) / "data")
        os.environ["XDUCRAFT_CONFIG_DB"] = str(Path(root) / "core.sqlite3")
        try:
            os.chdir(root)
            nonebot.init(driver="~none", _env_file=(), log_level="ERROR", web_admin_enabled=False)
            if nonebot.load_plugin("xducraft_bilibili") is None:
                print("无法加载插件，请使用 NoneBot 的虚拟环境运行此命令。")
                return 2
            return asyncio.run(probe(args.uid, value, full_session=args.full_session))
        finally:
            os.chdir(cwd)
            from xducraft_bot.shared.config_store import close_databases
            close_databases()


if __name__ == "__main__":
    raise SystemExit(main())
