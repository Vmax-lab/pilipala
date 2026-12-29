# 本地直放库插件

适配 [MoviePilot v3.4.0](https://github.com/jxxghp/MoviePilot/tree/v3.4.0) 的 OpenList 目录监控。它处理识别、改名和同盘移动。插件在整理完成后和每日对账时读目录和字幕，在本地写 STRM、字幕、海报与简介。仅[升级验收](../deploy/README.md#一次性准备合成样本)会对专用目录里的合成视频执行改名和移动。Jellyfin 只读这个新目录。使用自己生成或已获授权的媒体测试。

## 并排安装

1. 新建独立的试验目录、空的本地库和专用 OpenList 普通用户。账号根目录限制在测试树的共同上级。仅开列目录、内容写入、改名、移动。禁止删除、复制、后台管理、离线下载，检查没有匿名写入及路径特例。OpenList 4.2.2 的[创建目录](https://github.com/OpenListTeam/OpenList/blob/v4.2.2/server/handles/fsmanage.go#L40)与[强制刷新](https://github.com/OpenListTeam/OpenList/blob/v4.2.2/server/handles/fsread.go#L89)都要求内容写入，这个权限还可上传文件，必须隔离目录。不要用管理员令牌。
2. 在 MoviePilot 添加这个 OpenList 存储，使用专用用户名和密码。把[入库配置示例](../deploy/plugin.json.example)放到仓库外的 `/etc/pilipala/pilipala.json`，只供 MoviePilot 进程读，权限 0600。填入该实例的确切存储 ID、相对账号根的绝对路径，以及仅供入库的独立 Jellyfin API 密钥。不要填存储显示名。两类库必须为同级的不同目录，来件目录与两者互不嵌套。Jellyfin 密钥具管理能力，勿发给客户端。
3. 将本目录只读挂到 MoviePilot 的 `/opt/pilipala`，设置 `PLUGIN_LOCAL_REPO_PATHS=/opt/pilipala`。入库配置只读挂到 `/run/secrets/pilipala.json`。持久化 `/config`。把新本地目录在两端都挂为 `/library`，MoviePilot 可写，Jellyfin 只读。使用支持同目录硬链接的本地文件系统。只允许 MoviePilot 的这一份实例写入。Jellyfin 直接读本地目录，不用路径替换。按示例为电影和剧集分别建库，路径为 `/library/Movies`、`/library/Shows`。
4. 两容器使用与网关相同的回环网络。MoviePilot 继承网关的 `STRM_PREFIX`、`CDN_FROM` 和 `CDN_TO`。前缀指向两类库的共同父目录在下载入口的实际路径。例中存储账号的根是下载入口下的 `lab` 时填 `http://127.0.0.1:9003/d/lab/media/`。下载前缀和账号视图必须在试装时核对。不要把入库目录开放给播放器。
5. 目录管理选择同一存储实例、目录监控、移动、重命名、同名永不覆盖。只监控来件树，不监控片库。电影每部单独目录，剧集每部单独目录，分季时用 `Season 01` 这样的层级并保留集号。**关掉该目录自动刮削和媒体服务器自动刷新**，不要再启用旧插件、另一个 STRM 生成器或自动清理。MoviePilot 刮削策略仅开电影 NFO 与海报、电视剧 NFO 与海报、分集 NFO，可加分集缩略图，保留已有内容。采用 `poster.jpg` 或同名 `-poster.jpg`。不要把同一部库注册给其他自动刷新任务。
6. 在整理屏蔽词中单独加入下列一行。它同时拦截单独到达及主视频旁挂的字幕。保留原有的其他过滤规则。

```text
\.(srt|ass|ssa|vtt|sub|idx|sup|mks)$
```

7. 在本地插件市场安装「本地直放库」，启用后检查定时任务中有「直放入库待办」和「直放库对账」。手动运行后者建基线。首次远端目录快照只建基准，来件目录中已有视频须由操作员在 v3 检查后手动整理。之后在独立目录依次放一部测试电影、一集测试剧和一份迟到字幕。核实目标名、大小、字幕、海报、简介及两端播放。全程不要打开删除权限。
8. 撤回时停用新监控和插件，保留配置、待办库、云端落点和本地输出，切回旧入口。云盘已移动的测试文件按整理历史逐个核对。不要让两个整理器同时接管来件，不要清空旧库。

## 运行和诊断

- [目录快照](https://github.com/jxxghp/MoviePilot/blob/v3.4.0/app/monitor/poller.py#L139)建立后，[间隔](https://github.com/jxxghp/MoviePilot/blob/v3.4.0/app/monitor/snapshot.py#L224)按文件数变化，少于 100 个为 5 分钟。建议文件上传完成后再移入来件目录。插件在成功事件入账至少 60 秒后检查目标。每分钟检查本地待办。空闲时不读云盘。
- 先按父目录到子目录刷新并核实名字、类型、非零大小及上报的大小。看不到目标时检查 MoviePilot 系统消息里的期望名和实际文件名。原版可能在[改名失败后继续移动，或先构造目标记录](https://github.com/jxxghp/MoviePilot/blob/v3.4.0/app/modules/filemanager/storages/alist.py#L1050)。若出现冲突，先检查原名、改名后的源目录及目标，勿反复点移动。成功移动后清空目录被拒属预期，宿主[只记日志](https://github.com/jxxghp/MoviePilot/blob/v3.4.0/app/chain/transfer/settlement.py#L765)。
- 核实目标并写好 STRM 后立即通知 Jellyfin 上架并排入预读，不等图文。刮削未完成时保留待办，补齐后再发送一次 Modified，不重复预读。目标或元数据未就绪时，分别在 5 分钟、30 分钟后复查，此后留到对账。列目录失败、下载拒绝、限流和网络异常暂停本批 30 分钟，重启后仍有效。该约束适用于本插件，v3 原生轮询与刮削器内部请求仍由宿主管理。插件数据目录中的 `library.sqlite` 保存待办、字幕指纹、预读和退避状态。不要把它当作宿主数据库手工修改。
- 宿主时区每日 03:20 对账，或手动运行同一个定时任务。仅首次对账把未收到完成事件的既有文件视为存量，避免集中预读。此后发现漏事件的新片也预读。发布后等下一轮按本地完整路径匹配 Jellyfin 记录，平时只查最新 100 项，索引迟到者留给对账。已有视频流就跳过，缺流才直接向 Jellyfin 请求一次 PlaybackInfo。失败或中断等下次对账，先检查有无已保存的流。更新只发给 [Library/Media/Updated](https://github.com/jellyfin/jellyfin/blob/v12.4/Jellyfin.Api/Controllers/LibraryController.cs#L648)，不启动整库刷新。
- 字幕只取 OpenList 给出的两个已配置 HTTPS 域名，最多 8 MiB，不跟跳转，不转发存储令牌。取不到时核对真实下载域名，勿放宽成任意域名。文件名含控制字符、问号、井号、反斜线或有歧义的二次转义路径不入库。保留原件，交由维护者核实。

## 旧功能去向

| 原行为 | 现在的负责方与取舍 |
|---|---|
| CloudLinkMonitor 的挂载监听、定时重扫、目录事件、未稳定文件复查 | v3 RemotePoller、TransferDispatcher、原生历史和目录规则接手，不再依赖挂载探活。原先在挂载盘上等两次 stat 相同改成上游整理完成后等至少一分钟再核实目标。 |
| 关键字、最小体积、隐藏文件、回收站、重复历史、蓝光与分类 | 过滤、识别、剧集匹配、按类整理、失败历史和通知用 v3 内置功能。隐藏目录、缓存及回收站在补漏时也跳过。原盘目录不当作单个可直放视频发布。 |
| 自写重命名、移动、整理消息汇总、重试命令和接口 | 宿主负责。插件不重放移动。原生移动没有 overwrite，同名由 [OpenList 拒绝](https://github.com/OpenListTeam/OpenList/blob/v4.2.2/server/handles/fsmanage.go#L116)。账号无删除权，空目录保留。 |
| CloudStrm 与原发布辅助模块生成 STRM、原子写、清缓存、保留人工版本 | 只在新目录按相对路径生成 UTF-8 单行 URL，逐段转义。临时文件写完同步后用同目录硬链接原子公布，再移除临时名，避免改名覆盖既有文件。出现不同内容时保留现场。 |
| 云端写海报、简介，盲拷 32 MiB 内的任意旁挂文件，六小时检查缺项 | 不再上传或镜像任意内容。对新片和每日缺项仅在本地临时树刮削，按需发布不超过 32 MiB 的图片和 NFO。原有人工图文及字体从原本地库按需核对保留，不批量导入未知文件。 |
| SubsOrganizer 监听、单独字幕、整理记录、版本歧义 | v3 屏蔽字幕，插件随视频查看一次源目录，迟到的按日对账。先精确文件名，再同剧名季集，最后通过 v3 媒体身份与季集匹配。不同片源无法唯一确定就留在原处。 |
| 正文识别、强制轨、双语优先、版本冲突、字幕移动日志 | 保留 ASS、SSA、SRT、VTT 的正文判断，忽略样式，保留 SDH 标志，forced 和 foreign 永不设为默认。双语优先、同档优先 ASS，不同内容留散列后缀版本。只复制，不再需要云端移动日志。图片字幕仍需人工核对。 |
| 半小时全库重发、变更合并、失败待办和重启续跑 | 每日一次和手动对账替代重复扫描。按视频合并，提交前后比对待办代次。进程锁防重叠。异常中断后可能重发一次同路径刷新，不能触发二次移动。 |
| 旧媒体服务器刷新、登录和播放检查 | 由 Jellyfin 单项通知、新片预读、网关与独立播放抽查接手。独立注册和旧服务器写入不进本插件。 |

## 升级时核对

优先使用 `app.sdk` 的插件基类、事件、配置、日志、解析与只读历史查询。以下为 3.4.0 一并发布的类或方法，未承诺跨大版本稳定，升级必须复验。

| 依赖 | 更改时的表现 |
|---|---|
| `app.schemas` 的 FileItem、TransferInfo、EventType 与 TransferComplete 负载 | 目标、存储 ID 或成功标志改变会使完成事件被跳过。用真实事件契约和电影、剧集测试检查。 |
| `Alist(storage_id).list(refresh=True, strict=True)`、`get_stream_url` | 列表参数、分页或地址结构变化会中止本批。该层提供原有专用账号及分页校验，插件不另存云盘凭据。 |
| `Alist.rename`、`Alist.move` | 只用于升级验收的固定样本。重命名与移动分步做，同名移动不让宿主代为重命名。核查参数、返回值、同名拒绝和归位，不确定就停。 |
| `get_api` 路由注册、API Key 验证与返回格式 | 用宿主的真实路由注册器验证无权请求不能访问，正确请求返回样本编号或归位结论。默认路径为 `/api/v1/plugin/Pilipala/`。 |
| `MediaChain.recognize_media`、`ScrapingChain.scrape_metadata` | 身份解析或本地刮削约定改变会使晚到字幕未配对或图文未完成。需核实 .strm 后缀、分季目录、文件名和输出项。 |
| `systemmessage.put`、宿主定时器 CronTrigger | 接口变化影响告警或定时任务注册。复验一次人工触发和一次落点不符。 |

运行 `sh tests/plugin.sh`，用官方镜像、临时卷、断网环境及模拟云盘响应验证。测试不登录云盘或片库。
