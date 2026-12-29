import os
import subprocess
from pathlib import Path

import pytest

from ms_harness.tools import (
    BUILTIN_TOOLS,
    build_tools,
    format_tools_doc,
    validate_tool_names,
)
import ms_harness.tools.skill as skill_mod
from ms_harness.tools.subagent import _summarize_running_tool, create_subagent_tool
from ms_harness.tools.utils import ERROR_PREFIX, ToolError, function_to_tool


def _set_skills_dir(isolated_msh_home: Path, value: str | Path) -> None:
    config_path = isolated_msh_home / "config.yaml"
    text = config_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    rendered = f"skills_dir: {value}" if str(value) else "skills_dir:"
    updated = [rendered if line.startswith("skills_dir:") else line for line in lines]
    config_path.write_text("\n".join(updated) + "\n", encoding="utf-8")


def _write_skill(skills_root: Path, dir_name: str, content: str) -> Path:
    d = skills_root / dir_name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(content, encoding="utf-8")
    return d


def test_get_skill_roots_only_reads_global_config(tmp_path: Path):
    assert skill_mod._get_skill_roots({}) == []
    assert skill_mod._get_skill_roots({"skills_dir": None}) == []
    assert skill_mod._get_skill_roots({"skills_dir": "   "}) == []
    target = tmp_path / "global_skills"
    assert skill_mod._get_skill_roots({"skills_dir": f"  {target}  "}) == [target]


def test_skill_schema_follows_agentskills_standard_with_optional_name_and_path():
    schema = function_to_tool(skill_mod.skill)["function"]
    assert schema["name"] == "skill"
    assert "agentskills.io" in schema["description"]
    assert "零代码执行入口" in schema["description"]
    assert schema["parameters"]["required"] == []
    assert schema["parameters"]["properties"]["name"]["type"] == "string"
    assert schema["parameters"]["properties"]["path"]["type"] == "string"


def test_skill_missing_or_invalid_skills_dir_returns_tool_error(
    isolated_msh_home: Path,
    tmp_path: Path,
):
    # 未配置 skills_dir（默认模板为空）
    res_empty = skill_mod.skill()
    assert isinstance(res_empty, ToolError)
    assert res_empty.startswith(ERROR_PREFIX)
    assert "skills_dir" in res_empty

    # 配置了不存在的目录
    missing_dir = tmp_path / "does_not_exist"
    _set_skills_dir(isolated_msh_home, missing_dir)
    res_missing = skill_mod.skill()
    assert isinstance(res_missing, ToolError)
    assert res_missing.startswith(ERROR_PREFIX)

    res_load = skill_mod.skill("demo")
    assert isinstance(res_load, ToolError)
    assert res_load.startswith(ERROR_PREFIX)

    # 配置的是普通文件而非目录
    file_path = tmp_path / "not_a_dir.txt"
    file_path.write_text("x", encoding="utf-8")
    _set_skills_dir(isolated_msh_home, file_path)
    res_file = skill_mod.skill()
    assert isinstance(res_file, ToolError)


def test_skill_empty_dir_returns_clear_message(isolated_msh_home: Path, tmp_path: Path):
    skills_root = tmp_path / "skills"
    skills_root.mkdir()
    # 无 SKILL.md 的目录与隐藏目录都应被忽略
    (skills_root / "no_manifest").mkdir()
    _write_skill(skills_root, ".hidden", "---\ndescription: secret\n---\nbody")
    _set_skills_dir(isolated_msh_home, skills_root)

    result = skill_mod.skill()
    assert not isinstance(result, ToolError)
    assert "暂无已安装的技能包" in result


