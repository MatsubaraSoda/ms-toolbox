import os
import subprocess
from pathlib import Path

import pytest

from ms_harness.tools import (
    BUILTIN_TOOLS,
    build_tools,
    format_tools_doc,
    normalize_tool_names,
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


def test_skill_schema_uses_static_category_anchor_and_optional_name():
    schema = function_to_tool(skill_mod.skill)["function"]
    assert schema["name"] == "skill"
    assert schema["description"].startswith(
        "发现并加载外部技能扩展包（涵盖联网搜索与网页抓取、领域知识库、批处理与专用工作流等）。"
    )
    assert (
        "无参调用列出当前已安装的技能名称与简介；传入技能名加载目标 SKILL.md 完整操作指南与技能目录绝对路径，随后按指南借用终端或 read 工具执行。"
        in schema["description"]
    )
    assert schema["parameters"]["required"] == []
    assert schema["parameters"]["properties"]["name"]["type"] == "string"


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

    res_load = skill_mod.skill("tavily")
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


def test_skill_load_returns_posix_dir_and_full_content(
    isolated_msh_home: Path,
    tmp_path: Path,
):
    skills_root = tmp_path / "skills"
    full_doc = "---\nname: tavily\ndescription: 联网搜索\n---\n\n# Tavily\n\n运行 scripts/tavily.py。\n"
    skill_dir = _write_skill(skills_root, "tavily", full_doc)
    _set_skills_dir(isolated_msh_home, skills_root)

    result = skill_mod.skill(" tavily ")
    assert not isinstance(result, ToolError)
    expected_dir = skill_dir.resolve().as_posix()
    assert "\\" not in expected_dir
    assert result == f"# Skill: tavily\nskill_dir: {expected_dir}\n\n{full_doc}"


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
    assert loaded.endswith(doc)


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


def test_skill_registered_in_tools_and_subagent_summary(tmp_path: Path):
    assert BUILTIN_TOOLS == ("read", "write", "edit", "shell", "subagent", "skill")
    assert len(BUILTIN_TOOLS) == 6
    assert "shell" in BUILTIN_TOOLS
    assert "pwsh" not in BUILTIN_TOOLS
    assert "bash" not in BUILTIN_TOOLS
    assert "web_search" not in BUILTIN_TOOLS
    assert "web_fetch" not in BUILTIN_TOOLS

    sub = create_subagent_tool(str(tmp_path))
    tools_doc = format_tools_doc(sub)
    assert '`"skill"`: 发现并加载外部技能扩展包' in tools_doc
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

    # 归一化与旧工具名兼容矩阵：pwsh -> shell、bash 静默忽略、保序去重、未知历史名静默忽略
    assert normalize_tool_names(["read", "pwsh", "bash", "subagent"]) == ["read", "shell", "subagent"]
    assert normalize_tool_names(["pwsh", "shell"]) == ["shell"]
    assert normalize_tool_names(["shell", "pwsh", "bash"]) == ["shell"]
    assert normalize_tool_names(["bash"]) == []

    compat_schemas, compat_map = build_tools(
        ["read", "pwsh", "bash", "web_search", "web_fetch"],
        session_id="test_sid",
        shell_outputs_dir=tmp_path / "shell_outputs",
        workspace_dir=str(tmp_path),
    )
    assert [s["function"]["name"] for s in compat_schemas] == ["read", "shell"]
    assert list(compat_map.keys()) == ["read", "shell"]

    four_schemas, four_map = build_tools(
        ["read", "write", "edit", "shell"],
        session_id="test_sid",
        shell_outputs_dir=tmp_path / "shell_outputs",
        workspace_dir=str(tmp_path),
    )
    assert [s["function"]["name"] for s in four_schemas] == ["read", "write", "edit", "shell"]
    assert list(four_map.keys()) == ["read", "write", "edit", "shell"]

    assert _summarize_running_tool("skill", {}) == "skill()"
    assert _summarize_running_tool("skill", {"name": ""}) == "skill()"
    assert _summarize_running_tool("skill", {"name": "   "}) == "skill()"
    assert _summarize_running_tool("skill", {"name": "tavily"}) == "skill(tavily)"
