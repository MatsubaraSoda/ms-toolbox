from pathlib import Path
import pytest
from ms_toolbox.tag import TipoRequest, csv2tag, tag2nl

TEST_CSV_PATH = Path(__file__).parent / "test_data" / "test_tags.csv"
OUTPUT_DIR = Path(__file__).parent / "output"


@pytest.mark.tipo
def test_success_tag2nl():
    tag_strings = csv2tag(TEST_CSV_PATH)
    request = [TipoRequest(tags=t) for t in tag_strings]
    prompts = tag2nl(request)

    assert isinstance(prompts, list)
    assert all(isinstance(item, str) for item in prompts)
    assert len(prompts) == len(tag_strings)

    OUTPUT_DIR.mkdir(exist_ok=True)
    (OUTPUT_DIR / "tag2nl.txt").write_text("\n\n---\n\n".join(prompts), encoding="utf-8")