def test_skill_list_scans_frontmatter_flattens_multiline_and_handles_corrupt_yaml(
    isolated_msh_home: Path,
    tmp_path: Path,
):
    skills_root = tmp_path / "skills"
    _write_skill(
        skills_root,
        "zebra",
        "---\nname: wrong-frontmatter-name\ndescription: >\n  第一行简介\n  第二行补充\n---\n\n# Zebra\n",
    )
    _write_skill(
        skills_root,
        "alpha",
        "---\ndescription: |\n  Alpha line 1\n  Alpha line 2\n---\n\n正文内容\n",
    )
    _write_skill(
        skills_root,
        "broken_yaml",
        "---\nname: broken\ndescription: [unclosed\n---\n\n# 标题\n\n损坏 YAML 时的回退首段\n第二行。\n",
    )
    _write_skill(
        skills_root,
        "no_frontmatter",
        "# Heading Only\n\n直接写的首段说明。\n\n第二段忽略。\n",
    )
    _write_skill(skills_root, ".ignored", "---\ndescription: should not appear\n---\n")
    (skills_root / "empty_folder").mkdir()
    (skills_root / "plain_file.md").write_text("not a dir", encoding="utf-8")

    # 工作区下放一个隐式 .skills，确认不会被扫描
    fake_ws = tmp_path / "workspace"
    _write_skill(fake_ws / ".skills", "implicit", "---\ndescription: must ignore\n---\n")

    _set_skills_dir(isolated_msh_home, skills_root)
    result = skill_mod.skill("   ")
    assert not isinstance(result, ToolError)
    assert result.startswith("# 可用技能清单\n\n")
    assert "wrong-frontmatter-name" not in result
    assert "implicit" not in result
    assert ".ignored" not in result
    assert "empty_folder" not in result

    lines = result.splitlines()
    bullet_lines = [line for line in lines if line.startswith("- `")]
    assert bullet_lines == [
        "- `alpha`: Alpha line 1 Alpha line 2",
        "- `broken_yaml`: 损坏 YAML 时的回退首段 第二行。",
        "- `no_frontmatter`: 直接写的首段说明。",
        "- `zebra`: 第一行简介 第二行补充",
    ]
    assert 'skill(name="<dir_name>")' in result


def test_skill_load_returns_posix_dir_full_content_and_standard_subdirs_only(
    isolated_msh_home: Path,
    tmp_path: Path,
):
    skills_root = tmp_path / "skills"
    full_doc = "---\nname: demo\ndescription: 示例技能\n---\n\n# Demo\n\n指南正文。\n"
    skill_dir = _write_skill(skills_root, "demo", full_doc)

    # 标准子目录中的非隐藏文件应被列出
    (skill_dir / "scripts").mkdir()
    (skill_dir / "scripts" / "run.py").write_text("print('ok')\n", encoding="utf-8")
    (skill_dir / "scripts" / ".secret.py").write_text("SECRET=1\n", encoding="utf-8")
    (skill_dir / "scripts" / "__pycache__").mkdir()
    (skill_dir / "scripts" / "__pycache__" / "run.cpython-312.pyc").write_bytes(b"\x00pyc")

    (skill_dir / "references" / "nested").mkdir(parents=True)
    (skill_dir / "references" / "guide.md").write_text("# Guide\n", encoding="utf-8")
    (skill_dir / "references" / "nested" / "api.md").write_text("# API\n", encoding="utf-8")
    (skill_dir / "references" / ".hidden").mkdir()
    (skill_dir / "references" / ".hidden" / "leak.md").write_text("leak", encoding="utf-8")

    (skill_dir / "assets").mkdir()
    (skill_dir / "assets" / "template.txt").write_text("hello", encoding="utf-8")

    # 非标准目录与根目录隐藏/散落文件绝不得被列出
    (skill_dir / ".env").write_text("API_KEY=secret\n", encoding="utf-8")
    (skill_dir / "notes.md").write_text("non-standard root file", encoding="utf-8")
    (skill_dir / "private").mkdir()
    (skill_dir / "private" / "data.txt").write_text("non-standard dir", encoding="utf-8")

    _set_skills_dir(isolated_msh_home, skills_root)
    result = skill_mod.skill(" demo ")
    assert not isinstance(result, ToolError)
    expected_dir = skill_dir.resolve().as_posix()
    assert "\\" not in expected_dir
    assert result.startswith(f"# Skill: demo\nskill_dir: {expected_dir}\n\n{full_doc}")
    assert '## 包内附属文件（可通过 skill(name="demo", path="<rel_path>") 读取纯文本）' in result
    assert "- `scripts/run.py`" in result
    assert "- `references/guide.md`" in result
    assert "- `references/nested/api.md`" in result
    assert "- `assets/template.txt`" in result
    for forbidden in [".secret.py", "__pycache__", ".hidden", ".env", "notes.md", "private/data.txt"]:
        assert forbidden not in result


