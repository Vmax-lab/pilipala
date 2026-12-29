# Jellyfin 12.4 播放路由核对

核过[七个控制器的原版代码](https://github.com/jellyfin/jellyfin/tree/v12.4/Jellyfin.Api/Controllers)，共 38 个方法与路径组合。表内省略开头的斜线，行号指同名 Controller.cs。部署使用空 Base URL，外层只转发 9002，禁止直通 8097 和 9003。升级时按新版路由重新核对，尤其注意新加的流、片段和提取接口。

- **直链**要求当前账号可播放、能查看条目、唯一确定片源。按路径段解码一次再编码，包含中文和空格的路径与已转义路径结果一致。只取经过 9003 换域名的 302。没有服务器转码、切片或代传，依赖 HLS 转码的播放器可能无法播放。
- **外挂**也逐次检查账号和条目。只把指定片源内唯一匹配索引、类型为 Subtitle 且 IsExternal 为真的请求交回 Jellyfin。两个流接口支持查询参数覆盖路径，条目、片源或索引不一致及重复参数均拒绝。附件和内嵌字幕可能提取整部视频，直接拒绝。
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

即使使用外挂文字字幕，[SubtitleEncoder](https://github.com/jellyfin/jellyfin/blob/v12.4/MediaBrowser.MediaEncoding/Subtitles/SubtitleEncoder.cs#L128) 也先调带探测的片源查询，再读字幕。启用外挂字幕时仍可能触发 STRM 预读，需要实测开播和切换耗时。文件名带换行、控制字符、反斜杠、问号、井号、父目录段、编码斜线或二次转义时拒绝取直链。
