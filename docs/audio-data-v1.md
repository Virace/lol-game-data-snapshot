# 语音历史数据契约 v1

LAU 与 Web 后端使用同一份选版数据 `versions.json`。工作台展示当前后端提供的候选。语音历史比较另用完整的 `index.json` 和所选两端的压缩包。比较已有的两个包无需访问 Riot、GitHub、缓存或其他补丁。试听和音频导出仍需按当时的 GAME 来源取得媒体。

## 工作台选版表

公网只提供[工作台选版表](https://lauw.oogoo.top/audio-data/v1/versions.json)。LAU 从本机服务请求完整 HTTPS 地址，WASM 在站点内请求 `/audio-data/v1/versions.json`。Python 使用 `urllib` 时设置应用自己的 `User-Agent`，默认的 `Python-urllib` 在该站可能收到 403。下文的完整索引和语音包使用本地服务或独立样本。

`GET` 返回 UTF-8 JSON，支持 `HEAD`。响应带 `Cache-Control: no-cache` 和 `ETag`。缓存完整且已校验时，将上次的标签原样放进 `If-None-Match`，包括可能的 `W/` 前缀和引号。304 复用对应正文，200 校验整表后替换。不要按文件长度、行数或最后一个补丁号判断变化。[正式服样本](../examples/annie/site/audio-data/v1/versions.json)展开如下。

```json
{
  "live": [
    {"patch": "10.11", "gameId": "0B0F3C271A92C902", "lcuId": "B7BB62282C6C68D2"},
    {"patch": "16.24", "gameId": "71598DE0893FA296", "lcuId": "02E01938AE89B069"}
  ],
  "pbe": null
}
```

- `live` 按数字主次版本升序，每个正式服补丁最多一项。`pbe` 为同样结构的单个当前预览项，没有有效预览时为 `null`。两个渠道允许同号。
- 每项的三个字段均为字符串。`patch` 用于展示，两个 ID 各为 16 位大写十六进制，保留前导零。消费方按原值使用 `gameId` 和 `lcuId`。例如，工作台可以将两者填入双清单入口再检测。版本表只给出候选，实际配音、打开和播放分别由消费端核实。
- 仅列核验通过且未标记 `stale` 的完整清单对。缺口和过期证据留在 `index.json`。语音分析状态不影响选版，`--pairs-only` 得到的 `pending` 项也可选。版本表不表示某种配音可用或已有比较结果。
- `{"live":[],"pbe":null}` 是有效空表。列表不可用时保留手填和原会话。区分渠道及双 ID，同一补丁仅 LCU 改变也要重新检测新组合，不能将原会话、收藏或历史记录自动改配到另一组清单。

用 [`refresh --pairs-only`](../README.md#只生成选版表) 即可生成。已有库可用 `versions --root DIR` 从完整目录离线重建，无需快照或缓存，也不会修改目录修订和回滚点。

`verify --root DIR` 先核对实际的 `versions.json` 与索引，再校验索引引用的包。缺表、文件损坏或内容不符都会失败，本机 `serve` 的选版请求此时返回 503。修复前仍可独立读取完整索引和语音包。早期只有索引和包的样本可先在副本上运行 `versions` 补表。单包校验、文本重建和回滚备份都不依赖当前选版表。

## 最小接入

[安妮样本](../examples/annie/site/audio-data/v1/index.json)只覆盖 NA1 Windows 的 `zh_CN`。`aliases` 为 `["annie"]`。样本不携带 PBE 指针，避免将一次预览固化为可查询的历史。运行 [本地生成命令](../README.md#生成自己的目录)可在独立目录增加当前 PBE。

| 补丁 | GAME ID 和构建 | LCU ID 和构建 | 压缩字节 | 完整记录 / 独立内容 |
|---|---|---|---:|---:|
| 10.11 | `0B0F3C271A92C902` · 10.11.3233164 | `B7BB62282C6C68D2` · 10.11.3222991 | 4,882 | 48 / 47 |
| 16.24 | `71598DE0893FA296` · 16.24.8469498 | `02E01938AE89B069` · 16.24.8485056 | 10,436 | 48 / 48 |

本机端可从仓库根目录用 `uv run --locked python` 执行以下代码。`Library` 参数指向含 `site/` 的父目录。打开新会话前保留两侧 ID、构建、渠道和语言，全部校验成功再替换原会话。

```python
from pathlib import Path

from lol_game_data_snapshot.compare import compare_snapshots
from lol_game_data_snapshot.library import Library, find_entry

library = Library(Path("examples/annie"))
index = library.read()
left = library.load(find_entry(index, "10.11"))
right = library.load(find_entry(index, "16.24"))
report = compare_snapshots(left, right)
print(report["summary"]["originals"])
```

浏览器端将 [read-audio-data.mjs](../scripts/read-audio-data.mjs) 和 `/audio-data/v1/` 挂到同一站点，以下示例从模块所在目录导入。需支持 Fetch、Web Crypto 和 DecompressionStream。内置 `serve` 仅提供数据路由，未托管页面或脚本。可在本机按 [Node 示例](../README.md#接入和维护)独立核对读取流程。

```js
import {readIndex, readEndpoints, select} from "./read-audio-data.mjs";

const index = await readIndex();
const entry = select(index, "16.24");
if (entry.stale) console.warn("上次核验", entry.verifiedAt);
const [left, right] = await readEndpoints(index, "10.11", "16.24");
console.log(left.pair.game.id, right.pair.lcu.id);
```

`readEndpoints` 返回解压后的两份快照。省略选择器时取 `latest` 和 `pbe`。浏览器模块处理传输和来源一致性，比较语义以 [compare.py](../src/lol_game_data_snapshot/compare.py) 和下文为准。

## 版本目录

`GET /audio-data/v1/index.json` 返回 UTF-8 JSON。使用 `Cache-Control: no-cache` 和 `ETag` 重新验证。根字段如下。

| 字段 | v1 约束 |
|---|---|
| `schemaVersion`、`revision` | 格式为整数 1。目录每次切换产生新修订号。对象身份以压缩摘要为准 |
| `scope` | `{language, aliases}`，首个清单对尚未接纳时可为 `null`。语言形如 `zh_CN`。别名转小写、去重、排序，空数组表示全部英雄 |
| `live` | 同一地区按数字补丁号严格升序排列，每个补丁最多一项。`latest` 取最后一项，即使它尚在分析 |
| `pbe` | `null` 或一个当前预览项。始终以 `pbe` 选择。同号正式服和预览彼此独立 |
| `gaps` | 未能核验的槽位。包含 `channel, platform, region, patch, side, reason, failures, checkedAt`。`side` 为 `game / lcu / both`。未能发现当前补丁时 `patch` 可为 `null` |

### 每个已核验项

- `pair` 包含 `channel`（`live` 或 `pbe`）、`platform`（`windows`）、`region`、`patch`、`game` 和 `lcu`。两侧各有 `id, build, sources`。ID 为 16 位大写十六进制字符串，前导零有效。`build` 为三段数字字符串，LCU 四段版本的末段补齐四位后并入第三段。两侧主次版本相同，修订可不同。`sources` 保存去重后的投放或归档记录及清单 URL，仅供追溯。
- `verification` 固定为 `verified`。`discoveredAt, verifiedAt` 是 UTC 时间。`failures` 保留选择期间已知的失败候选。`stale: true` 表示刷新失败后仍指向上一次核验过的来源，应展示原核验时间。新对通过核验后，即使尚未完成分析也要切换来源并移除旧包地址。
- `scope` 与目录一致。`rulesRevision` 表示事实提取与判定规则，当前为 3。规则 1、2 的旧包仍可读取和重建，仓内安妮样本保留规则 2。仅允许比较规则相同的两端。仅复核同一对清单时保留已有包，生成新规则的结果需重新扫描目标范围，旧断点与分析缓存自动失效。完成分析尝试后记录 `dataRevision` 及 `generator.{version,commit}`。`commit` 标识生成器代码，源码状态不确定时为 `null`。
- `coverage.status` 和清单核验独立。只有 `ready` 或 `partial` 带 `snapshot` 描述符。`coverage.catalog` 统计英雄、皮肤、炫彩和资料问题。`coverage.media` 统计 `archives, readArchives, entries, containers, sharedContainers, references, matchedReferences, complete, preload, unknown`。`coverage.issues` 为问题条数。无包时依状态可仅有 `status`，条目可附 `error` 或 `issues`。

| 分析状态 | 读端处理 |
|---|---|
| `pending` | 可以打开两侧来源，等待分析。保留所选版本 |
| `unavailable` | 该 GAME 未提供目标语言的英雄 WAD |
| `failed` | 分析失败或未取得容器，显示原因，允许重试 |
| `partial` | 可读取已知事实，标明缺口。未决部分不能认定为删除或无变化 |
| `ready` | 所声明范围通过覆盖检查。单英雄试点的结论只适用于此试点 |

历史候选使用固定提交的同区归档，当前投放使用 Riot patchline 及同区版本集。核验时检查 RMAN、请求 ID、文件类型、Windows 特征、实际构建。GAME 按已验证的最高数字构建选择，LCU 优先与 GAME 完整构建相同，其次选同补丁最高数字构建。同一构建存在多个 ID 时需要唯一的同区投放证据，无法消歧就登记缺口。`probe` 手填的地区只表示调用者提供的上下文。

## 读取和校验快照

1. 从同一目录修订选择两个已核验项。核对 `schemaVersion`、`rulesRevision`、平台和 `scope`。分别保留渠道、地区和两侧 ID，禁止用补丁号作为跨渠道缓存键。
2. `snapshot` 含 `url, bytes, sha256, schemaVersion, rulesRevision`。只接受同源固定路径 `/audio-data/v1/snapshots/{sha256}/{language}.json.gz`。摘要为 64 位小写十六进制。`GET` 返回 `application/gzip`，无 `Content-Encoding`。缓存策略为 `public, max-age=31536000, immutable`。本地服务也支持 `HEAD` 和 `If-None-Match`。
3. 按原始压缩字节检查长度和 SHA-256，解压一次，解析 UTF-8 JSON。核对包内格式、规则、完整 `pair`、`scope` 和 `coverage` 与该目录项一致。有目录时下载两个不同端点只需两次对象请求。
4. 任一步失败就保留原会话。重新取得目录后也要按原来源核对，不能把旧收藏或进行中的读取自动切到另一对。比较缓存以有序的左右压缩摘要及规则修订为键。

### 包内记录

包顶层含 `schemaVersion, rulesRevision, pair, scope, coverage` 和以下五个数组。所有 64 位标识符均保留字符串形式。包中没有外部字典、二进制原件、运行时间或物理偏移。

| 数组 | 内容与关联方式 |
|---|---|
| `champions` | 同版 LCU 的 `id, alias, name, defaultName`、称号和 `skins[].chromas[]`。名称可为空。保留可用的 `contentId` 和关联基础对象的 ID。关联对象须同时核对数字 ID 与内容 ID |
| `archives` | 每个目标语言 WAD 的 `path, alias, entries`。条目签名为 `pathHash, length, storedLength, type, subchunks, duplicate, checksum`。哈希和非空校验值为 16 位大写十六进制。重复条目保留次数 |
| `references` | 每条 BIN 声明保留 `championId, skinId, alias, skinNumber, bin, archive, language, category, role, declared, path, pathHash, match, eventCount, eventsSha256, unitSha256`。`skinId` 可指向皮肤或炫彩。无法确认的对象或路径留空 |
| `containers` | 以 `archive, pathHash` 关联目录。记录 `kind`（`bnk / wpk / unknown`）、逻辑字节 `length, sha256` 和 `media`。可带 `version, bankId, eventCount, prefetch, issues`。碰到重复键保留每条记录，不能按键覆盖 |
| `issues` | `code` 和相关的归档、声明、候选、对象或失败原因。即使有可用原件也应展示未覆盖范围 |

- 从规则 2 起，同版 LCU `questSkinInfo.tiers` 中具有独立 ID 的形态放入 `skins`，用 `questParentId` 标识外层皮肤。与外层 ID 相同的首个形态只计一次。例如 16.24 萨勒芬妮的 147002、147003 都来自 147001。仅凭关联英雄存在同号炫彩，不能给缺少自身资料的 BIN 补配皮肤。
- 有效语言取外层 WAD。按 BIN 声明在本包检查目标语言与 `en_US` 两种路径，逐条核对唯一命中。`match` 为 `local` 或 `en_US` 时才有可用路径。`unsupported, missing, duplicate, ambiguous, conflict` 均保留未决证据。安妮在 10.11 命中 `zh_CN`，在 16.24 命中 `en_US`，两份均为中文包。
- `role` 为 `audio, events, other`。按 `archive, pathHash` 唯一匹配容器，同一容器可由多个角色或皮肤引用。`eventsSha256` 标识事件声明，`unitSha256` 还包含路径，用于识别同一 BIN 内的声明单元。
- `media[]` 保留十进制字符串 `id`、字节数 `length`、原件 `sha256` 和 `state`，可带 `declaredLength`。`complete` 表示 RIFF 声明与记录边界吻合。`preload` 需要 BNK 短段和同单元事件预读证据。其余 `unknown`，读不到原件时摘要可为 `null`。同号记录不合并。完整性无法证明可解码、声优身份或听感变化。
- `--alias` 会从同版默认及本地化名单筛选同名详情，再核实共享关系。两个名单都异名的关联对象可能不在这个小范围内。完整资料核对使用 `--all-champions`。

### 规则 3 的预读与归属证据

BNK 132、134 中非静音、源 ID 非零、流类型为 1 的 Sound 提供预读声明。其他版本沿用解析器的预读查询。短段必须比 RIFF 声明长度短，在同一 WAD、同一 BIN 的同一声明单元内，路径均明确，音频 BNK 和事件 BNK 各自唯一，且事件库明确预读该媒体 ID。缓存保留短段原始状态，每次按当版声明重新判断。10.11 的 Urgot 皮肤 6001 有一条 1,287 字节的预读和一条同号的 21,100 字节完整记录。两条记录分开保存，同号本身不能证明前缀关系。

下表的诊断随本次扫描范围而定。候选可用于定位原声明，不增加 `references`、`matchedReferences` 或已归属皮肤数。保留所有匹配项，只有一个候选也不能据此填入缺失的 `skinId`。

| `issues[].code` | 可核对的证据 |
|---|---|
| `unassigned-container` | `matchingBanks` 列出同次扫描中另一 WAD 已确认的 `archive, path, category, role, championId, skinIds`。两端目录键均唯一，且 `pathHash, kind, length, sha256` 全部相同。列出的皮肤只代表另一包的实际引用。例如同时扫描 15.17 的 Ruby_Lux 和 Lux 可定位六个副本，仍无法确认 Ruby_Lux 调用了哪一套语音 |
| `unknown-skin` | `matchingBankSkinIds` 仅列同一角色内，所有音频分组的类别、路径、事件名与事件哈希均一致且语音路径命中的已知皮肤或炫彩。16.24 的 Jade_Soraka 64 号与 60016063 匹配，Jade_TwistedFate 35 号有四个匹配项 |
| `missing-voice-declaration` | `championId, skinId` 取同版 LCU 已确认身份，缺失时为 `null`。炫彩可带 `chromaParentId`。`bankUnits` 保留实际类别与路径。路径全为音效时，`reason` 区分带 VO 分组的 `vo-category-with-sfx-paths` 和 `sfx-only`。即使母皮肤有 VO，也不把它计成炫彩自身的声明 |
| `unrecognized-skin-bin` | BIN 已读出，解析器未将其识别为皮肤。读取或解析失败仍记作 `unreadable-bin` |

本地化 WAD 成功打开且目录为空时，归属诊断可带 `emptyArchive: true`。缺失或读取失败的 WAD 不带这个标记。空目录仅说明本版该语言包没有条目。

## 按身份查询语音

CLI 的 `availability` 和 Python 的 [`assess_voices`](../src/lol_game_data_snapshot/availability.py) 从一份已核验快照计算结果。可以对上文 `Library.load` 读出的快照直接查询。

```python
from lol_game_data_snapshot.availability import assess_voices

report = assess_voices(left, aliases=["Annie"], skin_ids=[1000, 1001])
for owner in report["owners"]:
    print(
        owner["skinId"],
        owner["hasReferences"],
        owner["hasCompleteMedia"],
        owner["eventDeclarationsComplete"],
    )
```

每个 `owner` 对应同版目录里的一个 `(championId, skinId)`，包括炫彩。只统计已确认归属的本语言 VO 引用。共享库、母皮肤和其他归档的候选都不能代替本身份的声明。以下判断只描述本次快照中能核对的内容。

| 字段 | 判断依据 |
|---|---|
| `hasReferences` | 有引用即为 `true`，路径未命中也计入 `references`。没有观察到引用时为 `false`，不推断游戏内是否发声 |
| `hasCompleteMedia` | 音频引用唯一命中的 BNK 或 WPK 中有一条带摘要的完整记录即为 `true`。能确认音频库全空时为 `false`。无引用、仅有片段或路径和读取仍有疑点且未找到完整记录时为 `null` |
| `eventDeclarationsComplete` | 所有语音单元均有音频声明、能核对的事件 BNK 路径和一致的非空 BIN 事件列表时为 `true`。任一已识别的音频单元没有事件库声明就为 `false`。其余证据不足时为 `null` |

`completeMedia` 在每个身份内按 `(archive, pathHash)` 只计一次容器，保留其中同号或同内容的多条记录。跨身份相加会重复计算共享库。能找到完整记录不能证明可播放。

`units` 按 `(archive, bin, unitSha256)` 分开核对基础和专属声明。`eventStatus` 为 `complete`、`missing-bank`、`empty-list` 或 `unresolved`。其中 `missing-bank` 表示 BIN 没有声明事件库路径，已声明但路径无法核实或 BNK 结构无效时归入 `unresolved`。仅 HIRC 读取失败不影响已核对的声明。

已命中事件库但 BIN 列表为空时保留 `empty-list`。例如 10.11 安妮 1001 与基础皮肤共用语音，事件库中的 HIRC 事件数不能补写本皮肤的列表。

`summary` 只统计筛选命中的身份数、带引用数、媒体和事件各自的判断分布。空结果为零个身份。Python 的 `summary_only=True` 与 CLI 的 `--summary` 均省略 `owners`。报告保留整包 `scope` 与 `coverage`。通过目录查询时 CLI 另列 `stale`、`verifiedAt`。查询不修改快照、规则修订或跨版本比较。

### 空事件列表的继承

`availability --infer-events` 或 `assess_voices(snapshot, infer_events=True)` 只对 `eventStatus: empty-list` 的单元补充 `eventInheritance`。原始事件数、声明摘要、`eventDeclarationsComplete` 和 `summary.eventDeclarations` 始终描述自身 BIN。关闭选项时输出与原来一致。

查询在同版、同语言、同英雄和同一 WAD 内核对事件库的唯一物理位置。来源必须有非空的直接声明，类别、音频及事件路径组合和重复次数都与目标一致。来源事件数还须与 HIRC 事件数相同。数量相同本身不能证明列表相同。数量不等只阻止继承，不改写已有直接声明。只筛选部分 ID 也会核对同库的其他身份。已推断的单元不能给其他单元作证。

同库已确认身份的所有非空声明在事件数与列表摘要上都一致时，按以下顺序查找来源。

1. `same-bin` 表示当前身份的同一 BIN 还有一个符合条件的直接声明单元。12.15 阿利斯塔 12022 同时有空列表和 8 个事件的非空列表。
2. `parent` 仅适用于同版目录明确列出的炫彩。其母皮肤有符合条件的直接声明，且另一个身份的独立 BIN 给出相同声明。普通皮肤、任务形态和共享归档的其他英雄不能仅凭同名或同库认定母皮肤。

同库存在不同的非空声明时，仅在能区分每一份异议的情况下返回 `base-context`。来源是同版目录中唯一标为 `isBase` 的基础皮肤。来源与目标必须分属不同 BIN，各自只有一个 VO 单元，且整套路径相符。任务形态、母皮肤持有异议的炫彩，以及基础皮肤本身存在多个语音单元的情况均不适用。

每份不同的声明必须满足以下条件之一，否则保留 `conflict`。

- 路径及类别相同，但该 BIN 还直接声明了另一类别的独立语音事件库。例如 10.11 格雷福斯 104025 同时有基础和专属语音。
- 路径及类别相同，事件数不同，且该 BIN 还直接保留了与基础皮肤一致的声明。例如 11.20 阿木木 32024 的 8 项与 10 项声明并存。
- 复用相同的音频和事件路径，但类别和事件数均不同。例如 11.20 娑娜的 SFX 声明也指向基础 VO 库。37001 只有一个 VO 单元，37010 同时包含两个单元，后者仍保留冲突。

三种来源均在 `eventInheritance` 内保留 `sourceSkinId, sourceBin, sourceUnitSha256, eventCount, eventsSha256`。母皮肤推断还包含 `witnessSkinId`。有多个有效佐证时按 ID 和 BIN 顺序选一项展示。快照保存的事件摘要和 HIRC 计数不包含完整的事件 ID 列表。离线查询依据声明关系推断，不能还原缺失的事件名，也不能证明运行时的调用或播放情况。

没有通过检查时只返回原因。下表各项都保留未知。

| `eventInheritance.status` | 原因 |
|---|---|
| `conflict` | 同库存在不同的非空声明，无法按上面的条件区分，不能按多数选取 |
| `no-source` | 没有类别与路径组合都符合的直接声明 |
| `count-mismatch` | 直接声明数与 HIRC 事件数不一致 |
| `no-parent` | 目标没有可用的炫彩母皮肤声明 |
| `no-witness` | 只有母皮肤声明，缺少其他身份的独立佐证 |
| `unresolved` | 路径、空列表摘要或事件库计数无法核实 |

`owners[].eventAttribution` 和 `summary.eventAttribution` 按身份分别给出结果与数量。全部直接声明齐备为 `direct`，经推断补齐全部未决单元为 `inferred`，只解释一部分为 `partial`，其余无法推断的为 `unknown`。明确缺少事件库声明时始终保留 `missing-bank`，汇总键为 `missingBank`。计算剩余未决身份时合计 `partial` 与 `unknown`。

## 比较规则

- 端点报告的 `status` 为 `changed, unchanged, unknown`。目录签名、资料、路径、事件和原件都可产生变化。`catalog` 和 `archives` 单列前后差集。`issues` 和 `unresolved` 分左右保留，已知变化与未决范围可以同时存在。
- 使用目录选择端点时，CLI 会在 `stale.left` 或 `stale.right` 中给出已过期端点上次成功核验的 UTC 时间。独立包不携带刷新状态，读端须从目录项取得。`--summary` 只保留来源、比较状态、统计以及适用的过期时间和区间缺口。`--output` 仍写出明细。
- `summary.originals` 每个物理媒体记录计一次。`left, right, shared` 中 `records` 按次数、`unique` 按 `(sha256, length)`、`uniqueIds` 按 ID 集合统计。`shared.records` 按相同原件在两边的较少次数累计。仅在 `status: complete` 给出 `added, removed`。`partial` 或 `unknown` 时这两项为 `null`。
- `groups` 只列有变化或未决的 `(championId, skinId, role)`。组内同一容器只取一次，先抵消 `(id, sha256, length)` 相同的完整记录。余项按内容计算增删，按相同 ID 标记 `sameIdChanged`，按相同内容标记 `renumbered`。两个维度可以重叠。`paths, events, bindings, fragments` 单列路径、事件、关联与片段变化。
- `summary.byOwner` 跨组累计。16.24 安妮样本含同版关联对象 `Jade_Annie`。其 31 个皮肤和 51 个炫彩共享 48 条记录，因此从 10.11 比较到 16.24 时，按归属统计的新增为 3,936 次，物理新增为 48 条。
- `timeline` 仅比较正式服同区递增的相邻可读采样，`gaps` 列出区间内已登记的缺口。未采集的补丁和热修没有可推断的变化日期。A→B→A 端点可一致，时间线仍有两次变化。

## 维护格式与回退

`export` 仅导出正式服单个补丁到空目录。`pack` 根据以下结构重建独立包。文件用 UTF-8、LF、紧凑 JSON、对象键排序，JSONL 每行一条。数组按对象 ID、路径、角色和媒体事实排序，保留重复项。压缩使用 gzip 级别 9、空文件名和 `mtime=0`。

```text
.gitattributes
snapshot.json
catalog/champions.jsonl
audio/{language}/archives.jsonl
audio/{language}/issues.jsonl
audio/{language}/champions/{id}/references.jsonl
audio/{language}/champions/{id}/containers.jsonl
audio/{language}/champions/{id}/media.jsonl
```

`snapshot.json` 保存五个数组以外的顶层字段。`{id}` 按外层 WAD 的基础英雄分区，未识别时用 `unknown`。实际归属看引用。容器和媒体行按 `(archive, pathHash, occurrence)` 关联，`occurrence` 从 0 开始。[Actions 回填](actions-history.md)先生成 `data` 提交，在 `state` 分支登记代码、清单对、修订与数据 SHA 的映射，原子推送两个分支。更正追加修订，PBE 不进入此历史。

本地库先写入对象并回读，再加锁核对目录仍是任务开始时的版本。迟到任务须重新读取后重试。正式服条目保存在 `history/{region}/{patch}/{dataRevision}.json`。`rollback --root DIR` 会核验 `previous-index.json` 及引用的包，再恢复目录。保存和回滚在同一写锁内先后原子替换 `index.json` 和有变化的 `versions.json`。两次写入之间发生中断时，以完整目录为准，运行 `versions` 补建。

`serve` 从当前完整目录生成选版响应，只公开这两个入口及已确认的快照。上一份目录引用的对象有最长 900 秒的过渡期。未引用的文件不会自动清除，不能将整个运行目录作为公共站点发布。

`cache/` 可重建。清单、LCU 资料、基础 BIN、目录和容器分开核对，只有算法和分片身份等证据充分才跳过读取。证据不足时重新取逻辑字节，按内容摘要复用符合规则的结果。改变二进制解析、归属或完整性语义需递增 `rulesRevision` 并复核真实样本。不兼容的格式变化需更新 `schemaVersion` 和路由版本。