def test_skill_path_whitelist_reads_allowed_files_and_rejects_violations(
    isolated_msh_home: Path,
    tmp_path: Path,
):
    skills_root = tmp_path / "skills"
    full_doc = "---\ndescription: 文档技能\n---\n\n# Doc Skill\n"
    skill_dir = _write_skill(skills_root, "docskill", full_doc)
    (skill_dir / "scripts").mkdir()
    (skill_dir / "scripts" / "tool.py").write_text("x = 1\n", encoding="utf-8")
    (skill_dir / "scripts" / ".env").write_text("TOKEN=bad\n", encoding="utf-8")
    (skill_dir / "references" / "sub").mkdir(parents=True)
    (skill_dir / "references" / "sub" / "spec.md").write_text("SPEC CONTENT", encoding="utf-8")
    (skill_dir / "assets").mkdir()
    (skill_dir / "assets" / "tpl.txt").write_text("TEMPLATE", encoding="utf-8")
    (skill_dir / "assets" / "bin.dat").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00binary")
    (skill_dir / "assets" / "bad_utf8.txt").write_bytes(b"\xff\xfe\xfd")
    (skill_dir / ".env").write_text("TOP_SECRET=1\n", encoding="utf-8")
    (skill_dir / "README.md").write_text("root readme", encoding="utf-8")
    (skill_dir / "other").mkdir()
    (skill_dir / "other" / "x.txt").write_text("other dir", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("OUTSIDE_SECRET", encoding="utf-8")

    _set_skills_dir(isolated_msh_home, skills_root)

    # 空 name + 非空 path 报错
    missing_name = skill_mod.skill(path="references/sub/spec.md")
    assert isinstance(missing_name, ToolError)
    assert "name" in missing_name

    # 允许读取 SKILL.md 与三个标准子目录（支持 ./ 与反斜杠归一化）
    assert skill_mod.skill("docskill", "SKILL.md") == full_doc
    assert skill_mod.skill("docskill", "./SKILL.md") == full_doc
    assert skill_mod.skill("docskill", "scripts/tool.py") == "x = 1\n"
    assert skill_mod.skill("docskill", "./references\\sub\\spec.md") == "SPEC CONTENT"
    assert skill_mod.skill("docskill", "assets/tpl.txt") == "TEMPLATE"

    # 拒绝隐藏文件、非标准目录、目录本身、路径穿越与绝对路径
    for bad_path in [
        ".env",
        "scripts/.env",
        "references/.hidden/a.md",
        "README.md",
        "other/x.txt",
        "scripts",
        "scripts/",
        "../outside.txt",
        "scripts/../../outside.txt",
        "/etc/passwd",
        "C:\\Windows\\win.ini",
        "scripts/bad\x00.txt",
    ]:
        res = skill_mod.skill("docskill", bad_path)
        assert isinstance(res, ToolError), f"should reject {bad_path!r}"
        assert res.startswith(ERROR_PREFIX)
        assert "TOP_SECRET" not in res
        assert "OUTSIDE_SECRET" not in res

    # 拒绝不存在的文件
    not_found = skill_mod.skill("docskill", "references/nope.md")
    assert isinstance(not_found, ToolError) and "未找到" in not_found

    # 拒绝含 \x00 的二进制文件与非法 UTF-8 文件
    bin_err = skill_mod.skill("docskill", "assets/bin.dat")
    assert isinstance(bin_err, ToolError) and "二进制" in bin_err
    utf8_err = skill_mod.skill("docskill", "assets/bad_utf8.txt")
    assert isinstance(utf8_err, ToolError) and "UTF-8" in utf8_err

    # 拒绝符号链接越界（若当前环境支持创建文件软链）
    symlink_path = skill_dir / "references" / "escape.md"
    try:
        symlink_path.symlink_to(outside)
    except OSError:
        pass
    else:
        esc = skill_mod.skill("docskill", "references/escape.md")
        assert isinstance(esc, ToolError)
        assert "越界" in esc
        assert "OUTSIDE_SECRET" not in esc


def test_skill_path_truncates_over_50000_chars(isolated_msh_home: Path, tmp_path: Path):
    skills_root = tmp_path / "skills"
    skill_dir = _write_skill(skills_root, "bigskill", "---\ndescription: 大文件\n---\n# Big\n")
    (skill_dir / "references").mkdir()
    big_text = "A" * 50000 + "TAIL_SHOULD_BE_TRUNCATED"
    (skill_dir / "references" / "huge.txt").write_text(big_text, encoding="utf-8")
    _set_skills_dir(isolated_msh_home, skills_root)

    res = skill_mod.skill("bigskill", "references/huge.txt")
    assert not isinstance(res, ToolError)
    assert "TAIL_SHOULD_BE_TRUNCATED" not in res
    assert res.startswith("A" * 100)
    assert f"[文件共 {len(big_text)} 字符，超出 50000 字符上限，仅展示前 50000 字符]" in res


def test_skill_supports_directory_junction_or_symlink(
    isolated_msh_home: Path,
    tmp_path: Path,
):
    skills_root = tmp_path / "skills"
    skills_root.mkdir()
    external_root = tmp_path / "external_skill"
    doc = "---\ndescription: 外置链接技能\n---\n\n# Linked\n"
    external_root.mkdir()
    (external_root / "SKILL.md").write_text(doc, encoding="utf-8")
    (external_root / "references").mkdir()
    (external_root / "references" / "ref.md").write_text("LINKED_REF", encoding="utf-8")

    link_path = skills_root / "linked"
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(external_root)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            pytest.skip(f"无法创建 Windows Junction: {proc.stderr}")
    else:
        link_path.symlink_to(external_root, target_is_directory=True)

    _set_skills_dir(isolated_msh_home, skills_root)
    listing = skill_mod.skill()
    assert "- `linked`: 外置链接技能" in listing

    loaded = skill_mod.skill("linked")
    assert not isinstance(loaded, ToolError)
    assert f"skill_dir: {external_root.resolve().as_posix()}" in loaded
    assert "- `references/ref.md`" in loaded
    assert skill_mod.skill("linked", "references/ref.md") == "LINKED_REF"


def test_skill_unknown_name_lists_available_skills(
    isolated_msh_home: Path,
    tmp_path: Path,
):
    skills_root = tmp_path / "skills"
    _write_skill(skills_root, "alpha", "---\ndescription: A\n---\n")
    _write_skill(skills_root, "beta", "---\ndescription: B\n---\n")
    _set_skills_dir(isolated_msh_home, skills_root)

    res = skill_mod.skill("missing_one")
    assert isinstance(res, ToolError)
    assert res.startswith(ERROR_PREFIX)
    assert "alpha" in res and "beta" in res


@pytest.mark.parametrize(
    "bad_name",
    [
        "../secret",
        "..\\secret",
        "..",
        ".",
        ".hidden",
        "nested/skill",
        "nested\\skill",
        "/etc/passwd",
        "C:\\Windows",
        "C:foo",
        "foo..bar",
        "bad\x00name",
    ],
)
def test_skill_blocks_path_traversal(
    isolated_msh_home: Path,
    tmp_path: Path,
    bad_name: str,
):
    skills_root = tmp_path / "skills"
    skills_root.mkdir()
    _write_skill(tmp_path, "secret", "---\ndescription: outside\n---\nTOP SECRET")
    _set_skills_dir(isolated_msh_home, skills_root)

    res = skill_mod.skill(bad_name)
    assert isinstance(res, ToolError)
    assert res.startswith(ERROR_PREFIX)
    assert "TOP SECRET" not in res


def test_skill_registered_and_clean_cut_validation(isolated_msh_home: Path, tmp_path: Path):
    assert BUILTIN_TOOLS == ("read", "write", "edit", "shell", "subagent", "skill")
    assert len(BUILTIN_TOOLS) == 6
    assert "shell" in BUILTIN_TOOLS
    assert "pwsh" not in BUILTIN_TOOLS
    assert "bash" not in BUILTIN_TOOLS
    assert "web_search" not in BUILTIN_TOOLS
    assert "web_fetch" not in BUILTIN_TOOLS

    sub = create_subagent_tool(str(tmp_path))
    tools_doc = format_tools_doc(sub)
    assert '`"skill"`: 遵循 agentskills.io 开放标准的只读技能知识加载工具' in tools_doc
    assert '`"shell"`: ' in tools_doc
    assert '`"pwsh"`' not in tools_doc
    assert '`"bash"`' not in tools_doc

    schemas, tool_map = build_tools(
        ["skill"],
        session_id="test_sid",
        shell_outputs_dir=tmp_path / "shell_outputs",
        workspace_dir=str(tmp_path),
    )
    assert [s["function"]["name"] for s in schemas] == ["skill"]
    assert tool_map["skill"] is skill_mod.skill

    # Clean Cut：不再兼容 pwsh / bash，未知/重复/非字符串工具名一律显式报错
    assert validate_tool_names(["read", "write", "edit", "shell"]) == ["read", "write", "edit", "shell"]
    for bad in (
        ["pwsh"],
        ["bash"],
        ["read", "pwsh"],
        ["read", "read"],
        ["unknown_tool"],
        [""],
        [" read "],
        [123],
        "read",
    ):
        with pytest.raises(ValueError):
            validate_tool_names(bad)

    with pytest.raises(ValueError, match="pwsh"):
        build_tools(
            ["read", "pwsh"],
            session_id="test_sid",
            shell_outputs_dir=tmp_path / "shell_outputs",
            workspace_dir=str(tmp_path),
        )

    assert _summarize_running_tool("skill", {}) == "skill()"
    assert _summarize_running_tool("skill", {"name": ""}) == "skill()"
    assert _summarize_running_tool("skill", {"name": "   "}) == "skill()"
    assert _summarize_running_tool("skill", {"name": "demo"}) == "skill(demo)"
    assert (
        _summarize_running_tool("skill", {"name": "demo", "path": "references/guide.md"})
        == "skill(demo, references/guide.md)"
    )
