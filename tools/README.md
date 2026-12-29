# 从 Emby 4.9 迁移观看记录

先停播放、暂停扫库与目录变更，确认 Jellyfin 12.4 已扫完相同 STRM 树且新账号已建好。备份新库。用可信管理网络和 Python 3.12 执行。不访问视频内容，不迁移账号、凭据和权限。

```sh
python3.12 -ISB tools/import_history.py \
  --emby https://old.example.invalid/emby \
  --jellyfin https://new.example.invalid \
  --library /source/Movies /library/Movies \
  --library /source/Shows /library/Shows \
  --user "$OLD_ID" "$NEW_ID" < "$KEY_INPUT"
```

- 标准输入两行。第一行是 Emby API 密钥，第二行是 Jellyfin API 密钥。用受限管道或仓库外的 0600 文件供给。命令行只传服务根地址、映射和输入重定向。不要把凭据写入地址。
- `--user` 可以重复。两列账号 ID 须一一对应。按 `--library` 成对提供两端 API 看到的绝对库根，同一端各库不能嵌套。
- 默认只预览。按映射序号及条目 ID 核对结果。先按库内相对路径和类型精确匹配，再尝试 IMDb、TMDB、TVDB。剧集需要一致的季号和集号，可用所属剧的编号。多版本、冲突和多对一列为歧义。未匹配与歧义均跳过。
- 确认后在同一命令加 `--apply`。每次写前重新读取目标。已有相同、更新或无法判定新旧的播放记录时跳过。收藏单独存在时只写收藏。剧和季只迁移收藏，观看进度按各集迁移。输出只列条目 ID 和状态，请在受限环境核对。
- 遇到请求失败或写入回执不符就停止。确认原因后可按原参数重跑。计数按绝对值写入。接口没有条件写入，必须保持维护窗口直到抽查完毕。回退时保留新库，恢复旧入口，旧库全程只读。

## 接口与测试

读取 Emby 的 `GET /Users/{id}/Items`。Jellyfin 依照 [ItemsController](https://github.com/jellyfin/jellyfin/blob/v12.4/Jellyfin.Api/Controllers/ItemsController.cs#L1072) 使用 `GET /Items?userId=…` 和 `GET/POST /UserItems/{itemId}/UserData?userId=…`。认证按 [AuthorizationContext](https://github.com/jellyfin/jellyfin/blob/v12.4/Jellyfin.Server.Implementations/Security/AuthorizationContext.cs#L229) 走请求头。

[用户数据更新](https://github.com/jellyfin/jellyfin/blob/v12.4/Emby.Server.Implementations/Library/UserDataManager.cs#L112)直接保存给定字段。两端每秒均为 10,000,000 ticks。已看完或进度达到已知片长时写已看且进度清零，次数不变。其余保留原断点，不套用播放事件的百分比规则。最后播放时间按时区与七位小数比较。

```sh
python3.12 -ISB tests/test_history.py -v
```
