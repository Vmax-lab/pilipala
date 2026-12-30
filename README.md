# pilipala

给自有或获授权的家庭媒体库用的播放网关和本地入库工具。使用原版 Jellyfin 与 OpenList，网关每次播放都检查当前用户和条目。项目不含媒体、账号和站点配置。

> 还在试用阶段，接口和配置可能会变。

观看前先看[客户端选择和登录方法](docs/clients.md)。Apple 芯片 Mac 推荐带 mpv 的 Jellyfin Desktop，iPhone、iPad 和 Apple TV 推荐 Swiftfin。

```mermaid
flowchart LR
    A[播放器] --> B[nginx + njs]
    B -->|用户和条目| C[Jellyfin]
    B -->|回环 9003| D[OpenList]
    C -->|STRM 预读| B
    B -->|核对后的直链| A
    A -->|Range| E[获授权的媒体存储]
    D --> E
    F[MoviePilot] -->|目录整理| D
    F -->|本地 STRM、字幕和元数据| C
```

## 安装和升级

按[部署手册](deploy/README.md)准备私有配置、持久目录和访问限制。用[官方镜像清单](deploy/compose.yaml)启动 OpenList、Jellyfin、nginx、MoviePilot v3。按[初始化和续做](deploy/README.md#初始化或续做)完成账号、目录、插件和首扫。身份同步和 LDAP 由外部维护。只需要临时单独试网关时，再用下一节的方法，勿同时启动两套。

Jellyfin 和 MoviePilot 各自默认限用 2 GiB 内存，进程和线程合计最多 512 个，可在 [`media.env`](deploy/media.env.example) 中分别调整这两项上限。

- 每周用 `sh deploy/media-upgrade.sh check` 看版本，只提醒。
- 在维护窗口按[单组件步骤](deploy/README.md#每周提醒和按需升级)运行 `sh deploy/media-upgrade.sh <组件> <版本>`。先冷备，升级后验收合成样本。OpenList 和 MoviePilot 还会在独占的测试目录内实际改名、移动并归位。
- 验收不通过时自动启动旧版并恢复旧数据。若 `upgrade.pending` 仍在，维持停写，按[撤回步骤](deploy/README.md#失败与撤回)核对备份及样本，勿重跑命令。

## 网关试装

1. Linux 宿主只把网关接到已有的 HTTPS 入口。Jellyfin 12.4 的 HTTP 服务仅绑定 `127.0.0.1:8097`，不对外发布。关闭用户转码、重封装和下载，关闭匿名访问，控制好受信代理和外部访问权限。先在独立端口验证，保留原入口。
2. 将 [配置示例](deploy/media.env.example) 复制到仓库外的 `/etc/pilipala/media.env`。目录设为 0700，文件由 root 持有并设为 0600。文件会由 sh 读取，只填可信的简单赋值。将 `OPENLIST_ORIGIN` 设为只在本地可达的 OpenList 根地址，不带末尾斜线。`STRM_PREFIX` 必须为 `http://127.0.0.1:9003/d/存储名/目录/` 这样的完整前缀，末尾保留斜线。两端使用同一份新 STRM 目录，保留旧库供撤回。Jellyfin 需要与网关共用回环网络，建议按版本核准后用 `JELLYFIN_FFmpeg__probesize=50M`、`JELLYFIN_FFmpeg__analyzeduration=10M`，抽查多音轨与字幕。
3. 在仓库顶层执行以下命令试装。先将下例的 `MEDIA_ROOT` 改为与 Jellyfin 相同的媒体根目录。网关只读挂载脚本、模板和媒体库，须能遍历库目录并读取外挂字幕。

```sh
. /etc/pilipala/media.env
MEDIA_ROOT=/srv/pilipala
docker run -d --name pilipala-test --network host \
  --env-file /etc/pilipala/media.env -e NGINX_ENVSUBST_OUTPUT_DIR=/etc/nginx \
  -e CDN_ALSO="${CDN_ALSO:-}" \
  --mount "type=bind,src=$MEDIA_ROOT/library,dst=/library,readonly" \
  -v "$PWD/gateway:/etc/nginx/templates:ro" nginx:1.31.11-alpine
```

4. 先确认 9003 只监听回环地址，绝不可转发到外网或未授权本地客户端。内部入口仅允许 `/d/` 下的 GET 和 HEAD，保留 Range，去除认证头。由这一处把 `CDN_FROM` 的 HTTPS 直链域名改为 `CDN_TO`，无需更换时两项填同一域名。默认只接受 `CDN_TO`。存储使用多个区域时按[下载域名](gateway/ROUTES.md#下载域名)核实并填写 `CDN_ALSO`。通过 `127.0.0.1:9002` 验证匿名拒绝、已授权的播放和拖动。对 HTTPS 入口禁记请求参数、请求头与 Location，关闭重定向缓存。播放器也须在跨域跳转时丢弃登录头。签名链接有效期内无法由本地撤销，撤权会阻止取得下一条链接。只有完成独立试放才切换外层入口。
5. 手工升级先备份配置和原镜像版本，替换版本后复跑测试与试放。撤回时切回保留的入口与旧配置，再停止试装容器。整个过程无需修改 Jellyfin 数据。

## 播放规则

- [Jellyfin 的鉴权实现](https://github.com/jellyfin/jellyfin/blob/v12.4/Jellyfin.Server.Implementations/Security/AuthorizationContext.cs) 支持 `Authorization: MediaBrowser Token="…"` 和查询参数 `ApiKey`。登录信息原样交给 Jellyfin 判断。通过用户与条目检查后，网关仅为当前请求的本地外挂文本字幕拼接含已校验令牌的同源相对地址。播放信息禁止缓存。保持旧鉴权关闭。旧字段包括 `X-Emby-Token`、`X-MediaBrowser-Token`、`api_key` 和旧授权头。
- 视频和音频由 [Users/Me](https://github.com/jellyfin/jellyfin/blob/v12.4/Jellyfin.Api/Controllers/UserController.cs#L581) 和[条目详情](https://github.com/jellyfin/jellyfin/blob/v12.4/Jellyfin.Api/Controllers/UserLibraryController.cs#L82) 判定。两者必须都通过，多片源必须点明编号。拖动不额外调用会[触发 STRM 探测](https://github.com/jellyfin/jellyfin/blob/v12.4/Emby.Server.Implementations/Library/MediaSourceManager.cs#L184)的 PlaybackInfo。
- 播放器 GET 或 POST 请求 [PlaybackInfo](https://github.com/jellyfin/jellyfin/blob/v12.4/Jellyfin.Api/Controllers/MediaInfoController.cs#L119) 也逐次检查用户和条目。按 MediaSourceId 选择，查询参数优先于正文，编号忽略大小写。已有视频流时直接返回详情里的片源、关闭转码并生成新的 32 位十六进制 PlaySessionId。无匹配时按[原生响应](https://github.com/jellyfin/jellyfin/blob/v12.4/Jellyfin.Api/Helpers/MediaInfoHelper.cs#L104)返回 NoCompatibleStream。缺视频流时保留原请求交给 Jellyfin。两条路径均移除片源和字幕文件路径，使用经网关验权的静态流。本方案用于直放点播库，快速响应不做设备转码协商。
- 拒绝下载、原文件、万能音频、附件和内嵌字幕提取。内嵌轨随原片播放。经核对的外挂文本可同格式直读，完整转换结果最多缓存一天，每次先复查权限。图片、WebSocket 和常规页面走原服务。参见 [12.4 路由清单](gateway/ROUTES.md)。直链只接受 OpenList 的 302，核对域名及可识别的过期时间。OpenList 不接收用户认证头。非法路径、陌生域名、过期直链或无效上游响应返回 502。禁用访问详情日志，网关只记状态码和耗时。
- [Infuse 8.5.2 更新记录](https://firecore.com/releases)提到适配 Jellyfin 12，未说明每个请求使用什么字段。试装时先关旧鉴权，实测登录、浏览、开播和拖动。排查只记录是否带标准或旧字段，禁止记录值。

## 播放抽查

由装有 Python 3.12 的现有本地容器执行 [探测脚本](gateway/probe_playback.py)，它需经宿主网络访问网关。仅 `/data` 需要可写，容器内不要挂 Docker 套接字。运维预先用专门的普通观看账号登录，在容器已有的 `MEDIA_CONFIG` 所指的私有 JSON 中配置 `probe_token`。[会话接口](https://github.com/jellyfin/jellyfin/blob/v12.4/Emby.Server.Implementations/Session/SessionManager.cs#L2155)对普通账号隐藏了其他观众，所以仅请求 `/Sessions` 时用同一配置的 `jellyfin_key` 读取全站播放状态。目录、条目和播放都只用普通账号。看不到会话时中止抽查，播放中或暂停时让路。失效时由运维重新登录，不在定时任务里反复登录。

播放告警、升级和每周提醒共用同一发送函数。在 `media.env` 里设置 `ALERT_FORMAT=json`（默认，要求 HTTP 2xx 且 JSON 回执的整数 `errcode` 为 0），或设为 `text`（适用于 ntfy，原句按 UTF-8 纯文本发送，任意 2xx 即成功）。把 HTTPS 告警地址单独放在 `/etc/pilipala/media-alert.url` 第一行，root 持有，权限 0600。配置好宿主机已有的 OpenList、工作容器名和要解析的域名后，用 `sh gateway/probe.sh --check` 单次验证，成功返回 0，失败返回 1，跳过返回 2，只显示本轮耗时。脚本用 flock 防重叠，调用容器内 nslookup，只传诊断结论。告警地址经环境传入。安装方按每 10 分钟一次安排，停用时撤该条调度，保留状态文件。

抽查仅选有视频编码信息的条目。向网关取直链前预记 2 MB，只读开头 2,000,000 字节并要求 206 和正确范围。按北京时间一天 144 次，最多 288 MB 视频正文，累计超过 300 MB 时拒绝下一次。失败和中断不退回预记。这个数字不含协议开销和对端忽略 Range 产生的在途数据。连续三次失败通知一次，实读恢复后通知一次。拒绝和限流会退避。结果在 `/data/media-playback.json`，包括各步耗时、最近成功时间、连续失败次数、跳过原因和读取速度。跳过不计为恢复。

## 入库安装

由插件轮询来件，调用官方 MoviePilot v3.4.0 预览、整理和移动。两条原有目录规则都关闭监控，按[入库手册](plugin/README.md)配置专用 OpenList 用户、屏蔽词、本地插件和仅供入库的 Jellyfin 密钥。新目录先按手册做一次手动对账，核对测试电影、剧集、番剧、迟到字幕与图文。新增内容按整理事件处理，宿主时区 06:20 至 23:20 每小时核对作品目录，其中 07:20、13:20、19:20 完整核对。管理员也可点「立即核对」。确认云端缺失后，本地条目隔离 30 天，超限时须先确认下架。升级先复验[接口清单](plugin/README.md#升级时核对)。撤回时停用取件插件并保持监控关闭，保留整理历史，逐个核对云盘已移动的文件，播放器切回旧库。

## 从 Emby 迁移观看记录

用[导入工具](tools/README.md)按账号和片库路径预览，再写入观看记录与收藏。

## 离线验收

```sh
python3.12 -ISB tests/test_playback.py -v
python3.12 -ISB tests/test_history.py -v
sh tests/nginx.sh
sh tests/plugin.sh
sh tests/upgrade.sh
```

准备好脚本指定的官方镜像后，测试只在独立回环网络里运行，使用虚构用户、原版 MoviePilot、假 Jellyfin 和假 OpenList。不会公布端口或跟随直链。真实设备、长时间播放和跨网速度须在部署环境另验。

按 [GPL-3.0](LICENSE) 分发。
