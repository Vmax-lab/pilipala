# 从网页用本机播放器打开

在电影或单集详情页选好版本和字幕，点播放键旁的「本机播放」。Mac 默认用 [IINA](https://iina.io/)，Windows 默认用 [PotPlayer](https://potplayer.tv/)，两边都能选 [mpv](https://mpv.io/installation/)。第一次选择后，浏览器会记住设置。用旁边的下拉按钮修改。只有勾选「以后点播放都用它打开」，原播放键才会改用本机播放器。

- 需要系统已注册播放器协议，并允许浏览器启动应用。浏览器无法确认启动结果，几秒后仍没打开可按页面提示检查安装。无需额外脚本或本机服务。
- IINA 会从 Jellyfin 记录的位置接着放。[IINA 链接处理](https://github.com/iina/iina/blob/develop/iina/AppDelegate.swift#L813-L858)和[选项白名单](https://github.com/iina/iina/blob/develop/iina/AppData.swift#L214-L269)允许传入 `mpv_start`。[mpv](https://github.com/mpv-player/mpv/blob/master/demux/demux_mpv.c#L20-L35) 和 PotPlayer 只传播放地址，可按网页显示的上次位置手动跳转。三者均不传标题或外挂字幕参数。选了可用的外挂文本字幕，可点「下载所选字幕」后拖入播放器。
- **本机播放进度不会自动同步。** 回到网页可点「标为已看完」。需要同步进度请用 [Jellyfin Desktop](clients.md)。

## 启用和退回

默认关闭。按[部署说明](../deploy/README.md)导出 `PILIPALA_DIR`，在仓库外的私有 `media.env` 中设 `LOCAL_PLAYER=on`，用 `openssl rand -hex 32` 单独生成 64 位十六进制随机值填入 `LOCAL_PLAYER_KEY`。缺少有效密钥时功能保持关闭。只需从仓库根目录重建网关并刷新网页。

```sh
docker compose --env-file "$PILIPALA_DIR/media.env" -p pilipala -f deploy/compose.yaml up -d --no-deps --force-recreate nginx
```

退回时改为 `LOCAL_PLAYER=off`，重复上面的命令并刷新。不要记录密钥、完整请求路径或转向地址。播放器历史中的链接最长有效 12 小时，仅限本次版本的影片或所选字幕，请勿分享。网关在内存中暂存原会话，再次请求时复查资格。重建网关会使旧链接失效，已返回的云盘直链按云盘自身期限失效。
