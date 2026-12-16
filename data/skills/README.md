# 本地技能数据库（DPS 页）

本目录是 DPS 页使用的**离线文本技能库**，覆盖等级上限 **70 / 80 / 90 / 100** 的国服玩家技能。页面运行时只读本地 JSON，不请求 XIVAPI、FFLogs 或其他外网服务。

> 这里只保存文本、图标 id/path 和元数据；**默认不下载图标图片**。图标缓存脚本见 `tools/skilldb/fetch_icons.py`。

## 目录

```
backend/data/skills/
├── manifest.json          # 数据集清单：版本、来源 tag/commit、sha256、每档数量
├── 70/skills.json         # 等级上限 70（4.57 数据）
├── 80/skills.json         # 等级上限 80（5.58 数据）
├── 90/skills.json         # 等级上限 90（6.58 数据）
├── 100/skills.json        # 等级上限 100（7.35 数据）
├── icons/                 # 可选：fetch_icons.py 生成的 PNG 缓存
└── README.md
```

对应的只读 API 已存在，无需改业务代码：

- `GET /api/v1/skills/manifest`
- `GET /api/v1/skills/{70|80|90|100}`
- `GET /api/v1/skills/{level}/lookup?ids=7482,7481`

`skills.json` 顶层是 `{schema_version, level_cap, count, source, counts, skills}`；`skills` 数组按“职业 → 习得等级 → action_id”排序。

## 覆盖范围

- 全部**战斗职业/特职**（含基础职业，如 GLA/PGL/…/ROG；含限定职业 BLU）。
- 每档只保留 `learned_level <= level_cap` 的技能。
- 保留职能技能（ROLE），例如铁壁、雪仇、内丹、昏乱。
- 排除：PvP 技能、NPC/敌人技能、生产采集技能、通用系统技能（冲刺/返回等）、自动攻击的合成条目。
- 基础职业与特职都保留原始 `ClassJob` 行；`job_family` 给出对应关系（如 GLA ↔ PLD，ACN ↔ SMN/SCH），避免重复复制 action。

### 实际数量

<!-- COUNTS:START -->
| 档位 | 总 action 数 | 特职数 | 基础职业数 | 职能技能 | 有威力值 | 有说明 |
|---|---:|---:|---:|---:|---:|---:|
| 70 | 517 | 16 | 9 | 43 | 269 | 517 |
| 80 | 710 | 18 | 9 | 23 | 406 | 702 |
| 90 | 897 | 20 | 9 | 36 | 516 | 869 |
| 100 | 1086 | 22 | 9 | 36 | 651 | 1057 |

说明：`总 action 数`包含职能技能；`特职数`不含 9 个基础职业（GLA/PGL/MRD/LNC/ARC/CNJ/THM/ACN/ROG）。BLU 作为限定职业计入特职数。部分召唤物/连击衍生 action 也保留在对应职业下，因此 action 数会高于“可直接按键”的技能数。
<!-- COUNTS:END -->

## 道具库（items.json）

`items.json` 是爆发药等**战斗消耗品**的独立数据包（`tools/skilldb/import_items.py`
从 Item.csv 生成，不按等级分档）。FFLogs 的 Casts 表里使用道具产生的 cast
以**物品 ID**作为 guid，与技能的 action_id 空间不同，因此单独成表：

- `GET /api/v1/skills/items/lookup?ids=44157,45999`

| 字段 | 类型 | 说明 |
|---|---|---|
| `item_id` | int | Item 表行号 = FFLogs cast 的 `guid` |
| `name` | str | 国服中文道具名（如 `3级刚力之宝药`） |
| `icon_id` | int | 图标 id，与技能图标同一缓存目录 `icons/` |
| `kind` | str | 固定 `爆发药` |

生成 / 更新：`python tools/skilldb/import_items.py --fetch-icons`
（数据源与技能包相同，jsDelivr CDN 直连；`--cache` 可复用本地 Item.csv）。

