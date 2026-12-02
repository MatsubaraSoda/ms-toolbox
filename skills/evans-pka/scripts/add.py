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
    parser = argparse.ArgumentParser(description="向 pKa 数据库新增一条化合物记录")
    parser.add_argument("iupac", help="化合物的 IUPAC 名称")
    parser.add_argument("--aliases", nargs="*", default=[], help="常用别名列表（空格分隔）")
    parser.add_argument("--h2o", type=float, default=None, help="水相 pKa 值")
    parser.add_argument("--dmso", type=float, default=None, help="DMSO 相 pKa 值")
    args = parser.parse_args()

    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))

    for name in [args.iupac] + args.aliases:
        if find_record(data, name) is not None:
            print(f'物质 "{name}" 已存在，请使用 scripts/update.py 更新。')
            return

    record = {
        "IUPAC": args.iupac,
        "aliases": args.aliases,
        "H2O": args.h2o,
        "DMSO": args.dmso,
    }
    data.append(record)
    DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"已新增: {record['IUPAC']}")


if __name__ == "__main__":
    main()
