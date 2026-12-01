# B 站订阅

NoneBot2 插件。按 QQ 群订阅 UP 主的新视频，用 [Little-UNIkeEN-Bot 的原版视频卡片](https://github.com/UNIkeEN/Little-UNIkeEN-Bot/blob/main/plugins/BilibiliApiV3/painter/DynamicPicGenerator.py)发送封面、标题和链接。

## 安装

在已安装 `nonebot-plugin-xducraft-core` 0.3.x 的 OneBot v11 项目中，用机器人使用的 Python 安装本插件。以下命令的路径指向本仓库：

```bash
python -m pip install /path/to/nonebot-plugin-xducraft-bilibili
```

在项目 `pyproject.toml` 的 `[tool.nonebot]` 插件列表中追加 `"xducraft_bilibili"`，然后重启 NoneBot。卡片使用包内的原版阿里巴巴普惠体 Regular 1.00，无需另装字体。

## 配置订阅

1. 在面板的「插件」页打开「B 站订阅」全局开关。
2. 在「群聊」页选群，打开本群的「B 站订阅」开关。
3. 在该插件配置中保存「UP 主 UID」。UID 是 `https://space.bilibili.com/123456` 中的 `123456`，每群最多填写 10 个。

首次成功查询只记录已有视频。插件每 3 分钟检查一次，只处理接口返回的近期投稿。关闭任一开关只暂停推送；重新开启时从当时的投稿重新开始。群消息发送失败最多尝试 3 次，成功的群不跟着重发。

在「插件 → B 站订阅 → 全局设置」可以填写 `SESSDATA` 和 `buvid3`，也可以粘贴浏览器发给 B 站的完整 `Cookie` 请求头值，不带 `Cookie:`。填写完整 Cookie 后优先使用它，清空后恢复单独配置的两项。保存后无需重启，也不会提前结束正在进行的 `412` 退避。

这些值是登录凭据，建议使用专用账号。面板不会回显，但本地 Core 配置数据库和备份含有凭据，不要共享。插件只向 B 站 API 发送凭据，不修改关注列表。

群订阅由 Core 保存。投稿记录和发送进度保存在 `<XDUCRAFT_DATA_DIR>/plugins/bilibili/delivery.sqlite3`。备份或迁移时把它和 Core 配置一起保留。

## 排查投稿查询

用运行 NoneBot 的 Python 执行 `scripts/diagnose.py <UID>`，按提示粘贴 `SESSDATA`，确认字符数后手动输入 `RUN`。加 `--with-buvid3` 可分别输入两个值，加 `--full-session` 可对照同一账号的浏览器会话。也可以加 `--check-only`，只检查输入格式，不联网。脚本不显示或保存凭据，不写订阅记录，也不发送群消息。若遇到 `412`，等至少 15 分钟再做下一轮对照。

## 开发

```bash
python -m pip install -e '.[dev]'
python -m pytest
```

本插件按 [AGPL-3.0](LICENSE) 发布。安装或部署修改版时，请让远程使用者能取得该版本的源码。上游代码、素材和字体见[第三方声明](THIRD_PARTY_NOTICES.md)。
