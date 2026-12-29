# 本地直放库插件

适配 [MoviePilot v3.4.0](https://github.com/jxxghp/MoviePilot/tree/v3.4.0)。插件 1.2.0 每五分钟读取一次 OpenList 来件。电影、普通剧和番剧逐文件调用宿主的手动整理接口。番剧预览必须与裁决逐字相同。电影和普通剧先按站点模板预览，核对作品、季集、库根、层级、扩展名及已有目录，保留落点再预览一次，逐字相同才提交。附加内容只在已核实的正片目录下按原名移动。核实落点后在本地写 STRM、字幕、海报与简介。Jellyfin 只读这个目录。使用自己生成或已获授权的媒体测试。

## 并排安装

1. 新建独立的试验目录、空的本地库和专用 OpenList 普通用户。账号根目录限制在测试树的共同上级。仅开列目录、内容写入、改名、移动。禁止删除、复制、后台管理、离线下载，检查没有匿名写入及路径特例。OpenList 4.2.2 的[创建目录](https://github.com/OpenListTeam/OpenList/blob/v4.2.2/server/handles/fsmanage.go#L40)与[强制刷新](https://github.com/OpenListTeam/OpenList/blob/v4.2.2/server/handles/fsread.go#L89)都要求内容写入，这个权限还可上传文件，必须隔离目录。不要用管理员令牌。
2. 在 MoviePilot 添加这个 OpenList 存储，使用专用用户名和密码。把[入库配置示例](../deploy/plugin.json.example)放到仓库外的 `/etc/pilipala/pilipala.json`，只供 MoviePilot 进程读，权限 0600。填入该实例的确切存储 ID、相对账号根的绝对路径，以及仅供入库的独立 Jellyfin API 密钥。不要填存储显示名。三个库的根 `movies`、`series`、`anime` 必须为同级的不同目录，来件目录与三者互不嵌套。Jellyfin 密钥具管理能力，勿发给客户端。
3. 将本目录只读挂到 MoviePilot 的 `/opt/pilipala`，设置 `PLUGIN_LOCAL_REPO_PATHS=/opt/pilipala`。入库配置只读挂到 `/run/secrets/pilipala.json`。持久化 `/config`。把新本地目录在两端都挂为 `/library`，MoviePilot 可写，Jellyfin 只读。使用支持同目录硬链接的本地文件系统。只允许 MoviePilot 的这一份实例写入。Jellyfin 直接读本地目录，不用路径替换。按示例为电影、剧集和番剧分别建库，路径示例为 `/library/Movies`、`/library/Shows`、`/library/Anime`。后两个库均按剧集设置。
4. 两容器使用与网关相同的回环网络。MoviePilot 继承网关的 `STRM_PREFIX`、`CDN_FROM` 和 `CDN_TO`。前缀指向三个库的共同父目录在下载入口的实际路径。例中存储账号的根是下载入口下的 `lab` 时填 `http://127.0.0.1:9003/d/lab/media/`。下载前缀和账号视图必须在试装时核对。不要把入库目录开放给播放器。
5. 保留电影、剧集两条目录规则。同一存储实例、移动、重命名、同名永不覆盖。**两条监控全部关闭**，逐条回读。先核清旧任务和在途回执，再启用插件。番剧由插件指定目标根。电影每部单独目录，剧集每部单独目录，分季时用 `Season 01` 这样的层级并保留集号。**关掉该目录自动刮削和媒体服务器自动刷新**，不要再启用旧插件、另一个 STRM 生成器或自动清理。MoviePilot 刮削策略仅开电影 NFO 与海报、电视剧 NFO 与海报、分集 NFO，可加分集缩略图，保留已有内容。采用 `poster.jpg` 或同名 `-poster.jpg`。不要把同一部库注册给其他自动刷新任务。
6. 在整理屏蔽词中单独加入下列一行。它同时拦截单独到达及主视频旁挂的字幕。保留原有的其他过滤规则。

```text
\.(srt|ass|ssa|vtt|sub|idx|sup|mks)$
```

7. 在本地插件市场安装「本地直放库」，启用后检查定时任务「直放取件」「直放入库待办」「直放库对账」。先运行对账建存量基线，再放测试电影、普通剧、番剧与迟到字幕。核实云端路径、大小、本地字幕、海报、简介和两端播放。来件中已有的视频也会自动取件。全程不要打开删除权限。
8. 撤回时停用插件，保持监控关闭，保留配置、待办库、云端落点和本地输出，切回旧入口。云盘已移动的测试文件按整理历史逐个核对。不要让两个整理器同时接管来件，不要清空旧库。

## 运行和诊断

- 候选先比对原名和别名，再读取入围作品的季表。多于五页时，原名带年份就按年份重查并核实宿主识别，否则先待核。筛选后仍超过二十部时可查看宿主已识别的候选。上游资料不全会自动重试，连续等待超过一天首次提醒，转入待核时另行提醒。
- 整包列完，连续两轮大小和时间一致，才核作品与季集。同一批多个明确版本可以一起收入。已有正片的后到版本须管理员逐条选择。自动预览中断会复查后重来，人工预览中断须重新确认。提交后超时、改名中断或回执不明时保留现场，不重发。插件停用时不会发起新移动。宿主已接收的请求仍可能完成。
- 管理员在插件待核页选择作品和季集，预览后逐条确认。确认时重新核对原件、版本和目标。可以留着不收。忽略只对当前文件指纹生效，原件仍参与物理重名核对。另一版本收下后，正在看的进度可能从头开始。可选记住同一发行组在本季的编号方式。预览列出范围、下一集和本次会另外复核的每个去处。首件落点核实后才生效，清单中的其他文件仍逐一复判和预览。默认季表的旧单集编号、范围或播出日不符时停下。撤销只影响以后。结果不明的先核原整理历史及源、改名中间位置和目标，不能从待核页重发。
- 本地待办每分钟检查，正片核实落点至少 60 秒后发布。新增待核与整理失败由插件合并提醒，不附片名和路径。
- 先按父目录到子目录刷新并核实名字、类型、非零大小及上报的大小。看不到目标时检查 MoviePilot 系统消息里的期望名和实际文件名。原版可能在[改名失败后继续移动，或先构造目标记录](https://github.com/jxxghp/MoviePilot/blob/v3.4.0/app/modules/filemanager/storages/alist.py#L1050)。若出现冲突，先检查原名、改名后的源目录及目标，勿反复点移动。成功移动后清空目录被拒属预期，宿主[只记日志](https://github.com/jxxghp/MoviePilot/blob/v3.4.0/app/chain/transfer/settlement.py#L765)。
- 核实目标并写好 STRM 后立即通知 Jellyfin 上架并排入预读，不等图文。刮削未完成时保留待办，补齐后再发送一次 Modified，不重复预读。目标或元数据未就绪时，分别在 5 分钟、30 分钟后复查，此后留到对账。列目录失败、下载拒绝、限流和网络异常暂停本批 30 分钟，重启后仍有效。刮削器内部请求仍由宿主管理。插件数据目录中的 `library.sqlite` 保存取件意图、核实记录、待核、记忆、提醒、待办、字幕指纹、预读和退避状态。不要把它当作宿主数据库手工修改。
- 宿主时区每日 03:20 对账，或手动运行同一个定时任务。首次对账只接收电影和普通剧的既有存量，避免集中预读。后续只补登记过的落点，未核实的新路径不发布。发布后等下一轮按本地完整路径匹配 Jellyfin 记录，平时只查最新 100 项，索引未到时每分钟再查，STRM 生成超过 15 分钟仍未入索引才留给对账。已有视频流就跳过，缺流才直接向 Jellyfin 请求一次 PlaybackInfo。云盘每个账号每秒只允许取一次下载链接，并发排队超过网关 8 秒会收到 504。插件在同一把进程锁内逐片预读，每次请求前至少等一秒。第一次读失败或中断，半小时后先复查视频流，仍缺才补读一次。再次失败留到下次对账，重启不清除等待记录。更新只发给 [Library/Media/Updated](https://github.com/jellyfin/jellyfin/blob/v12.4/Jellyfin.Api/Controllers/LibraryController.cs#L648)，不启动整库刷新。
- 字幕只取 OpenList 给出的两个已配置 HTTPS 域名，最多 8 MiB，不跟跳转，不转发存储令牌。取不到时核对真实下载域名，勿放宽成任意域名。目标名含控制字符、问号、井号、反斜线或有歧义的二次转义路径不入库。来件名允许空格后的井号加一至四位发行号。保留原件，交由维护者核实。
- 新下载的 SRT、ASS、SSA、VTT 字幕严格解码。UTF-16、GB18030 和开头有多份 BOM 的 UTF-8 转成带一个 BOM 的 UTF-8，保留内容和换行。无 BOM 的 UTF-16 依靠文件头交替出现的 ASCII 和空字节辨认。原本正常的 UTF-8 按原字节保存。解码失败时保留原字节并记警告。对账用转换后的内容比对，不重写已有字幕或云盘原件。

## 旧功能去向

| 原行为 | 现在的负责方与取舍 |
|---|---|
| CloudLinkMonitor 的挂载监听、定时重扫、目录事件、未稳定文件复查 | 插件读取整包快照，核实稳定后调用宿主预览，提交后另核落点。 |
| 关键字、最小体积、隐藏文件、回收站、重复历史、蓝光与分类 | 过滤、识别、剧集匹配、按类整理、失败历史和通知用 v3 内置功能。隐藏目录、缓存及回收站在补漏时也跳过。原盘目录不当作单个可直放视频发布。 |
| 自写重命名、移动、整理消息汇总、重试命令和接口 | 正片交宿主整理，附加内容仅按原名移动。插件不重放移动。原生移动没有 overwrite，同名由 [OpenList 拒绝](https://github.com/OpenListTeam/OpenList/blob/v4.2.2/server/handles/fsmanage.go#L116)。账号无删除权，空目录保留。 |
| CloudStrm 与原发布辅助模块生成 STRM、原子写、清缓存、保留人工版本 | 只在新目录按相对路径生成 UTF-8 单行 URL，逐段转义。临时文件写完同步后用同目录硬链接原子公布，再移除临时名，避免改名覆盖既有文件。出现不同内容时保留现场。 |
| 云端写海报、简介，盲拷 32 MiB 内的任意旁挂文件，六小时检查缺项 | 不再上传或镜像任意内容。对新片和每日缺项仅在本地临时树刮削，按需发布不超过 32 MiB 的图片和 NFO。原有人工图文及字体从原本地库按需核对保留，不批量导入未知文件。 |
| SubsOrganizer 监听、单独字幕、整理记录、版本歧义 | v3 屏蔽字幕，插件随视频查看一次源目录，迟到的按日对账。先精确文件名，再同剧名季集，最后通过 v3 媒体身份与季集匹配。不同片源无法唯一确定就留在原处。 |
| 正文识别、强制轨、双语优先、版本冲突、字幕移动日志 | 保留 ASS、SSA、SRT、VTT 的正文判断，忽略样式，保留 SDH 标志，forced 和 foreign 永不设为默认。双语优先、同档优先 ASS，不同内容留散列后缀版本。只复制，不再需要云端移动日志。图片字幕仍需人工核对。 |
| 半小时全库重发、变更合并、失败待办和重启续跑 | 每日一次和手动对账替代重复扫描。按视频合并，提交前后比对待办代次。进程锁防重叠。异常中断后可能重发一次同路径刷新，不能触发二次移动。 |
| 旧媒体服务器刷新、登录和播放检查 | 由 Jellyfin 单项通知、新片预读、网关与独立播放抽查接手。独立注册和旧服务器写入不进本插件。 |

## 升级时核对

插件声明 `supports_storage_instances = True`，[事件投递](https://github.com/jxxghp/MoviePilot/blob/v3.4.0/app/application/plugin/storage.py#L78)保留存储实例 ID。只处理指定实例的来件与落点。升级时用两个同类型的编号存储跑通原版事件分派器，确认只有指定实例会进入待办。

优先使用 `app.sdk` 的插件基类、事件、配置、日志、解析与只读历史查询。以下为 3.4.0 一并发布的类或方法，未承诺跨大版本稳定，升级必须复验。

| 依赖 | 更改时的表现 |
|---|---|
| `MetaInfoPath(force_video=True)` 和 `MediaChain.recognize_media` | 核主身份 media_source、media_id，标题、首年、季号和多集。辅助编号缺失不应改变主身份。 |
| `TmdbApi.search.movies(year=…)`、`tv_shows(release_year=…)` | 多于五页时核实年份检索、原始候选和最终作品身份。 |
| `TmdbApi.search.multi` | 逐页核 page、total_pages、total_results 和完整候选，缺页或超限时禁止从部分结果选片。 |
| `TmdbApi.movie.details`、`tv.details` | 核标准名、别名、译名、首年、类型、出品地和默认季列表。 |
| `TmdbApi.season_obj.details` | 逐季核集数、原单集 ID、集名和日期，含零季。 |
| `TmdbApi.tv.episode_groups`、`tv.group_episodes` | 核原分组位置和所有单集 ID，不能把合播缩成一集。 |
| `settings.PORT`、`API_V1_STR`、`API_TOKEN` | 只向实例回环地址发请求，沿用宿主 X-API-KEY 及文件管理授权，禁止在 URL 和日志中带凭据。 |
| `POST /api/v1/transfer/manual`、`ManualTransferItem` | 单一 fileitem，预览与提交仅 preview 不同。核 data.items 中来源、类型、季集、完整目标、跳过标志及逐文件状态，accepted 仍须对账。 |
| `ChainEventType.TransferRename` | 两次核 source_item、source_path、根目录和 rename_dict 的 __meta__、__mediainfo__。仅对本次番剧补模板缺少的发行标签，不干预其他整理。 |
| `Alist.create_folder`、`move_item` | 仅用于正片所属的附加内容。保持文件名，核源已离开且目标真实存在，不能只信返回对象。 |
| `EventType.TransferFailed` | 核存储、来源和失败事件去重，和新增待核合并提醒。 |
| `get_page`、`get_render_mode`、`get_api` | 验证 Vue 资源、bear 路由及 get_current_active_superuser，普通用户不能读写待核。 |
| Jellyfin 12.4 `GET /Items?Fields=Path,MediaSources,MediaStreams` | 核同一集每个片源的实际 ID、路径及各自的视频流。 |
| Jellyfin 12.4 `GET /Items/{实际片源 ID}/PlaybackInfo` | 多版本逐源预读，不能以首个片源代替。 |
| `app.schemas` 的 FileItem、TransferInfo、EventType 与 TransferComplete 负载 | 目标、存储 ID 或成功标志改变会使完成事件被跳过。用真实事件契约和电影、剧集测试检查。 |
| `Alist(storage_id).list(refresh=True, strict=True)`、`get_stream_url` | 列表参数、分页或地址结构变化会中止本批。该层提供原有专用账号及分页校验，插件不另存云盘凭据。 |
| `Alist.rename`、`Alist.move` | 只用于升级验收的固定样本。重命名与移动分步做，同名移动不让宿主代为重命名。核查参数、返回值、同名拒绝和归位，不确定就停。 |
| `get_api` 路由注册、API Key 验证与返回格式 | 用宿主的真实路由注册器验证无权请求不能访问，正确请求返回样本编号或归位结论。默认路径为 `/api/v1/plugin/Pilipala/`。 |
| `MediaChain.recognize_media`、`ScrapingChain.scrape_metadata` | 身份解析或本地刮削约定改变会使晚到字幕未配对或图文未完成。需核实 .strm 后缀、分季目录、文件名和输出项。 |
| `systemmessage.put`、宿主定时器 CronTrigger | 接口变化影响告警或定时任务注册。复验一次人工触发和一次落点不符。 |

运行 `sh tests/plugin.sh`，用官方镜像、临时卷、断网环境及模拟云盘响应验证。测试不登录云盘或片库。
