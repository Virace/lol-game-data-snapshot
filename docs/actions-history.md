# 在 GitHub Actions 上采集语音历史

在仓库根目录使用[手动入口](../.github/workflows/update.yml)。默认的 `verify` 只校验代码和仓内离线样本。下文以 `main` 为例。仓库维护者手动发起首批，后续批次使用同一分支、代码提交和参数范围。启用 `VERSIONS_AUTO` 时，正式服任务成功后还会触发[选版表发布](#发布游戏版本列表)。

| task | 处理范围 | 写入 |
|---|---|---|
| `verify` | Ruff、pytest、安妮样本 | 无 |
| `discover` | 按归档核验 GAME 和 LCU，跳过已核验有效项 | 选版表、目录和进度 |
| `backfill` | 从固定归档中选取待处理补丁，逐版核验并生成中文全英雄快照 | 正式服数据、目录、进度和相邻比较 |
| `retry` | 指定单个补丁，重新核验和组装 | 与回填相同 |
| `live` | 当前 NA1 Windows 投放 | 正式服数据与目录 |
| `live-pairs` | 只核对当前 NA1 Windows 清单对，跳过未变化的有效对 | 变化时更新 `state`，不生成语音包 |
| `pbe` | PBE1 当前投放与已采集的最新正式服比较 | 运行摘要和保留一天的 `audio-preview` 预览包，不写 Git 历史 |

## 启动与恢复

```sh
gh workflow run update.yml --ref main -f task=backfill -f first=10.11 -f last=16.24 -f batch=16 -f chain=true
gh workflow run update.yml --ref main -f task=retry -f first=16.24 -f last=16.24
```

- `first`、`last` 是固定归档中的补丁号，含两端。取实际候选列表，按数值排序。每个补丁只接纳经核验的同渠道、同区、同平台、同补丁清单对。不能从候选数推断所有版本均可完整分析。
- 分析规则升级后，`discover` 和 `live-pairs` 仍复用来源未变的有效清单对，保留原快照及规则号。需要[规则 3 的片段与归属证据](audio-data-v1.md#规则-3-的预读与归属证据)时，用 `backfill` 重扫所需范围。规则 2 的分析缓存与断点不会命中。相邻两版的规则一致后才恢复该段比较。
- `batch` 为单次运行的补丁上限。采集约 4 小时后交接，job 超时为 330 分钟。默认 `chain=false`，开启后，有待办才会通过 `workflow_dispatch` 发起下一批。写入任务串行，交接时将发起运行的提交传入 `expected_sha`，代码分支前进后需手动重新启动。
- 手动取消或 runner 意外退出后，使用相同范围重新发起即可。每 32 个归档持久化一次断点，换机按完整清单对、语言、英雄范围、规则修订和当版英雄资料核对。读取错误的归档重新扫描。演练换机时加 `-f pause=true -f chain=true`，首批保存第一组新断点即交接，下一次自动关闭暂停参数。
- `progress.json` 的 `summary` 汇总从 10.11 起的固定归档。`unseen` 尚未处理，`pending` 已配对待采集，`running` 优先恢复，`ready` 已完成。`partial` 保留可核对的事实和未决项。读取失败、缺对及可重试的部分结果会在新补丁之后补采，每版自动尝试最多三次。批内连续三版失败或缺对会停止接力。检查各补丁的 `retry`、`attempts` 和 `issues`。没有自动待办时仍可能存在未决项或缺口。
- Actions 摘要记录每版从创建临时库到发布并回收的时间、压缩包大小、断点恢复数、容器复用数和前后可用磁盘。按秒采样最低可用空间。每个补丁完成后释放临时 Git 库、文本导出、工作目录和清单。保留最多 256 MiB 的压缩分析缓存及固定归档引用，缓存过期不影响已提交数据。开工前可用空间不足 2 GiB 时停止。

查看进度时可以直接读取[进度表](https://github.com/Virace/lol-game-data-snapshot/blob/state/progress.json)，也可以在有仓库读取权限的终端查看摘要。

```sh
gh api 'repos/Virace/lol-game-data-snapshot/contents/progress.json?ref=state' -H 'Accept: application/vnd.github.raw+json' --jq '.summary'
```

## 日常增量与预览

1. 启用自动更新后，每六小时运行的 `live-pairs` 只更新当前正式服清单对。新补丁或双 ID 变化时，先在 `index.json` 登记 `pending`，选版表即可使用。查看当前补丁的 `progress.json` 条目，固定归档的 `summary` 不含归档外的新补丁。
2. 需要当前语音包时，维护者运行 `gh workflow run update.yml --ref main -f task=live`。已有同源、同规则快照且没有可重试项时跳过。新来源按 NA1 实际清单核验目录、基础 BIN 与语音 WAD，复用内容身份一致的分析结果。完成后核对 `revisions.json`、覆盖状态及 `timeline.json` 中的相邻区间。
3. 需要对照当前预览时，用 `task=pbe`。最新正式服过期、尚无包或使用旧规则时先运行 `live`，预览不会退到上一补丁。预览产物只保留一天。后续运行可复用已清除清单和英雄资料目录的分析缓存。即使补丁号一致，转正也要重新核验正式服双清单并生成正式服快照。PBE 不写入 `data`、`state` 或历史时间线。

已采集的最新补丁暂时缺侧时，该行标记过期，从选版表和相邻比较中撤下。`state` 分支的 `inflight/<补丁>-pair.json` 暂存原采集记录和区间。原快照恢复后取回采集记录，区间须两端快照仍一致才能恢复。来源变更时重新采集。指定归档补丁执行 `retry` 时，若重建包与已登记的摘要相同，只补算缺失的相邻比较，不重复提交数据。

## 判断结果

工作流成功表示已完成本次调度、保存了结果或交接了断点。查看 `index.json` 的 `coverage.media` 对照目录项数、取得的容器数、完整媒体数和未知媒体数。皮肤与容器归属另看 `coverage.issues` 以及对应数据提交中的 `audio/zh_CN/issues.jsonl`。有完整媒体但缺少皮肤证据时仍会得到 `partial`，比较时遵守[未决项规则](audio-data-v1.md#比较规则)。

## 发布游戏版本列表

独立静态 Worker `lau-data` 通过 `lauw.oogoo.top/audio-data/v1/*` 提供[选版表](https://lauw.oogoo.top/audio-data/v1/versions.json)。工作台和 WASM 仍由 `lauw` 部署。两个 Worker 各自更新，根目录 `/versions.json` 只记录站点装配信息。此处不公开完整索引、PBE 历史或语音包。

### 本地准备和回读

从同一个 `state` 提交取两个文件。以下 PowerShell 命令只读取远端，在本地准备静态目录。需已安装本仓依赖和 GitHub CLI。

```powershell
$ref = gh api repos/Virace/lol-game-data-snapshot/branches/state --jq .commit.sha
if ($LASTEXITCODE -or $ref -notmatch '^[0-9a-f]{40}$') { throw '无法固定 state' }
$dir = ".tmp/versions-worker/$ref"
New-Item -ItemType Directory -Path $dir -Force | Out-Null
foreach ($file in 'index.json', 'versions.json') {
    Invoke-WebRequest "https://raw.githubusercontent.com/Virace/lol-game-data-snapshot/$ref/$file" -OutFile "$dir/$file"
}
uv run --locked python scripts/version_site.py prepare $dir --compare
if ($LASTEXITCODE) { throw '准备失败' }
uv run --locked python scripts/version_site.py check
```

`prepare` 离线核对实际表和同修订索引，只向 `.tmp/versions-worker/site/` 写选版表与 `_headers`。加 `--compare` 读取公网并报告字节是否变化。加 `--pbe` 在线核验 PBE1 当前双清单，仅合入本次产物，预览缺失或核验失败时输出 null。`check` 要求公网与本次产物一致，核对 GET、HEAD 和条件 304。尚未发布的变化会导致此检查失败。

### 更新与回退

- [版本表工作流](../.github/workflows/versions.yml)默认只比对。启用发布前，在快照仓 `production` 环境设置 `CLOUDFLARE_ACCOUNT_ID` 变量和 `CLOUDFLARE_API_TOKEN` 密钥，使用限于 `lau-data` 的部署权限，限制为 `main`。首次路由由[独立配置](../deploy/versions/wrangler.jsonc)维护。日常发布使用 Wrangler 4.177.0 的 `versions upload` 与 `versions deploy`，不修改路由、DNS 或主站。
- 在 `main` 上手动选择 `publish=true` 可发布现有 `state`。采用仓库变量 `VERSIONS_PBE=true` 才检查当前预览，默认 `pbe: null`。可选预览准备超过 5 分钟时，工作流改用空预览重新准备。默认内容相同跳过上传。切换版本前再次检查代码和数据提交，变化时须以最新提交重新运行。
- 更换令牌后如需验证写权限，在 `main` 上手动运行 Game versions，同时勾选 `publish` 和 `republish`（`gh workflow run versions.yml --ref main -f publish=true -f republish=true`）。工作流重新核验清单，即使内容相同也会部署新 Worker 版本。确认发布步骤成功、Worker 版本已切换且公网回读通过。单选 `republish` 仍只比对，定时任务不使用此选项。
- 仓库变量 `VERSIONS_AUTO=true` 开启每 6 小时的 `live-pairs` 和 `main` 上正式服采集成功后的发布。清单对变化先登记 `pending`，语音分析另行运行。当前投放与历史归档双 ID、构建相同且规则一致时保留原快照来源。未取得当前补丁时停止本轮，能确定补丁的缺侧登记缺口、排除过期行。已知补丁的清单修订也会反映在表中。
- 回读失败时先检查运行记录中的 state、内容摘要及 Worker 部署版本。需要回退时先暂停自动发布，获准后只回退 `lau-data` 到上次核验通过且预览仍有效的版本。预览已失效时用核验过的正式服数据重发空预览。按对应修订重新 `check` 并核对主站根清单。

## 从 Git 数据提交回读

`state` 保存 `versions.json`、`index.json`、`progress.json`、`revisions.json` 和 `timeline.json`。先固定同一个 `state` 提交，再从 `revisions.json` 按补丁查 `commit` 和压缩包的 `sha256`。该提交指向 `data` 分支历史中的一份[规范文本快照](audio-data-v1.md#维护格式与回退)。分支顶端是最近一次写入，补采早期版本时不能用它代表最新补丁。目录中给出的是重建后的对象地址，仓库没有部署对应的 HTTP 服务。

以下 PowerShell 示例将一份历史快照还原到独立目录，使用同一提交的代码及运行环境可以核对压缩字节。运行前确认本地有生成器及锁定依赖。

```powershell
$patch = '16.24'
$state = (gh api repos/Virace/lol-game-data-snapshot/branches/state --jq .commit.sha)
$map = gh api "repos/Virace/lol-game-data-snapshot/contents/revisions.json?ref=$state" -H "Accept: application/vnd.github.raw+json" | ConvertFrom-Json
$entry = $map.$patch
if (-not $entry.commit) { throw '该补丁尚未生成可读快照' }
$dir = ".audio-history/readback/$($entry.commit)"
if (Test-Path -LiteralPath $dir) { throw '请使用新的回读目录' }
git clone --no-checkout --filter=blob:none --single-branch --branch data --depth=1 https://github.com/Virace/lol-game-data-snapshot.git $dir
if ($LASTEXITCODE) { throw '未取得数据仓库' }
git -C $dir fetch --depth=1 origin $entry.commit
if ($LASTEXITCODE) { throw '未取得对应补丁提交' }
git -C $dir checkout --detach $entry.commit
if ($LASTEXITCODE) { throw '未能检出数据' }
uv run --locked lol-game-data-snapshot pack $dir "$dir.json.gz"
if ($LASTEXITCODE) { throw '重建快照失败' }
uv run --locked lol-game-data-snapshot verify "$dir.json.gz" --sha256 $entry.sha256
```

比较两份已校验的压缩包时直接运行 `compare LEFT.json.gz RIGHT.json.gz --summary`。相邻区间的汇总保存在 `timeline.json`，缺少快照的区间不推断增删。需要详细归属时按对应提交重建两端。

当前预览下载后解压到独立目录，可用 `uv run --locked lol-game-data-snapshot verify --root DIR` 校验，再用 `uv run --locked lol-game-data-snapshot compare latest pbe --root DIR --summary` 查看对比。`DIR` 指向包含 `site/` 的目录。包内只有两个端点和索引，不含语音或客户端原件。
