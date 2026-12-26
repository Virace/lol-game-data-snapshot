# 本机验证同源语音快照

这套预览把[语音历史 v1](../../docs/audio-data-v1.md) 的目录与压缩包放到本机 Worker 的 R2 绑定，选版表仍由独立静态资源提供。它只监听回环地址，进程结束后本机桶失效。无需 Cloudflare 账号。现有版本表工作流及部署配置不加载这套预览。

## 准备候选

在仓库根目录运行。用 uv 同步锁定依赖，Node 使用 24 或更高版本。示例用仓内安妮样本。全英雄联调时，把 `examples/annie` 换成包含 `site/` 的源库，确保所选对象都已按[对应修订](../../docs/actions-history.md#从-git-数据提交回读)还原。

```powershell
uv sync --locked
uv run --locked python scripts/snapshot_candidate.py build examples/annie .tmp/two 10.11 16.24
uv run --locked python scripts/snapshot_candidate.py check .tmp/two
```

构建只接受指定的不同正式服补丁。源目录的核验身份、分析规则及覆盖信息保持原样，`partial` 仍表示有缺口。候选不带 PBE 或其他补丁的缺口，不包含音频。输出目录必须尚不存在。缺件、损坏、来源不符、过期、未完成分析或混合规则都会中止构建。新对象全部回读通过后才写入 `audio-data/v1/index.json`。两条命令输出的目录 SHA-256 应一致。

候选本身只含目录和所选对象。不要从这份缩小的目录重建工作台选版表。第二个站点目录使用已有的[版本表静态产物](../../docs/actions-history.md#发布游戏版本列表)，只包含 `_headers` 和 `audio-data/v1/versions.json`。如果只想试用样本，且本地没有待发布的版本表，可运行以下命令。它会覆盖本机 `.tmp/versions-worker/site` 中的选版表。

```powershell
uv run --locked python scripts/version_site.py prepare examples/annie/site/audio-data/v1
```

## 启动和切换

使用 Miniflare 5.20261217.1。已有该版本时可直接让 `NODE_PATH` 指向包含 `miniflare` 的模块目录。否则可在项目临时目录准备依赖。

```powershell
npm install --prefix .tmp/preview-tools --no-package-lock --no-save miniflare@5.20261217.1
$env:NODE_PATH = (Resolve-Path .tmp/preview-tools/node_modules).Path
node deploy/snapshots/preview.mjs .tmp/two .tmp/versions-worker/site 8787
```

保留终端，在另一个终端用现有读端核验。

```powershell
node scripts/read-audio-data.mjs http://127.0.0.1:8787 10.11 16.24
```

浏览器联调时由工作台本机站点反向代理 `/audio-data/v1/` 到上述回环地址。不重写路径、重定向到其他源或转换正文。保留 ETag、If-None-Match 与 304。快照使用 `application/gzip`，不得加 `Content-Encoding`。也可以只挂载候选的 `index.json` 和 `snapshots/` 两个路径，保留工作台原有选版表。普通静态挂载不提供下述在线切换保护。

切换前用 `build` 另建候选。在预览终端输入新站点目录路径并回车，路径不加引号。仅此本机输入可切换，HTTP 只接受 GET、HEAD。输入 `exit` 退出。

- 每次切换重新核验候选。按压缩摘要复用已核验的对象，缺失或损坏的对象用候选修复。先写对象、回读长度和摘要，再一次替换桶内的 `active` 记录。失败时上一份记录保持有效，未引用的对象不可见。
- 首次载入保留源目录修订，后续切换递增或采用更高的源修订。旧目录移除的对象在同一进程中保留 900 秒的读取窗口。已发布对象缺失或损坏时返回 503，未发布及过期路径返回 404。
- 要回退，在同一终端输入上一份完整候选的路径，核对新修订、两端来源及选版表。已退出时从保留的候选重新启动。每次启动都需要重新读取候选。

## 线上启用前

当前预览没有线上写入或部署入口。启用前需单独确认发布范围、两站的同源路由、私有存储绑定、只读与发布权限隔离、并发写入保护和存储保留期。维持静态选版表独立更新，避免既有部署覆盖快照入口。先在目标环境逐件核验，再切换目录，回读 ETag、原始 gzip 和站点原有入口。线上资源用量和时延应在相应环境实测。保留上一个 Worker 版本、目录和旧对象，失败时先暂停切换并恢复上一个已核验的完整组合。
