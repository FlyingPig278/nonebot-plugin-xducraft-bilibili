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


def validate_input(value: str, label: str, *, full_session: bool = False) -> None:
    if not value:
        raise ValueError(f"{label}：没有收到字符")
    if len(value) > (16384 if full_session else 2048):
        raise ValueError(f"{label}：收到 {len(value)} 个字符，超过长度限制")
    for index, char in enumerate(value, 1):
        if not char.isprintable() or (char.isspace() and (not full_session or char != " ")):
            raise ValueError(f"{label}：第 {index} 个字符是空白或控制字符（U+{ord(char):04X}）")
        if not char.isascii():
            raise ValueError(f"{label}：第 {index} 个字符不是 ASCII")
    if full_session:
        return
    if value.lower().startswith((f"{label.lower()}=", "cookie:")) or not _COOKIE_VALUE.fullmatch(value):
        raise ValueError(f"{label}：只粘贴单个值，不带字段名或其他 Cookie")


def sessdata_from(value: str, full_session: bool) -> str:
    validate_input(value, "Cookie" if full_session else "SESSDATA", full_session=full_session)
    if not full_session:
        return value
    sessdata = None
    for part in value.split(";"):
        name, separator, cookie_value = part.strip().partition("=")
        if not separator or not _COOKIE_NAME.fullmatch(name) or not _COOKIE_VALUE.fullmatch(cookie_value):
            raise ValueError("Cookie：请粘贴请求头的值，不带 Cookie: 或其他请求头")
        if name == "SESSDATA":
            if sessdata is not None:
                raise ValueError("Cookie：包含重复的 SESSDATA")
            sessdata = cookie_value
    if not sessdata:
        raise ValueError("Cookie：没有找到非空的 SESSDATA")
    return sessdata


def read_input(args):
    label = "Cookie" if args.full_session else "SESSDATA"
    value = getpass(f"{label} 的值：")
    sessdata_from(value, args.full_session)
    print(f"{label}：收到 {len(value)} 个字符，格式检查通过。", flush=True)
    buvid3 = ""
    if args.with_buvid3:
        buvid3 = getpass("buvid3 的值：")
        validate_input(buvid3, "buvid3")
        print(f"buvid3：收到 {len(buvid3)} 个字符，格式检查通过。", flush=True)
    if args.check_only:
        return None
    if getpass(f"确认查询 UID {args.uid}？手动输入 RUN 并回车，直接回车取消：") != "RUN":
        return None
    return value, buvid3


async def probe(uid: str, value: str, *, full_session: bool, buvid3: str = "", transport=None) -> int:
    from xducraft_bilibili.source import BilibiliSource, SourceError

    sessdata = sessdata_from(value, full_session)
    if buvid3:
        validate_input(buvid3, "buvid3")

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
            videos = await BilibiliSource(client, sessdata, buvid3=buvid3).recent(uid)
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
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--with-buvid3", action="store_true", help="分别输入 SESSDATA 和 buvid3，和插件设置一致")
    mode.add_argument("--full-session", action="store_true", help="对照模式：隐藏输入浏览器 Cookie 请求头的值")
    parser.add_argument("--check-only", action="store_true", help="只检查输入，不发送任何请求")
    args = parser.parse_args()
    if not re.fullmatch(r"[1-9][0-9]{0,17}", args.uid):
        parser.error("UID 须为正整数")
    if not sys.stdin.isatty():
        parser.error("请在有终端的 SSH 会话中运行，不能从管道读取凭据")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            credentials = read_input(args)
    except (EOFError, GetPassWarning):
        parser.error("请在有终端的 SSH 会话中运行，不能从管道读取凭据")
    except KeyboardInterrupt:
        print("\n已取消，未发送请求。")
        return 130
    except ValueError as exc:
        parser.error(f"{exc}；未发送请求")
    if credentials is None:
        print("输入检查完成，未发送请求。" if args.check_only else "已取消，未发送请求。")
        return 0
    value, buvid3 = credentials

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
            return asyncio.run(probe(args.uid, value, full_session=args.full_session, buvid3=buvid3))
        finally:
            os.chdir(cwd)
            from xducraft_bot.shared.config_store import close_databases
            close_databases()


if __name__ == "__main__":
    raise SystemExit(main())
