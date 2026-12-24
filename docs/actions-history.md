# 在 GitHub Actions 上采集语音历史

使用包含[手动入口](../.github/workflows/update.yml)的代码分支。命令在仓库根目录执行。下文显式指定 `--ref`，这样在默认分支还使用旧工作流时也能选择新入口。默认的 `verify` 只校验代码和仓内离线样本。仓库维护者手动发起首批，后续批次使用同一分支、代码提交和参数范围。

| task | 处理范围 | 写入 |
|---|---|---|
| `verify` | Ruff、pytest、安妮样本 | 无 |
| `discover` | 按归档核验 GAME 和 LCU，跳过已核验有效项 | 选版表、目录和进度 |
| `backfill` | 从固定归档中选取待处理补丁，逐版核验并生成中文全英雄快照 | 正式服数据、目录、进度和相邻比较 |
| `retry` | 指定单个补丁，重新核验和组装 | 与回填相同 |
| `live` | 当前 NA1 Windows 投放 | 正式服数据与目录 |
| `pbe` | PBE1 当前投放与已采集的最新正式服比较 | 运行摘要和保留一天的 `audio-preview` 预览包，不写 Git 历史 |

## 启动与恢复

```sh
gh workflow run update.yml --ref feat/audio-history-backfill -f task=backfill -f first=10.11 -f last=16.24 -f batch=16 -f chain=true
gh workflow run update.yml --ref feat/audio-history-backfill -f task=retry -f first=16.24 -f last=16.24
```

- `first`、`last` 是固定归档中的补丁号，含两端。取实际候选列表，按数值排序。每个补丁只接纳经核验的同渠道、同区、同平台、同补丁清单对。不能从候选数推断所有版本均可完整分析。
- `batch` 为单次运行的补丁上限。采集约 4 小时后交接，job 超时为 330 分钟。默认 `chain=false`，开启后，有待办才会通过 `workflow_dispatch` 发起下一批。写入任务串行，交接时将发起运行的提交传入 `expected_sha`，代码分支前进后需手动重新启动。
- 手动取消或 runner 意外退出后，使用相同范围重新发起即可。每 32 个归档持久化一次断点，换机按完整清单对、语言、英雄范围、规则修订和当版英雄资料核对。读取错误的归档重新扫描。演练换机时加 `-f pause=true -f chain=true`，首批保存第一组新断点即交接，下一次自动关闭暂停参数。
- `progress.json` 的 `summary` 汇总从 10.11 起的固定归档。`unseen` 尚未处理，`pending` 已配对待采集，`running` 优先恢复，`ready` 已完成。`partial` 保留可核对的事实和未决项。读取失败、缺对及可重试的部分结果会在新补丁之后补采，每版自动尝试最多三次。批内连续三版失败或缺对会停止接力。检查各补丁的 `retry`、`attempts` 和 `issues`。没有自动待办时仍可能存在未决项或缺口。
- Actions 摘要记录每版从创建临时库到发布并回收的时间、压缩包大小、断点恢复数、容器复用数和前后可用磁盘。按秒采样最低可用空间。每个补丁完成后释放临时 Git 库、文本导出、工作目录和清单。保留最多 256 MiB 的压缩分析缓存及固定归档引用，缓存过期不影响已提交数据。开工前可用空间不足 2 GiB 时停止。

查看进度时可以直接读取[进度表](https://github.com/Virace/lol-game-data-snapshot/blob/state/progress.json)，也可以在有仓库读取权限的终端查看摘要。

```sh
gh api 'repos/Virace/lol-game-data-snapshot/contents/progress.json?ref=state' -H 'Accept: application/vnd.github.raw+json' --jq '.summary'
```

## 判断结果

工作流成功表示已完成本次调度、保存了结果或交接了断点。查看 `index.json` 的 `coverage.media` 对照目录项数、取得的容器数、完整媒体数和未知媒体数。皮肤与容器归属另看 `coverage.issues` 以及对应数据提交中的 `audio/zh_CN/issues.jsonl`。有完整媒体但缺少皮肤证据时仍会得到 `partial`，比较时遵守[未决项规则](audio-data-v1.md#比较规则)。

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