## 字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `action_id` | int | Action 表行号，FFLogs `guid`/`action_id` 可直接对齐 |
| `level_cap` | int | 所属数据包等级上限（70/80/90/100） |
| `name` | str | 国服中文技能名 |
| `description` | str | 清理富文本后的技能说明（保留换行） |
| `icon_id` | int | 图标 id；0 表示无图标 |
| `icon_path` | str | 游戏内 `.tex` 路径，如 `ui/icon/003000/003164.tex` |
| `icon_file` | str | 若运行图标脚本，对应 `icons/{icon_id}.png` |
| `class_job` | str | 职业/特职缩写；职能技能为 `ROLE` |
| `class_job_id` | int | ClassJob 行号；ROLE 为 0 |
| `class_job_name` | str | 中文职业名 |
| `job_family` | str[] | 基础职业/特职对应关系 |
| `job_role` | int | 1 坦克、2 近战、3 远程、4 治疗；ROLE 为 0 |
| `is_base_class` | bool | 是否基础职业（JobIndex=0） |
| `is_limited_job` | bool | 是否限定职业（目前为 BLU） |
| `learned_level` | int | 习得等级 |
| `action_type` | str | 战技/魔法/能力/自动攻击/… |
| `action_category` | int | ActionCategory 原始值（2/3/4 为主） |
| `range` | int | 距离（米）；-1 已按 100 级同 id 或类型回退 |
| `range_raw` | int | CSV 原始 Range，保留审计 |
| `range_text` | str | 展示文本，如 `3米` |
| `radius` | int | EffectRange（米） |
| `radius_text` | str | 展示文本；直线技能为 `10米×4米` |
| `cast_time` | float | 咏唱秒数（CSV 厘秒 ÷ 10） |
| `cast_text` | str | `即时` / `1.8秒` |
| `recast_time` | float | 复唱秒数（CSV 厘秒 ÷ 10） |
| `recast_text` | str | 展示文本 |
| `potency_text` | str | 说明中包含“威力”的行 |
| `potency_value` | int/null | 第一个“威力：N”的 N；无直接威力为 null |
| `potency_values` | int[] | 说明中所有威力值（连击/侧背/DoT 等） |
| `is_pvp` | bool | 恒为 false（PvP 已在导入时排除） |
| `is_role_action` | bool | 是否职能技能 |
| `type` / `desc` | str | 兼容 `testcase/dps-skills.js` 风格的别名 |

## 数据来源

