# 单组件安装、升级和回退

## 先隔离再启动

本方案面向 Linux Docker 主机。一个 [Compose 文件](compose.yaml) 只管理四个原版镜像。请用维护账号在仓库根目录操作，先用 `docker compose version` 检查命令。升级入口只在 `COMPOSE` 一处设定命令，缺少插件就退出。宿主使用 sh、flock、curl、netstat 和常规 BusyBox 工具，不要求 Python。不要启用镜像自动更新器。保留外层 HTTPS 入口的旧配置，验证完再切换。

| 组件 | 初始版本与持久目录 | 端口与限制 |
|---|---|---|
| [OpenList](https://github.com/OpenListTeam/OpenList/releases/tag/v4.2.2) | `v4.2.2`，`openlist` 由 1001:1001 持有 | 容器桥接，只发布到宿主回环 5244。禁止匿名写入。 |
| [Jellyfin](https://jellyfin.org/docs/general/installation/container/) | `12.4`，`jellyfin` 和可再生的 `cache` | 回环 8097，禁用 UDP 自动发现、UPnP，媒体库只读。 |
| [nginx](https://hub.docker.com/_/nginx) | `1.31.11-alpine`，只读加载 `gateway/` | 回环 9002 供外层入口转发，9003 只给本机读片源，严禁对外转发。 |
| [MoviePilot](https://github.com/jxxghp/MoviePilot/tree/v3.4.0) | `3.4.0`，`moviepilot` 和新库 `library` | API 限回环 3001。自带管理页面[同时监听 IPv4 与 IPv6](https://github.com/jxxghp/MoviePilot/blob/v3.4.0/docker/nginx.template.conf#L35) 的 3000，**首次运行前**在宿主防火墙限到受信管理入口。 |

后三个容器使用宿主网络。只把 9002 接到媒体域名。管理页面还会代理 API，不能对普通观看者开放。用 `netstat -lnt` 检查回环端口及 IPv6，另从非管理网段验证管理端口不可达。未完成首次设置及权限核对前不对公众开放。

1. 代码目录应只含公开文件，让容器进程能读取 `gateway/` 和 `plugin/`。把 [media.env.example](media.env.example)、[network.xml.example](network.xml.example)、[plugin.json.example](plugin.json.example) 复制到仓库外的 `/etc/pilipala/`，分别命名为 `media.env`、`network.xml`、`pilipala.json`。目录由 root 持有，0700。环境文件只放可信、无空白的字面值，每行一项，版本各一次，sh 会加载它。若改目录，所有命令和定时任务统一导出绝对路径 `PILIPALA_DIR`。
2. `media.env`、`media-alert.url` 和 `moviepilot.token` 由 root 持有，0600。后两个文件分别只放一行 HTTPS 文本告警地址和 MoviePilot 的固定 API 密钥，不带引号。密钥在初始化 MoviePilot 后配置。`network.xml` 只需 Jellyfin 可读。`pilipala.json` 给 MoviePilot 的 UID 只读，0600。两个单文件均按只读方式挂载，首次配置期间若在宿主原子替换文件，要重建对应容器使挂载生效。
3. `MEDIA_ROOT` 必须是仓库外、独立、可信、同一文件系统上的实际目录。预建表中的五个子目录和 `jellyfin/config`，避开旧库，禁止软链、嵌套挂载和外部数据库。除 OpenList 以外的数据目录按 `MEDIA_UID:MEDIA_GID` 分配，支持硬链接。`library` 由 MoviePilot 单写。先核对 [网关配置和播放抽查](../README.md#播放抽查) 与 [入库手册](../plugin/README.md)。按样例保持 `OPENLIST_ORIGIN=http://127.0.0.1:5244`，确认 `STRM_PREFIX` 是两类库共同父目录在 9003 下的地址。
4. 同步容器和 LDAP 由身份服务单独维护。填入实际容器名，两者必须在运行，有健康检查时必须健康。同步容器内需有 Python 3.12、可写 `/data`、已有 `MEDIA_CONFIG` 及宿主回环访问能力。升级脚本从不控制这两个容器的生命周期。

```sh
export PILIPALA_DIR=/etc/pilipala
media_compose() {
    docker compose --env-file "$PILIPALA_DIR/media.env" -p pilipala -f deploy/compose.yaml "$@"
}
media_compose config --images
```

先清除当前 shell 中同名的旧版本变量，核对上面命令列出的四个镜像与表格一致。确认端口和防护后执行 `media_compose up -d`，使用独立空配置完成初始化。MoviePilot 显式关闭主程序、资源自动更新和插件热加载。Jellyfin 在控制台的计划任务里清空「更新插件」的启动和定时触发器，对装上的插件单独关闭自动更新，重启复查。[默认触发器](https://github.com/jellyfin/jellyfin/blob/v12.4/Emby.Server.Implementations/ScheduledTasks/Tasks/PluginUpdateTask.cs#L60)包括启动及每 24 小时一次，[单插件开关](https://github.com/jellyfin/jellyfin/blob/v12.4/Emby.Server.Implementations/Updates/InstallationManager.cs#L507)也会参与判断。不要在容器里修改程序。

## 一次性准备合成样本

只在新建、空的专用验收目录操作。示例用安装了 ffmpeg 的工作机生成测试图和声音。每次以本次文件实际大小与 SHA-256 为准，要求 2,000,000 字节至 8 MiB。

```sh
ffmpeg -nostdin -hide_banner -loglevel error -n \
  -f lavfi -i testsrc2=size=960x540:rate=24 \
  -f lavfi -i sine=frequency=440:sample_rate=48000 \
  -t 8 -c:v libx264 -pix_fmt yuv420p -preset veryfast -b:v 3000k \
  -maxrate 3800k -bufsize 3800k -c:a aac -b:a 96k -movflags +faststart clip.mp4
wc -c clip.mp4
sha256sum clip.mp4
```

1. 在账号视图的两类媒体目录共同父目录下，单独建 `_pilipala-check/in` 和 `_pilipala-check/out`。它们都必须在来件、电影、剧集树以外，不被任何监控器或其他人写入。`in` 只放 `clip.mp4` 和一份自制的 UTF-8 `clip.srt`，`out` 保持空。不要用已有影视文件替代。库根示例为 `/media`，样本就在 `/media/_pilipala-check`。
2. 在本地新库单独建立 `library/_pilipala-check/clip.strm`，单行内容为 `STRM_PREFIX` 的值直接拼接 `_pilipala-check/in/clip.mp4`。Jellyfin 给 `/library/_pilipala-check` 建独立测试库，只允许验收人员和普通探测账号查看。先索引这一项，确认仅一个片源且读到了视频编码。给普通观看者只开放所需的电影和剧集库。
3. `pilipala.json` 的 `sample_item` 填这条记录的 32 位小写十六进制 ID，`sample_sha256` 填视频的 64 位小写摘要，`sample_title` 填维护者选定、已确认能刮削的测试标题和年份。该名称只用于临时树中核对真实刮削器，结果不写回正式库。验证 `moviepilot.token` 属于仍有效的管理身份，不在命令行传值。只经本机调用 [MoviePilot 动态路由](https://github.com/jxxghp/MoviePilot/blob/v3.4.0/app/adapters/web/plugin/routes.py#L158)。
4. 手动确认探测账号的播放权限、Range 与挂载正常。夹具校验会额外读少量合成内容和元数据。播放探测仍按每十分钟一次及每日 300 MB 的原限额记账，既往成功、跳过和退避不作本次通过。

## 每周提醒和按需升级

```sh
sh deploy/media-upgrade.sh check
```

这条命令只检查。由运维配置每周一次，例如 `15 9 * * 1 sh /opt/pilipala/deploy/media-upgrade.sh check`，替换为实际路径。对照运行容器与 [Docker Hub](https://docs.docker.com/reference/api/hub/latest/) 官方通道，nginx 取 Alpine，其他取稳定默认通道。用镜像摘要找相同的精确版本标签。首 100 条内找不到、名单异常或请求失败时报告未知并返回非零，不推测版本。通过播放抽查使用的同一告警地址发送固定标签和版本。

升级格式为 `sh deploy/media-upgrade.sh <组件> <版本>`，例如 `sh deploy/media-upgrade.sh openlist v4.2.10`。版本须经逐次审核，不能放入定时任务。先看官方迁移要求、[插件接口](../plugin/README.md#升级时核对)和[网关路由](../gateway/ROUTES.md)，用副本试装，准备旧镜像和私有配置的离线备份。确认备份及迁移空间充足。**先封闭新播放和写入入口**，停投来件，等整理、预读、对账和编辑操作结束，避开定时任务。窗口内保持关闭，含回退期间。脚本的锁只防止本工具和抽查重叠，不能隔离外部请求或回滚其他写者。

1. 命令只收一个组件和精确版本。先核对外部依赖、现用版本、镜像 ID、挂载与端口，再拉候选镜像。保留原服务在线等待下一个抽查名额，至多 600 秒。等待前和停机前均查 `/Sessions`，存在 `NowPlayingItem`、查不到状态或有退避时不切换。
2. 在 `MEDIA_ROOT/backup-组件-UTC时间` 保存版本文件、Compose、网关和插件。只停本次组件，确认正常退出后冷备它的持久目录到 `data/`。nginx 无可写业务库。备份目录限 root 访问，不自动清理。公用媒体库、可再生缓存、云盘、外部账号库、单独挂载的私有配置不在冷备内。冷备失败仅启动原容器。
3. 用 [Compose 单服务重建](https://docs.docker.com/reference/cli/docker/compose/up/)，核对健康、回环和镜像。`POST /api/v1/plugin/Pilipala/check` 只读云盘，临时生成 STRM、字幕、简介和海报，只通知 Jellyfin 刷新已登记的测试项。普通探测账号经网关读该片开头 2 MB。
4. 仅 OpenList、MoviePilot 升级再调用 `POST /api/v1/plugin/Pilipala/roundtrip`。对专属样本执行 `in/clip.mp4 → in/trial.mp4 → out/trial.mp4 → in/trial.mp4 → in/clip.mp4`。检查每次清单和大小，移动前、到达和归位后核对内容。只重复读清单，不重发改名或移动。两条接口都不接受调用者提供的路径。未确认归位就报警，保留 `upgrade.pending` 并拒绝下一次升级。
5. 全部通过才原子替换 `media.env` 并发出结果。确认版本、播放、账号同步、整理和告警后再恢复入口，另做一次经批准的重启验证。

## 失败与撤回

- 脚本失败返回非零。切换后的失败会停止候选，保留其数据在 `failed/`，把冷备 `data/` 改名回原位，用本地旧镜像重建并复查就绪。自动回退会消耗该份冷备，先前做的独立备份仍需保留。告警发送失败看本地退出码和标准错误，成功升级不会因通知失败被撤销。
- 出现 `upgrade.pending` 时保持维护。读取其中的备份目录路径，比对容器镜像、`media.env` 和备份中的版本。若有强杀、返回超时或移不回的可能，先确认后台请求已经结束，检查专用目录中的实际文件和摘要。遇到额外文件、同名冲突或内容不符立即停下。只由维护者在确认无冲突后手工归位，禁止自动重试、覆盖和删除。
- 若自动回退未完成或需人工退回，先用 `media_compose stop 组件` 确认目标已停，保留现有数据到全新目录。核实冷备完整后只恢复这一组件的数据与对应版本行，其他组件保持原样。nginx 只核对网关文件和版本。若 `data/` 已消耗，先确认原目录是否已经归位。用 `media_compose up -d --no-deps --pull never --force-recreate 组件` 启动旧版。若已有新业务写入，先单独核对差异，不能直接覆盖。确认入口、样片、数据和归位状态后才由维护者解除标记。
