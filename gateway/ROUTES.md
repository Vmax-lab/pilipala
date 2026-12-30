# Jellyfin 12.4 播放路由核对

核过[七个控制器的原版代码](https://github.com/jellyfin/jellyfin/tree/v12.4/Jellyfin.Api/Controllers)，共 38 个方法与路径组合。表内省略开头的斜线，行号指同名 Controller.cs。部署使用空 Base URL，外层只转发 9002，禁止直通 8097 和 9003。升级时按新版路由重新核对，尤其注意新加的流、片段和提取接口。各客户端的实际请求见[客户端手册](../docs/clients.md)。

- **直链**要求当前账号可播放、能查看条目、唯一确定片源。按路径段解码一次再编码，包含中文和空格的路径与已转义路径结果一致。只取经过 9003 换域名的 302。容器名为空时的 `stream.` 也走此检查。没有服务器转码、切片或代传，依赖 HLS 转码的播放器可能无法播放。
- **外挂**也逐次检查账号和条目。只允许指定片源内唯一匹配索引的本地外挂文本。查询参数覆盖条目、片源、索引或格式时，冲突或重复均拒绝。附件和内嵌字幕的提取请求直接拒绝。
- **原生**保留请求方法、登录头及 Jellyfin 的访问控制。管理接口不由网关授权。下表以外的条目下载和原文件入口也固定拒绝。

| 控制器及行号 | 方法 | 路径 | 处理 |
|---|---|---|---|
| Videos 94 | GET | `Videos/{id}/AdditionalParts` | 原生 |
| Videos 139 | DELETE | `Videos/{id}/AlternateSources` | 原生 |
| Videos 183 | POST | `Videos/MergeVersions` | 原生 |
| Videos 314–315、552–553 | GET、HEAD | `Videos/{id}/stream`、`stream.{container}` | 直链 |
| Audio 88–89、252–253 | GET、HEAD | `Audio/{id}/stream`、`stream.{container}` | 直链 |
| UniversalAudio 92–93 | GET、HEAD | `Audio/{id}/universal` | 403 |
| DynamicHls 164 | GET | `Videos/{id}/live.m3u8` | 直链 |
| DynamicHls 404–405、577–578 | GET、HEAD | `{Videos或Audio}/{id}/master.m3u8` | 直链 |
| DynamicHls 745、914 | GET | `{Videos或Audio}/{id}/main.m3u8` | 直链 |
| DynamicHls 1086、1268 | GET | `{Videos或Audio}/{id}/hls1/{playlist}/{segment}.{container}` | 直链 |
| HlsSegment 55–56 | GET | `Audio/{id}/hls/{segment}/stream.mp3`、`stream.aac` | 直链 |
| HlsSegment 79 | GET | `Videos/{id}/hls/{playlist}/stream.m3u8` | 直链 |
| HlsSegment 103 | DELETE | `Videos/ActiveEncodings` | 原生 |
| HlsSegment 126 | GET | `Videos/{id}/hls/{playlist}/{segment}.{container}` | 直链 |
| VideoAttachments 50 | GET | `Videos/{id}/{source}/Attachments/{index}` | 403 |
| Subtitle 91 | DELETE | `Videos/{id}/Subtitles/{index}` | 原生 |
| Subtitle 118、144 | GET、POST | `Items/{id}/RemoteSearch/Subtitles/{language或subtitleId}` | 原生 |
| Subtitle 179 | GET | `Providers/Subtitles/Subtitles/{subtitleId}` | 原生 |
| Subtitle 208、294 | GET | `Videos/{id}/{source}/Subtitles/{index}/Stream.{format}`，或在 Stream 前加 `{ticks}/` | 外挂 |
| Subtitle 337 | GET | `Videos/{id}/{source}/Subtitles/{index}/subtitles.m3u8` | 外挂 |
| Subtitle 419 | POST | `Videos/{id}/Subtitles` | 原生 |
| Subtitle 536、587 | GET | `FallbackFont/Fonts`、`FallbackFont/Fonts/{name}` | 原生 |

## 下载域名

网关和插件先把 `CDN_FROM` 改成 `CDN_TO`。改写后，播放、预读的回环入口、字幕下载及播放探测都只接受 HTTPS 完整域名，不接受用户名、端口（包括 `:443`）、通配符或后缀匹配。默认只放行 `CDN_TO`。多区域存储可在私有 `media.env` 中增加一行，已有该项时替换原行。域名之间用空格，整项用单引号，留空或省略均不增加域名。

```sh
CDN_ALSO='east.example.invalid west.example.invalid'
```

**核实单个文件的下载域名**。在有权访问该文件的宿主机上，按 `OPENLIST_ORIGIN` 选择实际回环端口，把示例路径换成该文件的 OpenList 下载路径（以 `/d/` 开头，填未转义的原文）。直接查 OpenList 才能看到改写前的域名。以下命令只发一次 HEAD，不跟随跳转，也不输出签名链接。

```sh
python3 - <<'DOMAIN'
from http.client import HTTPConnection
from urllib.parse import quote, urlsplit

conn = HTTPConnection('127.0.0.1', 5244, timeout=8)
try:
    conn.request('HEAD', quote('/d/lab/media/Example/Sample 01.mkv'))
    response = conn.getresponse()
    url = response.getheader('Location', '') if response.status == 302 else ''
    print(urlsplit(url).hostname or '未取得直链')
finally:
    conn.close()
DOMAIN
```

未取得直链时先核实路径、权限和存储状态。只加入经核实的区域下载域名，禁止加入网盘系统提示片域名。变更后按[部署手册](../deploy/README.md)导出 `PILIPALA_DIR`，用同一份环境文件重建 `nginx` 和 `moviepilot`。探测脚本会在下次执行时读取该文件。

## 播放信息与字幕

`GET/POST /Items/{id}/PlaybackInfo` 在验证用户和条目后逐个核对片源。指定版本只看该版本，未指定时所有版本都要有视频流，缺流才请 Jellyfin 探测。12.4 的 GET 可能返回同一集的全部版本，网关按条目中的片源编号再筛一次。指定编号重复或不属于此集时拒绝播放，多源的直链请求必须指定编号。两条路径都将 HTTP 片源改为 `File`，允许直放和静态流，移除路径、转码 URL 和原始请求头。这样 Web 和 Desktop 会向本网关请求视频。流请求会再次复查权限、片源编号和 STRM 前缀。

内嵌轨标为 `Embed`。本地外挂只接受 `/library/` 下扩展名和编码匹配的 SRT、ASS、SSA、VTT。按客户端的 `SubtitleProfiles` 选择格式。只用标准 `MediaBrowser` 头或 `ApiKey` 中的 32 位十六进制令牌拼同源相对地址。`PlaybackInfo` 和成功的字幕响应均带 `Cache-Control: private, no-store`。外层代理也须禁记请求参数、头和跳转地址。

nginx 与 Jellyfin 只读挂载同一份 `/library`。nginx 工作进程需要目录遍历权和字幕文件读取权。路径来自通过权限检查的条目详情，不接受调用者提供文件名。拒绝越界、含 `..` 或反斜杠的路径，两个内部入口都用 `disable_symlinks on` 检查普通文件。库目录仅由受信的入库服务写入。

- 同格式字幕和 SSA 到 ASS 由内部位置直接返回，拖动也无需再读 STRM。要求额外时间映射的 VTT 仍需交给 Jellyfin。文件应在入库时保存为 UTF-8，直读保留原始字节。
- 需要转换时，[Jellyfin 的字幕编码器](https://github.com/jellyfin/jellyfin/blob/v12.4/MediaBrowser.MediaEncoding/Subtitles/SubtitleEncoder.cs#L128)会[重新探测 STRM](https://github.com/jellyfin/jellyfin/blob/v12.4/Emby.Server.Implementations/Library/MediaSourceManager.cs#L184)。网关在每次验权并检查文件后，按条目、片源、字幕序号和目标格式查缓存。合并并发请求，仅缓存完整的 200 响应，期限一天、总量上限 100 MiB。非零时间偏移、播放列表和额外转换参数绕过缓存。原位替换同一轨的字幕后，转换结果最多滞后一天。
- 隔离环境用官方 12.4 和合成 MKV 逐次统计视频源 GET。冷播放信息一次，已有视频流后的请求为零。连续两次取 SRT 都为零。JS 和 VTT 各首次一次、第二次零次。请求提取内嵌字幕返回 403，视频源未被读取。

STRM 文件名带换行、控制字符、反斜杠、问号、井号、父目录段、编码斜线或二次转义时拒绝取直链。

## 可选的主站登录

入口和主站使用同站的两个 HTTPS 来源。根路径、设备发现和普通播放器请求保持原样。网关只将 `/sso/login`、`/sso/pair`、`/sso/callback`、`/sso/finish` 和 `/sso/ack` 送到现有同步器的回环地址 `127.0.0.1:8098`。外层只转发 9002。保留原 Host、Origin、Cookie 和真实来源，关闭请求参数、头、正文和响应日志。不要缓存或改写网页入口和登录回复。

1. 先更新网关和 Jellyfin 的容器配置。保留两条日志级别设置。12.4 的 SessionManager 在信息日志写退出令牌，QuickConnectManager 在警告日志也可能写过期密文。确认快速连接开启，保留 LDAP 密码登录。Jellyfin 的「登录页说明」填 `[用主站账号登录](/sso/login)`。不修改上游页面文件。
2. 主站和同步器使用支持一次性观影票的同版镜像。同步器的 `media_origin` 填本站 HTTPS 来源，`portal_url` 填主站 HTTPS 来源。两项都不带路径。确认账号同步有新回报，再将外部环境文件的 `MEDIA_SSO` 设成 `manual`，重新创建网关容器。先验登录页链接、主站退出和设备配对。配对只在网页手填当前设备的短码。
3. 设为 `auto` 并重新创建网关后，普通浏览器首次进入登录页可自动跳主站。只在顶层且没有 NativeShell、已保存登录、退出或失败标记时触发。同一标签页每分钟最多一次。`/web/?password=1` 始终可用。保留 `manual` 可只关闭自动跳转。未配置时默认 `off`。
4. 升级前在隔离环境复核 `window.NativeShell`、`ApiClient.onAuthenticated(api, result)`、配对页和退出。运行 `node tests/sso.cjs` 和 `sh tests/nginx.sh`。退回时先关入口，核销专用网页设备，再撤下登录页说明，回退同步器、主站和网关。已发播放直链仍可能有效到自身过期。
