from pathlib import Path
from ms_toolbox.tag import csv2tag, sample_tags, yaml2tag

TEST_CSV_PATH = Path(__file__).parent / "test_data" / "test_tags.csv"
TEST_YAML_PATH = Path(__file__).parent / "test_data" / "test_tags.yaml"
OUTPUT_DIR = Path(__file__).parent / "output"


def test_success_csv2tag():
    tag_strings = csv2tag(TEST_CSV_PATH)

    assert isinstance(tag_strings, list)
    assert all(isinstance(item, str) for item in tag_strings)
    assert len(tag_strings) == 4

    OUTPUT_DIR.mkdir(exist_ok=True)
    (OUTPUT_DIR / "csv2tag.txt").write_text("\n".join(tag_strings), encoding="utf-8")


def test_success_yaml2tag():
    yaml_tags = yaml2tag(TEST_YAML_PATH)
    csv_tags = csv2tag(TEST_CSV_PATH)

    assert yaml_tags == csv_tags


def test_success_sample_tags():
    tags = ["a", "b", "c", "d"]

    picked = sample_tags(tags, 2)
    assert len(picked) == 2
    assert len(set(picked)) == 2
    assert set(picked).issubset(set(tags))

    picked_all = sample_tags(tags, 10)
    assert len(picked_all) == 4
    assert set(picked_all) == set(tags)
