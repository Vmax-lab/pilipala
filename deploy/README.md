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

1. 代码目录应只含公开文件，让容器进程能读取 `gateway/` 和 `plugin/`。把 [media.env.example](media.env.example)、[network.xml.example](network.xml.example)、[plugin.json.example](plugin.json.example) 复制到仓库外的 `/etc/pilipala/`，分别命名为 `media.env`、`network.xml`、`pilipala.json`。目录由 root 持有，0700。sh 会加载环境文件，只写可信的字面值，每行一项，版本各一次。值中不留空白，只有可选的 [`CDN_ALSO`](../gateway/ROUTES.md#下载域名) 可以用单引号括起空格分隔的完整域名。时区由 `TZ` 决定，默认 `Asia/Shanghai`。影片资料站不能直连时填 `PROXY_HOST`，只有 MoviePilot 使用。
2. `media.env`、`media-alert.url` 和 `moviepilot.token` 由 root 持有，0600。后两个文件分别只放一行 HTTPS 文本告警地址和 MoviePilot 的固定 API 密钥，不带引号。后者与本次初始化选定的 `moviepilot.api_key` 相同，长度 16 到 256 位，只用英文字母、数字和 `._~-`。`network.xml` 只需 Jellyfin 可读。`pilipala.json` 给 MoviePilot 的 UID 只读，0600。两个单文件均按只读方式挂载，首次配置期间若在宿主原子替换文件，要重建对应容器使挂载生效。
3. `MEDIA_ROOT` 必须是仓库外、独立、可信、同一文件系统上的实际目录。预建表中的五个子目录和 `jellyfin/config`，避开旧库，禁止软链、嵌套挂载和外部数据库。除 OpenList 以外的数据目录按 `MEDIA_UID:MEDIA_GID` 分配，支持硬链接。`library` 由 MoviePilot 单写，其他两个服务只读同一目录。Compose 不自动创建缺失的库根。先核对 [网关配置和播放抽查](../README.md#播放抽查) 与 [入库手册](../plugin/README.md)。按样例保持 `OPENLIST_ORIGIN=http://127.0.0.1:5244`，确认 `STRM_PREFIX` 是电影、剧集和番剧共同父目录在 9003 下的地址。
   接管已有 OpenList 时，先停原实例并冷备。将 `OPENLIST_DATA` 设为它的绝对数据目录，与 `MEDIA_ROOT` 同盘。省略时用 `MEDIA_ROOT/openlist`。目录必须预先存在，禁止两套服务同时打开或把整个上级目录挂进容器。升级和回退只跟随经核实的实际挂载。
4. 同步容器和 LDAP 由身份服务单独维护。填入实际容器名，两者必须在运行，有健康检查时必须健康。同步容器内需有 Python 3.12、可写 `/data`、已有 `MEDIA_CONFIG` 及宿主回环访问能力。升级脚本从不控制这两个容器的生命周期。

配置目录不在 `/etc/pilipala` 时，将下例的 `PILIPALA_DIR` 改为实际目录的绝对路径。所有命令和定时任务都要导出这个变量，包括单独重建一个服务时。若只指定 `--env-file`，Compose 仍会从默认目录挂载配置。找不到 `/etc/pilipala/network.xml` 时，Jellyfin 重建失败，旧容器不受影响。

```sh
export PILIPALA_DIR=/etc/pilipala
media_compose() {
    docker compose --env-file "$PILIPALA_DIR/media.env" -p pilipala -f deploy/compose.yaml "$@"
}
media_compose config --images
```

先清除当前 shell 中同名的旧变量，核对镜像。确认端口和防护后执行 `media_compose up -d`。先不投放来件，不开放播放入口。MoviePilot 首次可能下载约 206 MB 的浏览器内核到 `/config/.browser`，需要几分钟，缓存随配置保留。等待 `curl -fsS http://127.0.0.1:3001/health/ready` 成功再初始化。

## 初始化或续做

仅用于隔离的空 MoviePilot 和 Jellyfin。OpenList 的存储已经连好，先在同一盘准备专用根目录、来件、电影、剧集和番剧子目录。关闭匿名写入和旧整理器，两条目录规则都关监控。备份配置。在受信主机上准备以下两份文件，勿加到 Git，勿把值写进命令、日志或终端历史。

- 将 [setup.json.example](setup.json.example) 复制到 `$PILIPALA_DIR/setup.json`，root 持有，0600。分别填管理员、独立口令、MoviePilot 固定 API 密钥、OpenList 管理令牌及受限账号。`base_path` 不能是根 `/`。另填 LDAP 绑定信息及只匹配获准观看者的过滤条件。明文只用于本机回环。探测账号未创建时留空 `probe_id`，日后填专用普通账号的 32 位 ID 再跑一次，别把此账号交给权限同步。
- 上文的 `pilipala.json` 由 MoviePilot 的 UID 持有。`storage` 选一个固定且未用的 ID，例如 `storage-intake`。路径相对于受限账号的根。新增的 `anime` 和 `movies`、`series` 必须是三个独立的同级目录。示例的 `/library` 和 `/media` 对应下载前缀末尾的 `/library/media/`。先保留 `jellyfin_key` 的示例占位符，验收样本字段稍后填。脚本回填独立的入库密钥，持独占锁对原文件一次写入，内容较短时补空格，同步后回读核对。不要换成账号同步或播放凭据。
- 整理失败和新增待核共用播放告警地址。宿主从 `media-alert.url` 读首行，从 `media.env` 读 `ALERT_FORMAT`，把这两项传入一次性初始化容器。脚本将它们写为 `alert_url` 和 `alert_format`。缺少 HTTPS 地址或格式不在 `text`、`json` 范围内时，复跑会移除这两个键。此时插件只记日志，入库照常。插件启用时读取配置，轮换后请重新加载插件。

从仓库根目录执行。使用 Linux 宿主网络，本地库与私有配置分别单独挂载。标准输入只给初始化进程，标准输出只含电影、剧集、番剧三项观影库 ID。成功后再将这份 `enabled_folders` 列表交给账号同步端，缺少列表时先不要启动同步。

```sh
(
    set -eu
    umask 077
    set +x
    unset ALERT_FORMAT
    . "$PILIPALA_DIR/media.env"
    MEDIA_ALERT_URL=
    file=$PILIPALA_DIR/media-alert.url
    if [ -f "$file" ] && [ ! -L "$file" ] &&
        LC_ALL=C ls -nd "$file" | awk '$1=="-rw-------" && $3=="0" {ok=1} END {exit !(ok && NR==1)}'; then
        IFS= read -r MEDIA_ALERT_URL <"$file" || :
    fi
    export MEDIA_ALERT_URL ALERT_FORMAT
    docker run --rm -i --network host --read-only --user "$MEDIA_UID:$MEDIA_GID" \
      -e MEDIA_ALERT_URL -e ALERT_FORMAT \
      --mount "type=bind,src=$PWD/deploy/setup.py,dst=/setup.py,readonly" \
      --mount "type=bind,src=$PILIPALA_DIR/pilipala.json,dst=/run/secrets/pilipala.json" \
      --mount "type=bind,src=$MEDIA_ROOT/library,dst=/library" \
      python:3.12-alpine python -ISB /setup.py \
      < "$PILIPALA_DIR/setup.json" > "$PILIPALA_DIR/folders.new"
    mv "$PILIPALA_DIR/folders.new" "$PILIPALA_DIR/folders.json"
)
```

[setup.py](setup.py) 用标准库直连三个回环端口，不跟随跳转。首次设管理员，复跑使用已保存的密钥。依次核对以下结果。

1. OpenList [普通用户](https://github.com/OpenListTeam/OpenList/blob/v4.2.2/internal/model/user.go#L38-L64)权限值 56，仅增加上传建目录、改名和移动。已有同名用户的根或权限不符时停止，不重置密码。管理员令牌不交给 MoviePilot。
2. Jellyfin 建电影、剧集、番剧和验收四个库。番剧和剧集均用 `tvshows`。成员同步和 LDAP 使用相同的三项观影库 ID。普通账号在建验收库前收窄全库授权，保留已有的分库限制。指定的普通探测账号只看电影、剧集和验收库。脚本清空 [PluginUpdates 启动及定时触发器](https://github.com/jellyfin/jellyfin/blob/v12.4/Emby.Server.Implementations/ScheduledTasks/Tasks/PluginUpdateTask.cs#L60)，手动更新仍由管理员控制。只安装官方 [LDAP Authentication v24](https://github.com/jellyfin/jellyfin-plugin-ldapauth/tree/v24)，需要能访问官方插件源。首次安装会重启 Jellyfin。回读确认禁止自动开户和修改密码，管理员过滤器为 `_disabled_`。
3. 12.4 [跳过完全空的目录](https://github.com/jellyfin/jellyfin/blob/v12.4/MediaBrowser.Controller/Entities/Folder.cs#L407)，故只在空的本地库新建零字节 `.keep`。首次建库后发一次 `/Library/Refresh`，等本次 `RefreshLibrary` 回到 `Idle` 且成功，复查 `/Library/PhysicalPaths` 四个路径都已登记。扫描超时先等已有任务结束，再重跑。正常复跑不重扫。
4. MoviePilot v3.4.0 列表外层为 `{"success":true,"data":...}`。`ScrapingSwitchs` 的值使用「仅缺失」「跳过」。本地安装走 `GET /plugin/install/Pilipala`，将 `local://Pilipala?path=/opt/pilipala&version=v3` 整体编码为 `repo_url`，`POST /plugin/source/…/install` 会报参数错误。先回读电影和剧集两条规则，确认 `monitor_type` 都为空，再启用插件。只有插件轮询来件，整理时显式传目标根。番剧不用第三条监控规则。按[入库手册](../plugin/README.md)手动运行首次对账，存量不做集中预读。

任何一步报错先保持隔离，核对提示阶段、权限和版本。修好后用原输入重跑，不重新生成账号或密钥。若写入中断导致私有文件损坏，从备份恢复模板并重建挂载，脚本会查找已有同名入库密钥。成功后可离线保管初始化输入。撤回时先停取件和容器，保留各自数据、私有文件和已整理落点。仅在确认没有新写入时恢复原冷备。若不再使用新实例，核对后由管理员撤销专用账号和密钥。

### 从两库改为三库

1. 暂停投片和自动整理，核对在途任务。先备份配置、插件记录和数据库。保持两个旧根、电影与剧集库的 ID、既有观看记录不变。按现有存储视图补 `anime`，先建云端目录，再确认本地对应目录和 `tvshows` 库。新建目录须与验收目录分开。不要在已有实例上重跑空库初始化。
2. 根据 `/Library/VirtualFolders` 的类型和完整路径核准 ID。把番剧加入同步端和 LDAP 的 `EnabledFolders`，由同步端更新受管成员。不改其他受限账号。探测账号仍只给电影、剧集和验收。修改单文件挂载后重建对应容器，读回 ID 和实际可见库。
3. 保持自动监控关闭，核对插件取件任务、一次合成样片和夜间对账。在同一批投放同一集的两个合成版本，逐个核对播放、拖动和外挂字幕。已在库的单集或电影后补版本须由管理员确认。换主条目后，旧进度可能只在原条目上可见。
4. 遇到权限、编号或播放异常就停取件。保留新落点、回执和用户记录。先核对并恢复旧授权与配置，确保待核来件隔离，再决定何时恢复旧入口。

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

1. 在账号视图的三个观影库共同父目录下，单独建 `_pilipala-check/in` 和 `_pilipala-check/out`。它们都必须在来件、电影、剧集和番剧树以外，不被任何监控器或其他人写入。`in` 只放 `clip.mp4` 和一份自制的 UTF-8 `clip.srt`，`out` 保持空。不要用已有影视文件替代。库根示例为 `/media`，样本就在 `/media/_pilipala-check`。
2. 在本地新库单独建立 `library/_pilipala-check/clip.strm`，单行内容为 `STRM_PREFIX` 的值直接拼接 `_pilipala-check/in/clip.mp4`。确认初始化已给 `/library/_pilipala-check` 建好独立验收库，除管理员外只给普通探测账号查看。先索引这一项，确认仅一个片源且读到了视频编码。核对探测账号看不到番剧，主站同步成员能看三个观影库且看不到样片。
3. `pilipala.json` 的 `sample_item` 填这条记录的 32 位小写十六进制 ID，`sample_sha256` 填视频的 64 位小写摘要，`sample_title` 填维护者选定、已确认能刮削的测试标题和年份。该名称只用于临时树中核对真实刮削器，结果不写回正式库。验证 `moviepilot.token` 属于仍有效的管理身份，不在命令行传值。只经本机调用 [MoviePilot 动态路由](https://github.com/jxxghp/MoviePilot/blob/v3.4.0/app/adapters/web/plugin/routes.py#L158)。
4. 手动确认探测账号的播放权限、Range 与挂载正常。夹具校验会额外读少量合成内容和元数据。播放探测仍按每十分钟一次及每日 300 MB 的原限额记账，既往成功、跳过和退避不作本次通过。

## 清理来件空文件夹

入库会把视频和字幕搬走，原文件夹留在来件目录。由运维每天定时运行一次，例如 `40 6 * * * PILIPALA_DIR=/etc/pilipala sh /opt/pilipala/deploy/tidy-incoming.sh /library/media/incoming`，参数是 OpenList 管理员看到的来件目录完整路径。

只移走一天以上没有变动、里面各层都没有文件的文件夹，OpenList 会把它们放进网盘回收站。任何一次列目录失败或不完整，这次就什么都不删。令牌当场从 OpenList 容器取，只经标准输入传递。插件自己的账号仍然不需要删除权限。

## 每周提醒和按需升级

```sh
sh deploy/media-upgrade.sh check
```

这条命令只检查。由运维配置每周一次，例如 `15 9 * * 1 sh /opt/pilipala/deploy/media-upgrade.sh check`，替换为实际路径。对照运行容器与 [Docker Hub](https://docs.docker.com/reference/api/hub/latest/) 官方通道，nginx 取 Alpine，其他取稳定默认通道。用镜像摘要找相同的精确版本标签。首 100 条内找不到、名单异常或请求失败时报告未知并返回非零，不推测版本。使用现有同步容器的本地镜像短暂运行同一份[播放告警发送函数](../README.md#播放抽查)，只发固定标签和版本。容器停止时也可用，镜像须留在本机。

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
