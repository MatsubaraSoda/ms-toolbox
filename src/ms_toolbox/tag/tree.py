import csv
import random
from pathlib import Path
from ruamel.yaml import YAML

yaml = YAML(typ="safe")


# 以 `<root>` / `<hidden>` 开头的节点只在树中起组织作用，其名字本身不进入最终组合
def _is_hidden(tag: str) -> bool:
    if tag.startswith("<root>") or tag.startswith("<hidden>"):
        return True
    else:
        return False


# 递归遍历标签邻接表，生成所有合法的标签组合列表
def _traverse(adj: dict[str, list[str]], tag: str) -> list[list[str]]:
    # 基准条件：若该 tag 不在字典 keys 中，则作为叶子节点结束递归
    if tag not in adj:
        if _is_hidden(tag):
            return [[]]
        else:
            return [[tag]]

    result = []
    # 遍历当前 tag 的所有可选分支（对应 CSV 列中的单元格或 YAML 列表中的每一项）
    for cell in adj[tag]:
        # 单行/单个单元格内可能由逗号连接多个子标签
        cell_tags = [t.strip() for t in cell.split(",") if t.strip()]
        if not cell_tags:
            continue

        # 依次展开每个子标签，并通过笛卡尔积合并其所有分支
        # 注意：此处使用局部变量 t 避免与函数入参 tag 同名遮蔽
        acc_paths = [[]]
        for t in cell_tags:
            sub_paths = _traverse(adj, t)
            acc_paths = [
                acc + sub
                for acc in acc_paths
                for sub in sub_paths
            ]
        # 将当前分支产生的所有有效组合合并到最终分支集合中
        result.extend(acc_paths)

    # 递归回溯组装：根据当前 tag 是否需要隐藏，决定是否保留自己
    if _is_hidden(tag):
        return [[] + res for res in result]
    else:
        return [[tag] + res for res in result]


def csv2tag(csv_file_path: Path | str) -> list[str]:
    # 读取 CSV 文件
    with open(csv_file_path, "r", encoding="utf-8") as f:
        rows = list(csv.reader(f))
        columns = [list(column) for column in zip(*rows)]

    # 构建标签邻接表
    tag_adj = {
        p: [c for c in map(str.strip, children) if c]
        for parent, *children in columns
        if (p := parent.strip())
    }

    # 约定 `<root>` 为根
    result = _traverse(tag_adj, "<root>")
    return [", ".join(res) for res in result]


def yaml2tag(yaml_file_path: Path | str) -> list[str]:
    # 读取 YAML 文件
    with open(yaml_file_path, "r", encoding="utf-8") as f:
        raw_adj = yaml.load(f)

    # 构建标签邻接表
    tag_adj = {
        p: [c.strip() for c in children if c and c.strip()]
        for parent, children in raw_adj.items()
        if (p := parent.strip())
    }

    # 约定 `<root>` 为根
    result = _traverse(tag_adj, "<root>")
    return [", ".join(res) for res in result]


def sample_tags(tags: list[str], n: int) -> list[str]:
    k = min(n, len(tags))
    return random.sample(tags, k)
