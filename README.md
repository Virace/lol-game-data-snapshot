# lol-game-data-snapshot

从英雄联盟 Windows 清单生成游戏版本列表和按补丁查询的英雄语音历史。正式服使用同一地区的 LCU 和 GAME 清单对，PBE 只保留当前入口。LCU 提供当时的英雄、皮肤和炫彩资料，GAME 提供 BIN 引用、语音容器和 WEM 原件摘要。默认语言为 `zh_CN`。

**直接试用**　仓内的[安妮样本](examples/annie/site/audio-data/v1/index.json)包含 10.11 和 16.24 两份正式服快照。取得这两个压缩包后可以离线比较。包里没有音频、图片、客户端文件或可供试听的音轨。

**Legacy LCU users**　Use [the pinned 16.24 metadata](https://raw.githubusercontent.com/Virace/lol-game-data-snapshot/9a852dedf5c072340f39af78c6648ad5e7190597/metadata.json) and the same commit for [JSON files](https://raw.githubusercontent.com/Virace/lol-game-data-snapshot/9a852dedf5c072340f39af78c6648ad5e7190597/global/zh_CN/v1/champion-summary.json). The old mirror and `update` command are retired in 0.2.0. [Migration notes](#旧版大厅数据).

## 运行离线样本

使用 CPython 3.10 及以上的标准版本和 uv。第一次安装依赖需要可用的包源或本机缓存。以下命令从仓库根目录执行。

```sh
uv sync --locked
uv run --locked lol-game-data-snapshot verify --root examples/annie
uv run --locked lol-game-data-snapshot compare 10.11 16.24 --root examples/annie --summary
```

`summary.originals` 按实际容器中的完整记录统计。安妮样本两端各有 48 条记录，按内容去重后分别有 47 和 48 种，交集为零。`summary.byOwner` 按英雄、皮肤和角色分别累计，共享语音会出现多次。去掉 `--summary` 可查看具体归属、路径、事件和未决记录。

也可把两个 `.json.gz` 路径直接传给 `compare`，此时无需索引、缓存或网络。用 `--output report.json` 将详细报告写入文件并在终端查看摘要。

### 查询皮肤或炫彩的语音

`availability` 分开回答三个问题。该身份有没有 VO 引用，引用的音频库里有没有完整媒体，每个语音单元的事件声明是否齐备。可以试读下面两份正式服样本。

```sh
uv run --locked lol-game-data-snapshot availability tests/fixtures/voices/12.19-Blitzcrank.json.gz --skin-id 53000
uv run --locked lol-game-data-snapshot availability tests/fixtures/voices/15.12-Draven.json.gz --skin-id 119003
```

布里茨 53000 有一条引用，所指的音频库为空。德莱文 119003 仍可关联 80 条完整媒体。两者都缺事件库声明。证据不足时，媒体或事件判断返回 `null`，详见[判断规则](docs/audio-data-v1.md#按身份查询语音)。

也可以从目录按补丁号、`latest` 或 `pbe` 查询，例如 `uv run --locked lol-game-data-snapshot availability 10.11 --root examples/annie --alias Annie --summary`。`--alias` 和 `--skin-id` 均可重复，两类筛选取交集。ID 使用完整的皮肤或炫彩 ID。`--summary` 省略逐个身份的明细。

如果事件库存在但 BIN 事件列表为空，加 `--infer-events` 查看同一快照中的[共享事件证据](docs/audio-data-v1.md#空事件列表的继承)。筛选单个身份时，查询仍会核对快照中的其他来源。

```sh
uv run --locked lol-game-data-snapshot availability tests/fixtures/voices/10.11-Darius-Lucian.json.gz --infer-events --skin-id 236003 --skin-id 122010
```

卢锡安 236003 的原始 `eventCount` 仍为 0，`eventInheritance` 另列母皮肤 236000、佐证身份 236018 和 42 个事件的摘要。德莱厄斯 122010 只有专属单元得到佐证，基础单元存在冲突，整体标为 `partial`。

同一事件库可能对应多份不同的 BIN 声明。10.11 格雷福斯的基础皮肤和 104025 各有 10 个事件，只有 2 个 ID 相同。104025 还声明了专属语音库。104001 只有与基础皮肤相同的一个语音单元，查询会给出 `base-context` 和来源 104000。推断只用快照元数据，不下载游戏资源。

```sh
uv run --locked lol-game-data-snapshot availability tests/fixtures/voices/10.11-Graves.json.gz --infer-events --skin-id 104001
```

## 生成自己的目录

运行数据默认保存在忽略跟踪的 `.audio-history/`。各子命令接受 `--help`。相同 `--root` 使用相同语言、英雄范围和正式服地区。样本目录供只读使用。

### 接入游戏版本列表

LAU 和 Web 后端共用 [versions.json](https://lauw.oogoo.top/audio-data/v1/versions.json)。本机后端请求完整的 HTTPS 地址，线上 WASM 后端同源读取 `/audio-data/v1/versions.json`。工作台展示当前后端提供的候选。站点根目录的 `/versions.json` 记录网站装配版本。

选版只需要这一个 JSON。每个补丁给出 GAME、LCU 双 ID，实际构建和配音由后端在检测时确认。见[字段与缓存](docs/audio-data-v1.md#工作台选版表)和[独立更新与回读](docs/actions-history.md#发布游戏版本列表)。

### 只生成选版表

LAU 和 Web 两个后端共用的选版数据是 [`versions.json`](examples/annie/site/audio-data/v1/versions.json)。下面两次刷新共用一个独立目录，仅核验清单对及构建，不扫描英雄语音。

```sh
uv run --locked lol-game-data-snapshot refresh --root .audio-history/pairs --pairs-only --patch 10.11 --patch 16.24
uv run --locked lol-game-data-snapshot refresh --root .audio-history/pairs --pairs-only --current pbe
```

每次保存目录都会同步生成 `<root>/site/audio-data/v1/versions.json`。每项只有 `patch`、`gameId`、`lcuId`，缺失和过期的清单对不入表。尚无快照时，完整索引中的语音状态为 `pending`。详见[选版表契约](docs/audio-data-v1.md#工作台选版表)。

已有完整索引时，运行 `uv run --locked lol-game-data-snapshot versions --root .audio-history` 即可离线补建并打印该库的选版表。将 `--root` 换成已有库的路径即可，命令不重新核验远端、不读取语音包。整库 `verify` 要求表存在且与索引一致，也会核验索引引用的所有包。缺表或错表时先用 `versions` 修复，再运行 `verify`。单独核验压缩包无需选版表。

### 生成语音快照

```sh
uv run --locked lol-game-data-snapshot list --patch 10.11 --patch 16.24
uv run --locked lol-game-data-snapshot refresh --patch 10.11 --patch 16.24 --alias Annie
uv run --locked lol-game-data-snapshot refresh --current pbe --alias Annie
uv run --locked lol-game-data-snapshot compare latest pbe --summary
uv run --locked lol-game-data-snapshot timeline --summary
```

- `list` 只读取[固定归档](https://github.com/Morilli/riot-manifests/tree/6f3882ccb145a6ac5fafee2dd53d241276ff95e4/LoL/NA1/windows)的候选记录。省略 `--patch` 可列出所有候选，不下载 RMAN。
- `refresh` 只处理显式指定的补丁或 `--current live`、`--current pbe` 中的一个。正式服默认 NA1，可指定 `--region`。重复传入 `--patch` 组成一批，逐个保存核验结果。`--pairs-only` 也会固定范围，准备稍后分析安妮时应同时传 `--alias Annie`，省略别名表示全部英雄。
- 重复传入 `--alias` 选择多个英雄。`--all-champions` 会读取整个补丁的目标语言，可能传输数 GiB。请给全量任务单独指定 `--root`。`--language` 默认 `zh_CN`，其他语言的覆盖以当版清单为准。
- 再次运行同一批次会复核来源、跳过同规则下完好的就绪包并重试未决项。`--rebuild` 强制重新组装快照，仍会复用有依据的缓存。`--cache` 可单独指定缓存位置，`--workers` 默认 6。
- 查看[预读和特殊皮肤的归属证据](docs/audio-data-v1.md#规则-3-的预读与归属证据)时，使用同一规则生成两端。例如对照同版副本可用 `refresh --root .audio-history/lux --patch 15.17 --alias Lux --alias Ruby_Lux`。此例仍有未确认的归属，返回 1，已保存的 `partial` 包可查看 `issues`。
- `latest` 始终指向此目录里补丁号最大的正式服清单对。它没有快照时会提示状态。`timeline` 只比较目录中相邻的正式服采样，另列已知缺口，无法推断未采集的热修。

普通命令向标准输出写 UTF-8 JSON，日志写到标准错误。成功返回 0。核验失败、批次有缺口或请求的分析未就绪返回 1，其他已完成的补丁保留。参数解析错误返回 2。`verify` 检查已有数据的一致性，允许目录包含明确登记的缺口。

分批执行时检查 `refresh` 的 `results[]`。无有效清单对时看 `gap`。有 `entry` 时同时检查 `error` 和 `entry.coverage.status`，重扫失败可能保留上一次就绪的包。可单独重试失败的 `--patch`。目录被其他任务更新时，本次写入会停止，重试前须重新读取目录。`stats` 统计本次清单和 Bundle 读取、容器复用等信息，不含历史归档下载和当前投放查询。

### 本地文件和离线边界

```sh
uv run --locked lol-game-data-snapshot probe --game 0B0F3C271A92C902 --lcu B7BB62282C6C68D2
uv run --locked lol-game-data-snapshot refresh --patch 16.24 --alias Annie --game-dir "D:/Riot Games/League of Legends/Game"
```

`probe` 的两个参数分别接受 16 位清单 ID 或本地 `.manifest` 路径。它检查 RMAN、Windows 特征和实际构建，手填的渠道、地区只作上下文，不写入可信目录。仅有 RMAN 仍需读取包含构建信息的 Bundle。`--bundles DIR` 使用本地 `<16 位大写 ID>.bundle`。`--offline` 禁止访问归档和 CDN，清单验证需有本地 Bundle，归档模式还需已有归档和清单缓存。

`--game-dir` 从给定目录下的 `DATA/FINAL/Champions/` 尝试读取本地 WAD。现有文件必须逐分片匹配所选清单。缺少文件时走已配置的 Bundle 来源。这里只读客户端文件。

### 接入和维护

```sh
uv run --locked lol-game-data-snapshot serve --root examples/annie
```

打开 [本地选版表](http://127.0.0.1:8765/audio-data/v1/versions.json) 即可查看两个正式服补丁。要验证语音快照读取，可在另一个终端用 Node 24 及以上版本运行 `node scripts/read-audio-data.mjs http://127.0.0.1:8765 10.11 16.24`。浏览器可将 [ES 模块](scripts/read-audio-data.mjs)接入同源页面。接口、状态、缓存键和文本归档见[语音历史数据契约 v1](docs/audio-data-v1.md)。

```sh
uv run --locked lol-game-data-snapshot export 16.24 .audio-history/text/16.24 --root examples/annie
uv run --locked lol-game-data-snapshot pack .audio-history/text/16.24 .audio-history/16.24.json.gz
uv run --locked lol-game-data-snapshot verify .audio-history/16.24.json.gz
```

`export` 仅接收正式服，目标目录须为空或尚不存在。`verify` 读取摘要目录中的包时会自动检查地址。验证拷出的单个包可加 `--sha256` 和预期的压缩摘要。日常检查使用以下命令。

```sh
uv run --locked ruff check
uv run --locked ruff format --check
uv run --locked pytest -q
```

### GitHub Actions 分批回填

[手动入口](.github/workflows/update.yml)默认运行只读校验。选择 `discover` 可分批核验正式服清单对，选择 `backfill` 采集 NA1 Windows 全英雄中文语音历史。`first` 和 `last` 都包含在内。以下示例只检查一个补丁的待办，有新结果时写入远端 `data` 和 `state` 分支。

```sh
gh workflow run update.yml --ref main -f task=backfill -f first=16.24 -f last=16.24 -f batch=1
```

`batch` 控制单次运行最多处理多少个补丁，`chain=true` 允许后续运行接力。进度见 `state` 分支的 `progress.json`，按版本取数据提交用 `revisions.json`，相邻比较见 `timeline.json`。日常 `live-pairs` 只核验清单对，当前正式服的语音快照由 `live` 生成。断点恢复、未决项和离线回读见[运行说明](docs/actions-history.md)。本地 CLI 不推送 Git。

## 旧版大厅数据

原 `global/{language}/v1/` 与根 `metadata.json` 保留原格式。迁移时核对的最后一份旧快照是 OC1 16.24，LCU `02E01938AE89B069`，提交 [9a852de](https://github.com/Virace/lol-game-data-snapshot/commit/9a852dedf5c072340f39af78c6648ad5e7190597)。旧读取方请把 `main` 换成所需提交的完整 SHA。更早版本可从 [metadata.json 历史](https://github.com/Virace/lol-game-data-snapshot/commits/9a852dedf5c072340f39af78c6648ad5e7190597/metadata.json)查找。

```text
https://raw.githubusercontent.com/Virace/lol-game-data-snapshot/9a852dedf5c072340f39af78c6648ad5e7190597/metadata.json
https://raw.githubusercontent.com/Virace/lol-game-data-snapshot/9a852dedf5c072340f39af78c6648ad5e7190597/global/{language}/v1/{entry}
```

旧语言目录为 `default` 和 `zh_CN`。旧快照只能说明对应的大厅资料版本，不能据此给历史 GAME 补配 LCU。
