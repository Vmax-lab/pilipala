# Jellyfin 12.4 客户端

**Apple 芯片 Mac 首选 Jellyfin Desktop v2.1.0-pre2。** 它自带 mpv，能在同一窗口里选片、直放、切字幕和记录进度。无需购买 Infuse。iPhone、iPad 和 Apple TV 推荐 Swiftfin 的 MPV 播放器。

## 下载与连接

| 平台 | 官方入口 | 怎么设置 |
|---|---|---|
| Apple 芯片 Mac | [Desktop 预发布版](https://github.com/jellyfin/jellyfin-desktop/releases/tag/v2.1.0-pre2) · [arm64 ZIP](https://github.com/jellyfin/jellyfin-desktop/releases/download/v2.1.0-pre2/jellyfin-desktop-v2.1.0-pre2-macos-arm64.zip) | 解压后打开，保留内置 mpv。此包只适用于 arm64。 |
| iPhone、iPad、Apple TV | [Swiftfin App Store](https://apps.apple.com/app/swiftfin/id1604098728) · [1.7.2 源码](https://github.com/jellyfin/Swiftfin/tree/1.7.2) | 本次核对版本要求 iOS/iPadOS 18+ 或 tvOS 26+。保留 MPV、原画，关闭强制转码和烧录字幕。 |
| 有独立 mpv 的电脑 | [MPV Shim 3.3.0](https://github.com/jellyfin/jellyfin-mpv-shim/releases/tag/v3.3.0) · [安装步骤](https://github.com/jellyfin/jellyfin-mpv-shim/blob/v3.3.0/README.md#macos) | 启动 `jellyfin-mpv-shim`，登录后可直接浏览，也可从网页投放给它。保持 `direct_paths` 和 `remote_direct_paths` 关闭。上游未正式支持 macOS。 |
| 浏览器 | [Jellyfin Web 12.4](https://github.com/jellyfin/jellyfin-web/tree/v12.4) | 打开服务入口即可，优先选浏览器可解码的 H.264/AAC MP4。 |

1. 服务器填管理员提供的完整 HTTPS 根地址，例如 `https://media.example.invalid`。本部署没有子路径，不加 `/web`、`/emby` 或内部端口。
2. 用自己的 Jellyfin 用户名和密码登录。首次试放选原画，切一次字幕，拖动后停止，回到详情页看进度。
3. 原片直放需要设备能解码，播放器也须能跟随 302 并向媒体存储发送 Range 请求。遇到不支持的音视频编码，换用 mpv 或其他可直放的片源。服务端不转码、不烧字幕、不做 HDR 转 SDR。

下载上述 ZIP 可用 `shasum -a 256 jellyfin-desktop-v2.1.0-pre2-macos-arm64.zip` 核对。本次下载与 [GitHub 发布记录](https://api.github.com/repos/jellyfin/jellyfin-desktop/releases/tags/v2.1.0-pre2) 的 SHA-256 一致，为 `09883b05c32eb558d9632bb7a8f15af1860362eb3cb96f10e7d88fcb6feb77bc`。校验值只对应这个包。

## 实际可用范围

| 客户端 | 原片直放 | 内嵌字幕 | 外挂文本 | 进度 | HDR |
|---|---|---|---|---|---|
| Desktop pre2，Mac arm64 | MKV 实播并跳转 | SRT 有画面 | SRT 有画面 | 开始、跳转、停止已收 | 未测 |
| Swiftfin 1.7.2 MPV | 请求验证，设备未测 | 随容器本地解码 | SRT、ASS、SSA、VTT 按设备声明选择 | 接口验证 | 设备未测 |
| Shim 3.3.0 | 播放核心和 libmpv 实播 MKV | 读到 SRT 文本 | 读到 SRT 文本 | SDK 三类上报已收 | 未测 |
| Web 12.4，Chromium | MP4 实播并跳转 | 仅浏览器原生能力，不提供服务端提取 | 从 SRT 取得并显示字幕事件 | 已收到停止位置 | 未测 |

Mac 试放使用官方 Desktop 应用、服务端自带的 Web 12.4、本地假账号、实际 nginx 网关和 18 秒合成片。点播后调用客户端播放器接口切换字幕和跳转。第 2 秒和第 12 秒的画面分别显示内嵌与外挂字幕。CoreAudio 报告 48 kHz 立体声，音频时钟跟随画面，未现场试听扬声器。进度上报为 10 秒，停止上报为 13.146 秒。Shim 另用其播放逻辑和 Desktop 所带的 libmpv 0.42.0 验证，未测完整托盘、遥控或投放流程。

另在隔离的 Jellyfin 12.4 上用禁转码的普通用户验证了权限、播放信息、字幕和三类进度接口。未测跨设备续播、真实媒体存储、4K、HDR 或杜比视界。[Swiftfin 的播放器说明](https://github.com/jellyfin/Swiftfin/blob/1.7.2/Documentation/players.md) 列出 HDR10、杜比视界和字幕的设备限制。AVPlayer、AirPlay 或强制烧录可能要求服务端重封装或转码，不能靠这个网关补足。

## 请求与网关行为

[12.4 默认鉴权](https://github.com/jellyfin/jellyfin/blob/v12.4/Jellyfin.Server.Implementations/Security/AuthorizationContext.cs#L73)用 `Authorization: MediaBrowser … Token=…` 或 `ApiKey` 查询参数。保持旧鉴权关闭。隔离服务实测仅带 `api_key` 或 `X-Emby-Token` 时流请求均为 401。勿分享播放链接、字幕链接或带查询串的调试日志。

- 首次连接一般用 `GET /System/Info/Public`。密码登录用 `POST /Users/AuthenticateByName`，正文含 `Username`、`Pw`。支持快速连接的客户端也可用 `POST /Users/AuthenticateWithQuickConnect`。登录、目录、图片、`/socket` 和进度沿用 Jellyfin。
- 播放器用 `POST /Items/{id}/PlaybackInfo` 提交用户、设备能力和所选片源。网关以当前凭据查 `/Users/Me` 和 `/Items/{id}`。具备视频流信息时直接返回，缺失时交给 Jellyfin 探测。两种响应都移除片源和字幕路径、关闭转码，引导客户端走受检的静态流。
- 下表的字幕地址是同源的 `/Videos/{id}/{source}/Subtitles/{index}/0/Stream.{格式}?ApiKey=…`。内嵌轨标为 `Embed`，由客户端在原片中选择。三类进度均为 POST，分别是 `/Sessions/Playing`、`/Sessions/Playing/Progress`、`/Sessions/Playing/Stopped`。

| 客户端源码 | 点击播放后发出的请求 | 字幕与进度 |
|---|---|---|
| Web [协商与拼址](https://github.com/jellyfin/jellyfin-web/blob/v12.4/src/components/playback/playbackmanager.js#L2876) · [字幕读取](https://github.com/jellyfin/jellyfin-web/blob/v12.4/src/plugins/htmlVideoPlayer/plugin.js#L1347) | 登录后用标准头，`/socket` 用 `ApiKey`。有可直接取用的 HTTP `Path` 时会绕过静态流，因此网关将 STRM 片源标为 `File`。客户端随即请求 `GET /Videos/{id}/stream.{容器}?Static=true&mediaSourceId=…&deviceId=…&ApiKey=…`，可附 `Tag`。 | Web 的外挂文本能力含 VTT、ASS、SSA。SRT 对应的 `.vtt` 地址会换成 `.js` 请求字幕事件。使用三类上报。 |
| Desktop [pre2 探测](https://github.com/jellyfin/jellyfin-desktop/blob/v2.1.0-pre2/src/system/SystemComponent.cpp#L304) · [pre2 播放](https://github.com/jellyfin/jellyfin-desktop/blob/v2.1.0-pre2/native/mpvVideoPlayer.js#L356) · [2.0.0](https://github.com/jellyfin/jellyfin-desktop/blob/v2.0.0/native/mpvVideoPlayer.js#L327) | 两版先 HEAD 入口并跟随重定向，再取公开信息，加载服务端网页。登录、播放协商、静态流拼址和进度同 Web。mpv 接收完整播放 URL。 | 内嵌按同类轨道序号选取，跳过外挂轨。外挂使用补全域名后的 `DeliveryUrl`。 |
| Swiftfin [SDK 鉴权](https://github.com/jellyfin/jellyfin-sdk-swift/blob/e69dd0358ad33148aded867661e27d71de29d0c3/Sources/PassthroughAPIClientDelegate.swift#L48) · [播放](https://github.com/jellyfin/Swiftfin/blob/1.7.2/Shared/Objects/MediaPlayerManager/MediaPlayerItem/MediaPlayerItemResolver.swift#L225) · [上报](https://github.com/jellyfin/Swiftfin/blob/1.7.2/Shared/Objects/MediaPlayerManager/MediaProgressReporter.swift#L67) | SDK 3.4.0 的标准头字段可不带引号、顺序不固定。优先使用 `TranscodingUrl`，网关移除该字段。直放用 `GET /Videos/{id}/stream?static=true&MediaSourceId=…&PlaySessionId=…&ApiKey=…`，可带 `Tag`。 | 要求 `External`、`DeliveryUrl` 和 `IsTextSubtitleStream=true`。MPV 可读外挂文本。三类上报走标准头。 |
| Shim [选流与字幕](https://github.com/jellyfin/jellyfin-mpv-shim/blob/v3.3.0/jellyfin_mpv_shim/media.py#L445) · [mpv 登录头](https://github.com/jellyfin/jellyfin-mpv-shim/blob/v3.3.0/jellyfin_mpv_shim/player.py#L2887) · [Python SDK](https://pypi.org/project/jellyfin-apiclient-python/1.20.2/) | SDK 登录字段为 `username`、`Pw`，WebSocket 用标准头。要求 `SupportsDirectStream=true`，再取 `GET /Videos/{id}/stream?static=true&MediaSourceId=…`。优先交给 mpv 标准头，不能设置时用 `ApiKey`。 | `Embed` 按轨道映射，`External` 拼服务器和相对地址。SDK 发送三类上报。本地两个端口之间的 302 未转发登录头。 |

完整拒绝规则见[播放路由表](../gateway/ROUTES.md)。直链入口每次都复核权限，包括没有容器名的 `stream` 和末尾带点的 `stream.`。附件、内嵌字幕提取、原文件下载和万能音频入口均拒绝。外挂仅接受本库的 SRT、ASS、SSA、VTT 文本。同格式可直接读文件。需要转换的完整字幕按条目、片源、轨号和目标格式缓存一天。每次先验权，非零时间偏移不复用缓存。

## 其他版本与登录字段

- [Desktop v2.0.0](https://github.com/jellyfin/jellyfin-desktop/releases/tag/v2.0.0) 发布页没有 Mac 安装包，本次只核对源码。[Homebrew 的 jellyfin-media-player 1.12.0](https://formulae.brew.sh/cask/jellyfin-media-player) 用[旧版连接器](https://github.com/jellyfin/jellyfin-desktop/blob/v1.12.0/native/find-webclient.js#L15)请求公开信息并检查 `Id`，没有拦截 12.4 的版本上限。后续依赖旧 Qt 加载服务器 Web 和注入播放器插件，未证实能完整登录播放，不推荐新装。
- [embyToLocalPlayer 2026.07.18](https://github.com/kjtsune/embyToLocalPlayer/releases/tag/2026.07.18) 调用 mpv 或 IINA 的方案**不支持**。[脚本](https://github.com/kjtsune/embyToLocalPlayer/blob/2026.07.18/user_script/embyToLocalPlayer.user.js#L927)复用网页登录并截获播放请求。[解析器](https://github.com/kjtsune/embyToLocalPlayer/blob/2026.07.18/utils/data_parser.py#L99)依赖已移除的 `Path`，构造 `/videos/{id}/stream.{容器}` 和部分字幕备用地址时还使用 `api_key`。即便能[上报进度](https://github.com/kjtsune/embyToLocalPlayer/blob/2026.07.18/utils/net_tools.py#L253)，也无法凭该参数取流。请用 Desktop 或 Shim。
- [Infuse 登录](https://support.firecore.com/hc/en-us/articles/360006462093-Streaming-from-Plex-Emby-and-Jellyfin)只核对填写方式。在“添加文件”里选 Jellyfin，地址填 `media.example.invalid`，高级设置开启 HTTPS、端口 443、路径留空，用户名和密码填 Jellyfin 账号。[地址示例](https://community.firecore.com/t/cannot-connect-to-jellyfin-server-on-appletv/40089/2)与[历史请求头](https://support.firecore.com/hc/en-us/articles/21072505575319-Connection-Info-for-Emby-Jellyfin-and-Plex)不能证明当前版本使用哪种鉴权。未实测登录，不为它开启旧鉴权。
