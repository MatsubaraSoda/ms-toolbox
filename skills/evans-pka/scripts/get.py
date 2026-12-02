import argparse
import json
from pathlib import Path

DATA_FILE = Path(__file__).parent.parent / "assets" / "pka.json"


def find_record(data, name):
    target = name.lower()
    for item in data:
        if item["IUPAC"].lower() == target:
            return item
        if any(alias.lower() == target for alias in item["aliases"]):
            return item
    return None


def main():
    parser = argparse.ArgumentParser(description="查询化合物的水相与 DMSO 相 pKa 值")
    parser.add_argument("name", help="化合物的 IUPAC 名称或别名")
    args = parser.parse_args()

    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    item = find_record(data, args.name)

    if item is None:
        print(f'未找到 "{args.name}"。请确认名称，或使用 scripts/add.py 新增该物质。')
        return

    h2o = "缺少数据（待补充）" if item["H2O"] is None else item["H2O"]
    dmso = "缺少数据（待补充）" if item["DMSO"] is None else item["DMSO"]

    print(f"IUPAC: {item['IUPAC']}")
    print(f"Aliases: {', '.join(item['aliases'])}")
    print(f"H2O: {h2o}")
    print(f"DMSO: {dmso}")


if __name__ == "__main__":
    main()
