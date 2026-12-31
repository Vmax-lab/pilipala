# 从网页用本机播放器打开

在电影或单集详情页选好版本和字幕，点播放键旁的「本机播放」。在整部剧或某一季的页面也能点，打开的是 Jellyfin 播放键会放的那一集：剧为接下来该看的一集，季为第一集没看过的，用默认版本和默认字幕，页面会写明是第几集。想换版本或字幕，进单集页再点。Mac 默认用 [IINA](https://iina.io/)，也可改选 [Plezy](https://plezy.app/)；Windows 默认用 [PotPlayer](https://potplayer.tv/)；两边都能选 [mpv](https://mpv.io/installation/)。第一次选择后，浏览器会记住设置。用旁边的下拉按钮修改。只有勾选「以后点播放都用它打开」，原播放键才会改用本机播放器。

- 需要系统已注册播放器协议，并允许浏览器启动应用。浏览器无法确认启动结果，几秒后仍没打开可按页面提示检查安装。无需额外脚本或本机服务。
- IINA 和 mpv 打开的是一个合并地址（[EDL](https://github.com/mpv-player/mpv/blob/master/DOCS/edl-mpv.rst)），里面有片名、影片和所选的外挂文本字幕，字幕自动选中。PotPlayer 只传影片地址，字幕可点「下载所选字幕」后拖进去。
- IINA 会从 Jellyfin 记录的位置接着放，并选中网页上选的字幕。这两项属于[允许从链接传入的选项](https://github.com/iina/iina/blob/v1.5.0/iina/AppData.swift)，在同一个 IINA 窗口里会留到下一个文件，自己打开别的文件时如从中间开始，退出 IINA 重开即可。[mpv](https://github.com/mpv-player/mpv/blob/master/demux/demux_mpv.c#L20-L35) 和 PotPlayer 可按网页显示的上次位置手动跳转。
- Mac 还可以选免费的 [Plezy](https://plezy.app/)：它本身是 Jellyfin 客户端，观看进度会自动同步，从 2.24.0 起[支持杜比视界](https://github.com/edde746/plezy/issues/2521)，包括没有 HDR10 底层的版本。全景声要在它的设置里打开音频直通。第一次用要先在 Plezy 里选 Jellyfin，填本站地址，用快速连接登录。网页只把服务器和条目编号传给 Plezy，不会带网页上选的版本和字幕，需要在 Plezy 里自己选。
- 只有杜比视界、没有 HDR10 底层的版本，[IINA 还不支持](https://github.com/iina/iina/issues/3573)，颜色会偏绿偏紫，网页会提示可改用 Plezy。
- **IINA、mpv 和 PotPlayer 的本机播放进度不会自动同步。** 回到网页可点「标为已看完」。需要同步进度，Mac 可选 Plezy，或改用 [Jellyfin Desktop](clients.md)。

## 启用和退回

默认关闭。按[部署说明](../deploy/README.md)导出 `PILIPALA_DIR`，在仓库外的私有 `media.env` 中设 `LOCAL_PLAYER=on`，用 `openssl rand -hex 32` 单独生成 64 位十六进制随机值填入 `LOCAL_PLAYER_KEY`。缺少有效密钥时功能保持关闭。只需从仓库根目录重建网关并刷新网页。

```sh
docker compose --env-file "$PILIPALA_DIR/media.env" -p pilipala -f deploy/compose.yaml up -d --no-deps --force-recreate nginx
```

退回时改为 `LOCAL_PLAYER=off`，重复上面的命令并刷新。不要记录密钥、完整请求路径或转向地址。播放器历史中的链接最长有效 12 小时，仅限本次版本的影片或所选字幕，请勿分享。网关在内存中暂存原会话，再次请求时复查资格。重建网关会使旧链接失效，已返回的云盘直链按云盘自身期限失效。
