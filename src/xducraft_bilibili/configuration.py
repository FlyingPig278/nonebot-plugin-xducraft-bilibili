from typing import Annotated

from pydantic import AfterValidator, Field, SecretStr, StringConstraints

from xducraft_bot.shared.configuration import ConfigModel, register_config

PLUGIN_ID = "bilibili"
PLUGIN_NAME = "B 站订阅"


def unique_uids(uids: list[str]) -> list[str]:
    if len(set(uids)) != len(uids):
        raise ValueError("请删除重复的 UID")
    return uids


def clean_sessdata(secret: SecretStr) -> SecretStr:
    value = secret.get_secret_value().strip()
    if len(value) > 2048 or value.startswith("SESSDATA=") or any(
        not "!" <= char <= "~" or char in '";\\' for char in value
    ):
        raise ValueError("只填写 SESSDATA 的值，不填写整个 Cookie")
    return SecretStr(value)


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
    sessdata: Annotated[SecretStr, AfterValidator(clean_sessdata)] = Field(
        default=SecretStr(""),
        title="B 站登录凭据 SESSDATA",
        description="仅在游客查询不可用时填写。用于读取公开视频，不修改账号的关注列表。",
        json_schema_extra={"x-ui-scope": "global_only", "x-ui-secret": True},
    )


DECLARATION = register_config(PLUGIN_ID, SubscriptionConfig, name=PLUGIN_NAME)
