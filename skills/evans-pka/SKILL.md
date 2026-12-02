---
name: evans-pka
description: 查询与维护个人有机化学 Evans pKa 数据库（包含 H2O 与 DMSO 两相）。当用户询问化合物的 pKa、比较酸碱性或离去基团能力，或要求新增、补全、更新 pKa 记录与别名时使用。
---

# Evans pKa 数据库

用于辅助学习有机化学的个人 pKa 数据库工具，支持查询、新增和更新化合物的水相（H2O）与 DMSO 相 pKa 数值。

## 数据约定

- 采用**修订版 Evans pKa 体系**（水 pKa = 14.0，H3O+ = 0.0）。
- 所有记录统一按“酸（质子给体）”的视角记录。
- 暂无数据的溶剂相记录为 `null`。

## 可用脚本

所有脚本均使用 Python 标准库，相对于 Skill 根目录执行：

### 1. 查询 pKa（`scripts/get.py`）

按 IUPAC 名称或别名精确匹配（忽略大小写）：

```bash
python3 scripts/get.py "MeOH"
python3 scripts/get.py "hydrogen fluoride"
```

### 2. 新增记录（`scripts/add.py`）

新增一条化合物记录。**第一个位置参数必须是化合物的 IUPAC 名称**（不能填别名）；常见化学式、简写或俗名放在 `--aliases` 中（空格分隔，避免与化学名中的逗号冲突）；`--h2o` 与 `--dmso` 为浮点数，不传时默认记录为 `null`：

```bash
python3 scripts/add.py "methanol" --aliases "MeOH" "CH3OH" --h2o 15.5 --dmso 27.9
python3 scripts/add.py "hydrogen chloride" --aliases "HCl" --h2o -8.0 --dmso 1.8
```

### 3. 更新记录（`scripts/update.py`）

**第一个位置参数必须是化合物的 IUPAC 名称**（忽略大小写）；若用户只提供别名，先调用 `scripts/get.py` 查出对应 IUPAC 名称后再更新：

```bash
python3 scripts/update.py "hydrogen chloride" --h2o -8.0
python3 scripts/update.py "methanol" --h2o 15.5 --dmso 27.9
python3 scripts/update.py "water" --add-alias "HOH"
python3 scripts/update.py "water" --remove-alias "HOH"
```

## 使用规则

- 查询、新增或更新 pKa 数据时，必须调用上述脚本，不要直接手动编辑 `assets/pka.json`。
- 如果脚本返回 `缺少数据（待补充）` 或 `未找到`，必须如实转告用户，**禁止凭记忆编造 Evans pKa 数值**。
- 新增或更新记录时，只写入用户明确提供的数值；用户未提供的溶剂相必须留空（保持为 `null`），禁止凭记忆补填。
- 本工具暂不提供删除脚本；如用户要求删除某条记录，请提示用户手动编辑 `assets/pka.json`。