数据来自 [`thewakingsands/ffxiv-datamining-cn`](https://github.com/thewakingsands/ffxiv-datamining-cn) 的国服客户端 CSV 解包（`Action.csv` / `ActionTransient.csv` / `ClassJob.csv` / `ClassJobCategory.csv`），通过 jsDelivr 固定 tag 下载。每一档使用该资料片**最后一个** datamining tag：

| 档位 | 游戏版本 | 资料片 | tag | commit |
|---|---|---|---|---|
| 70 | 4.57 | Stormblood | `patch-4.57` | `e925ec798a8c801d8c0c8d4248309362244505dc` |
| 80 | 5.58 | Shadowbringers | `patch-5.58` | `bfde0dd23cc333e906cce53eed8bb817253a6cd7` |
| 90 | 6.58 | Endwalker | `patch-6.58` | `39663c3dd533a9167f3f446f6bf6a0af6bdfdbd2` |
| 100 | 7.35 | Dawntrail | `patch-7.35` | `17e051ecbabdb6e746d7a7ce265d90c0fc4653ec` |

`manifest.json` 的 `source_files` 里还记录了每档四个 CSV 的 URL、字节数和 sha256，便于审计“这份 JSON 到底从哪来”。`tools/skilldb/cache/` 只是可删除的下载缓存（已在 `.gitignore` 中排除），本次交付没有把 40MB 原始 CSV 放进数据包。

## 更新方法

在仓库根目录运行（使用后端虚拟环境的 Python 即可，脚本只依赖标准库）：

```powershell
# 全量重建 70/80/90/100（会按需下载 CSV 到 tools/skilldb/cache/raw）
python tools/skilldb/import_skills.py

# 只更新 100 级；--refresh 会重新下载 CSV
python tools/skilldb/import_skills.py --levels 100 --refresh

# 已缓存 CSV 时离线重建（不会访问网络）
python tools/skilldb/import_skills.py --no-download --no-commit-lookup

# 只校验现有产物，不重建
python tools/skilldb/import_skills.py --validate-only
```

更新新版本时，修改 `tools/skilldb/import_skills.py` 顶部的 `LEVEL_SOURCES`：把对应档位的 `tag` 换到新的 datamining tag，并更新 `PINNED_COMMITS` 的回退 commit。然后重建并运行测试。

### 图标（可选）

```powershell
python tools/skilldb/fetch_icons.py --dry-run          # 查看会下载多少
python tools/skilldb/fetch_icons.py --limit 30         # 只下载 30 个做抽样
python tools/skilldb/fetch_icons.py --all              # 全量缓存
```

图片写入 `backend/data/skills/icons/{icon_id}.png`，来源为 XIVAPI 的公开 PNG 镜像。主数据包不依赖这些图片。

## 校验

```powershell
python tools/skilldb/import_skills.py --validate-only
python -m unittest tools/skilldb/test_skilldb.py -v
```

校验内容：四档齐全、每档 `count` 与数组长度一致、manifest 的 sha256/字节数一致、action_id 唯一、`learned_level <= level_cap`、必填字段存在、无 PvP/生产采集职业、SAM 关键技能、职能技能标记、说明/威力覆盖率、图标路径格式。

## 已知缺口与限制

1. **70 级只能用 4.57 收尾快照。** 原仓库从 4.45 开始，无法拿到 4.0/4.05 的 CSV；70 档是 Stormblood 末期（4.57）的完整 70 级技能集，不是 4.0 上线当天的技能集。若需要严格的 4.0 数据，需要另找 4.0 客户端解包，当前没有伪造。
2. **各档都是资料片末期快照。** 80 用 5.58、90 用 6.58、100 用 7.35，分别代表该资料片最后一个 datamining tag；技能威力/说明可能已被后续小版本调整。
3. **4.57 的 `IsPvP` 列不可用。** 该版本 CSV 把大量 PvE/怪物行也写成 `True`。导入器改用“PvP 技能 `ClassJobLevel=0`”这一稳定特征排除 PvP；已抽查 4.57 的 PvP 行均为 0 级。`is_pvp` 因此对所有保留行都是 false（PvP 已不在数据里）。
4. **`ClassJob=0` 的职业动作。** 一部分真实职业动作（如 SAM 的居合术/回返、DNC 舞步、NIN 忍术、AST 发牌）在 CSV 里 `ClassJob=0`，只能通过 `ClassJobCategory` 或更高版本同 id 反查职业。导入器会读取 `ClassJobCategory.csv`；4.57 中连分类也丢失的个别动作（如 7487–7489）用 80/90/100 的同 id 职业信息补全。没有可靠线索的旧动作不会被猜测，宁可缺失也不伪造。
5. **`Range=-1` 是游戏默认距离。** 4.x/5.x 的 CSV 对近战/自身技能常给 -1；导入器优先用 100 级同 action_id 的 Range，否则按类型回退（战技 3 米、魔法 25 米、能力 0 米），原始值保留在 `range_raw`。
6. **部分历史直线 AoE 的 radius 为 0。** 5.x/6.x 的 CSV 对个别技能（如 80/90 档的照破）把 `EffectRange`/`XAxisModifier` 写成 0，而 100 档是 `10米×4米`。导入器保留历史原值，不用 100 档覆盖 radius；需要精确范围时请以 100 档或游戏内为准。
7. **说明文本的条件分支。** `ActionTransient` 含 `<If(...)>` 等级/职业条件；导入器会尽量求值，无法求值时保留主分支并去掉标记，所以少数技能说明可能同时包含多个等级段的文字。
8. **跨档 action_id 不完全稳定。** 游戏会删除/替换技能；按 id 跨档查表时，某档没有该 id 是正常的。DPS 页应按当前档位文件查。
9. **不含 PvP/NPC/敌人/生产采集/通用技能。** 通用技能（冲刺、返回等）在 GeneralAction 表，不在本数据包；自动攻击也没有合成进技能列表。
10. **BLU 是限定职业。** 数据包在各档都保留 BLU 的可用技能并标记 `is_limited_job=true`；BLU 自身等级上限仍为 80，90/100 档里的 BLU 行只是“该职业仍然可用的 <=80 级技能”，高难 DPS 统计通常不会用到。
11. **图标未随包提供。** 只有 id/path；需要时运行 `fetch_icons.py`。不要在主导入流程里无脑下载全部图片。
12. **100 级不是实时数据。** 当前固定 7.35 tag；国服更新后需要按“更新方法”重建。

## 版权与署名

- 游戏数据与文本版权归 **SQUARE ENIX CO., LTD.** 所有；FINAL FANTASY XIV 是其注册商标。
- CSV 解包来自 [`thewakingsands/ffxiv-datamining-cn`](https://github.com/thewakingsands/ffxiv-datamining-cn)（SaintCoinach 国服 datamining，仓库自 4.45 起）。该仓库未在 GitHub 元数据中声明标准开源许可证；本目录只保存由该数据派生的文本字段，供本项目的 DPS 只读展示/分析使用，请遵循原仓库说明，不要将游戏数据用于商业再分发。
- 图标通过 XIVAPI 公开镜像按需缓存；图标版权同样归 SQUARE ENIX 所有。
- 本数据包不包含 FFLogs 数据，也不包含任何玩家个人信息。
