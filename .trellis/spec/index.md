# Odysseia-Forum 规范索引

先读本文件，再按需阅读专题规范。所有变更必须保持 `main` 单主干，禁止擅自长期分叉。

## 规范目录

| 文件 | 内容 |
|---|---|
| `architecture-and-sync.md` | 项目方向、三端存储边界（本地全量 / Git 纯文本 / Drive 全量 + 云端轻索引）、全参数动态可调同步与定点全量抓取契约 |
| `../../docs/operations-and-rbac.md` | 多租户鉴权、RBAC 管理员权限矩阵、三层参数配置、实时检测与 Webhook/心跳报警手册 |
| `../../docs/rfcs/headless-indexer-architecture.md` | 无头索引器与适配器边界设计 |
| `../../contracts/schema.logical.json` | 逻辑表结构契约 |
| `../../contracts/api.openapi.json` | HTTP API OpenAPI 契约 |

## 不可协商红线
1. **单主干 `main`**：禁止未授权另开长期功能分支；提交并核对本地与远端 `origin/main` SHA 一致。
2. **云端轻索引 + 全量定点**：云端 Cloudflare D1 只存轻索引与元数据（`threads`/`channels`/`authors`/`thread_tags`/`cards`/`card_versions`/`reviews`/`shortlist`/`thread_pins`/个人数据），严禁把百万级历史楼层灌入 D1；全量楼层与附件由本地全量库承载并按需定点抓取。
3. **三端留存**：全量规范 SQLite 留本地并全量直传 Google Drive；结构化纯文本归档（`archive/odysseia/`）进 Git 且同步 Drive。
4. **零硬编码动态可调**：同步频次（不规律随机抖动区间）、频道集合、认证前缀（Bot/User 双支持）、单轮上限、是否抓活跃/回溯归档、图片开关全部落 D1 `sync_config` 表，支持 `GET/PUT /v1/sync/config` 运行期动态修改。
5. **严禁爬社区第三方网页站**：数据源仅限合法 Discord 接口（Bot/User 双模式可配）或本地离线导入，禁止抓取社区自建网页站。
