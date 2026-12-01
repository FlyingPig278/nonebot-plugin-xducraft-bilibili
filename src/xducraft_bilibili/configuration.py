import re
from typing import Annotated

from pydantic import AfterValidator, Field, SecretStr, StringConstraints, ValidationInfo, field_validator

from xducraft_bot.shared.configuration import ConfigModel, register_config

PLUGIN_ID = "bilibili"
PLUGIN_NAME = "B 站订阅"

_COOKIE_NAME = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
_COOKIE_VALUE = re.compile(r'[\x21\x23-\x3A\x3C-\x5B\x5D-\x7E]*')


def unique_uids(uids: list[str]) -> list[str]:
    if len(set(uids)) != len(uids):
        raise ValueError("请删除重复的 UID")
    return uids


Uid = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[1-9][0-9]{0,17}$")]
UidList = Annotated[list[Uid], AfterValidator(unique_uids)]


class SubscriptionConfig(ConfigModel):
    uids: UidList = Field(
        default_factory=list,
        max_length=10,
        title="UP 主 UID",
        description="填写 UP 主空间地址中的数字。新订阅不补发已有视频。",
        json_schema_extra={"x-ui-scope": "group_only"},
    )
    sessdata: SecretStr = Field(
        default=SecretStr(""),
        title="B 站登录凭据 SESSDATA",
        description="仅在游客查询不可用时填写。用于读取公开视频，不修改账号的关注列表。",
        json_schema_extra={"x-ui-scope": "global_only", "x-ui-secret": True},
    )
    buvid3: SecretStr = Field(
        default=SecretStr(""),
        title="设备 Cookie buvid3（选填）",
        description="填写与 SESSDATA 来自同一浏览器会话的 buvid3 值。",
        json_schema_extra={"x-ui-scope": "global_only", "x-ui-secret": True},
    )
    cookie_header: SecretStr = Field(
        default=SecretStr(""),
        title="完整 Cookie（选填）",
        description="粘贴 B 站请求中的 Cookie 值，不带 Cookie:。填写后优先使用，清空后恢复使用 SESSDATA 和 buvid3。",
        json_schema_extra={"x-ui-scope": "global_only", "x-ui-secret": True},
    )

    @field_validator("sessdata", "buvid3")
    @classmethod
    def clean_cookie_value(cls, secret: SecretStr, info: ValidationInfo) -> SecretStr:
        value = secret.get_secret_value().strip()
        if len(value) > 2048 or value.lower().startswith(f"{info.field_name}=") or any(
            not "!" <= char <= "~" or char in '";\\' for char in value
        ):
            raise ValueError("只填写该字段的值，不填写整个 Cookie")
        return SecretStr(value)

    @field_validator("cookie_header")
    @classmethod
    def clean_cookie_header(cls, secret: SecretStr) -> SecretStr:
        value = secret.get_secret_value()
        if len(value) > 16384 or any(not " " <= char <= "~" for char in value):
            raise ValueError("Cookie 须为单行 ASCII 文本，最多 16384 字符")
        value = value.strip(" ")
        if not value:
            return SecretStr("")
        sessdata = None
        for part in value.split(";"):
            name, separator, cookie_value = part.strip(" ").partition("=")
            if not separator or not _COOKIE_NAME.fullmatch(name) or not _COOKIE_VALUE.fullmatch(cookie_value):
                raise ValueError("请粘贴请求头的值，不带 Cookie: 或其他请求头")
            if name == "SESSDATA":
                if sessdata is not None:
                    raise ValueError("Cookie 不能包含重复的 SESSDATA")
                sessdata = cookie_value
        if not sessdata:
            raise ValueError("Cookie 必须包含非空的 SESSDATA")
        return SecretStr(value)


DECLARATION = register_config(PLUGIN_ID, SubscriptionConfig, name=PLUGIN_NAME)
