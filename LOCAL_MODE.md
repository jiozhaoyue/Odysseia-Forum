# 本地离线只读索引模式（代码与数据严格分离）

## 设计边界

- 本模式**不启用 Bot Gateway**，不需要 Bot Token，不请求任何非 Discord 原生站点或镜像。
- 复用 `starowo/Odysseia-Forum` 的论坛索引模型，同时原生兼容 `odysseia-crawler` 生成的快照 SQLite（`community_thread` / `channel` / `thread_tag` / `attachment_local` / `card`）。
- 复用 `odysseia-crawler` 的 `ODY_DATA_ROOT` 约定与纯标准库 PNG 角色卡解析逻辑（`chara` / `ccv3`）。
- **代码仓零数据**：`.gitignore` 强制排除 `*.db`、`*.sqlite*`、`data/`、`raw/`、`attachments/`、`config.local.json`。
- 默认数据目录位于代码仓之外（`~/.local/share/odysseia-data`），也可通过 `ODY_DATA_ROOT` / `ODY_DB_PATH` 覆盖。
- 历史 Windows 路径前缀不写死在源码里，按需通过 `ODY_LEGACY_PREFIX` 在运行时剥离为 POSIX 相对路径。
- 所有数据库查询以 `mode=ro&immutable=1` 打开，**零写入、零污染源库**。
- 所有预览与下载请求严格锁在 `$ODY_DATA_ROOT` 内，物理阻断 `..`、绝对路径与越界符号链接。

## 启动方式（零第三方依赖）

```bash
# 查看已解析的外部数据根目录与库健康状态
ODY_DATA_ROOT=/path/to/external-data python3 -m src.local_index info

# 启动本地只读索引 Web 站（仅绑定 127.0.0.1）
ODY_DATA_ROOT=/path/to/external-data python3 -m src.local_index serve --port 8765
```

## 运行单元测试

```bash
python3 -m unittest tests.test_local_index -v
```
