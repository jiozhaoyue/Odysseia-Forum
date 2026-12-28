# 形态 A：本机 / VPS 无 root 常驻（`systemd --user`）

无需 `sudo` 与容器，通过独立用户级单元隔离限流协调器、单写者、Worker、增量发现与只读 API：

1. 将本目录单元文件复制到 `~/.config/systemd/user/` 并按实际路径调整 `WorkingDirectory` / `ExecStart`。
2. 在 `~/.config/odysseia/odysseia.env` 写入环境变量（勿提交进 Git）：
   - `ODY_PROFILE=fast`（多进程）或 `balanced`
   - `ODY_DATA_ROOT=/path/to/external-data`
   - `ODY_SOURCE__GUILD_ID=...`
   - `ODY_SOURCE__CHANNEL_IDS=["..."]`
   - `ODY_DISCORD_BOT_TOKEN=...`
   - `ODY_API_TOKEN=...`
3. 启用服务：
   ```bash
   systemctl --user daemon-reload
   systemctl --user enable --now odysseia-ratelimit odysseia-writer odysseia-worker odysseia-api odysseia-discover.timer
   ```
