import argparse
import json
from pathlib import Path

DATA_FILE = Path(__file__).parent.parent / "assets" / "pka.json"


def find_by_iupac(data, iupac):
    target = iupac.lower()
    for item in data:
        if item["IUPAC"].lower() == target:
            return item
    return None


def main():
    parser = argparse.ArgumentParser(description="更新已有化合物的 pKa 值或别名")
    parser.add_argument("iupac", help="化合物的 IUPAC 名称")
    parser.add_argument("--h2o", type=float, default=None, help="更新水相 pKa 值")
    parser.add_argument("--dmso", type=float, default=None, help="更新 DMSO 相 pKa 值")
    parser.add_argument("--add-alias", nargs="+", default=[], help="追加别名（可传多个）")
    parser.add_argument("--remove-alias", nargs="+", default=[], help="移除别名（可传多个）")
    args = parser.parse_args()

    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    item = find_by_iupac(data, args.iupac)

    if item is None:
        print(f'未找到 IUPAC 名称为 "{args.iupac}" 的记录。请确认名称，或先用 scripts/get.py 查询。')
        return

    if args.h2o is not None:
        item["H2O"] = args.h2o
    if args.dmso is not None:
        item["DMSO"] = args.dmso

    for alias in args.add_alias:
        if not any(a.lower() == alias.lower() for a in item["aliases"]):
            item["aliases"].append(alias)

    for alias in args.remove_alias:
        item["aliases"] = [a for a in item["aliases"] if a.lower() != alias.lower()]

    DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"已更新: {item['IUPAC']}")


if __name__ == "__main__":
    main()
