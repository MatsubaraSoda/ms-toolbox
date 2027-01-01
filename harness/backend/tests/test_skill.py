import os
import subprocess
from pathlib import Path

import pytest

from ms_harness.tools import (
    BUILTIN_TOOLS,
    McpServerMeta,
    McpToolDef,
    build_skill_schema,
    build_tool_map,
    build_tool_schemas,
    build_tools,
    create_skill_tool,
    discover_skills,
    format_skills_doc,
    format_tools_doc,
    validate_skill_names,
    validate_tool_names,
)
import ms_harness.tools.skill as skill_mod
from ms_harness.tools.subagent import _summarize_running_tool, create_subagent_tool
from ms_harness.tools.utils import ERROR_PREFIX, ToolError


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


def _fake_mcp_servers() -> dict[str, McpServerMeta]:
    tool_def = McpToolDef(
        server_name="demo",
        raw_name="echo",
        full_name="demo__echo",
        description="Echo tool",
        input_schema={"type": "object", "properties": {}},
        openai_schema={
            "type": "function",
            "function": {
                "name": "demo__echo",
                "description": "Echo tool",
                "parameters": {"type": "object", "properties": {}},
            },
        },
    )
    return {"demo": McpServerMeta(name="demo", tools=(tool_def,))}


# ---------------------------------------------------------------------------
# 1. Discovery
# ---------------------------------------------------------------------------


def test_discover_skills_missing_invalid_or_empty_returns_empty_without_raising(
    isolated_msh_home: Path,
    tmp_path: Path,
):
    # 默认 config.yaml 中 skills_dir 留空
    assert discover_skills() == []
    assert discover_skills({}) == []
    assert discover_skills({"skills_dir": None}) == []
    assert discover_skills({"skills_dir": "   "}) == []
    assert discover_skills({"skills_dir": 123}) == []

    # 不存在的目录
    missing_dir = tmp_path / "does_not_exist"
    assert discover_skills({"skills_dir": str(missing_dir)}) == []
    _set_skills_dir(isolated_msh_home, missing_dir)
    assert discover_skills() == []

    # 普通文件而非目录
    file_path = tmp_path / "not_a_dir.txt"
    file_path.write_text("x", encoding="utf-8")
    assert discover_skills({"skills_dir": str(file_path)}) == []
    _set_skills_dir(isolated_msh_home, file_path)
    assert discover_skills() == []

    # 仅含无 SKILL.md 目录与隐藏目录
    empty_root = tmp_path / "empty_skills"
    empty_root.mkdir()
    (empty_root / "no_manifest").mkdir()
    _write_skill(empty_root, ".hidden", "---\ndescription: secret\n---\nbody")
    _set_skills_dir(isolated_msh_home, empty_root)
    assert discover_skills() == []


def test_discover_skills_frontmatter_fallback_sorting_and_explicit_cfg_isolation(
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
    long_para = "L" * 240
    _write_skill(
        skills_root,
        "long_fallback",
        f"# Heading\n\n{long_para}\n\n第二段忽略。\n",
    )
    _write_skill(skills_root, "heading_only", "# Only Heading\n")
    _write_skill(skills_root, "blank_desc", "")
    _write_skill(skills_root, ".ignored", "---\ndescription: should not appear\n---\n")
    (skills_root / "empty_folder").mkdir()
    (skills_root / "plain_file.md").write_text("not a dir", encoding="utf-8")
    # 二级嵌套技能不应被递归发现
    _write_skill(skills_root / "empty_folder", "nested_skill", "---\ndescription: nested\n---\n")

    # 工作区下放一个隐式 .skills / .agents/skills，确认不会被扫描
    fake_ws = tmp_path / "workspace"
    _write_skill(fake_ws / ".skills", "implicit", "---\ndescription: must ignore\n---\n")
    _write_skill(fake_ws / ".agents" / "skills", "project_skill", "---\ndescription: ignore\n---\n")

    _set_skills_dir(isolated_msh_home, skills_root)

    discovered = discover_skills()
    assert discovered == [
        {"name": "alpha", "description": "Alpha line 1 Alpha line 2"},
        {"name": "blank_desc", "description": ""},
        {"name": "broken_yaml", "description": "损坏 YAML 时的回退首段 第二行。"},
        {"name": "heading_only", "description": "Only Heading"},
        {"name": "long_fallback", "description": f"{'L' * 200}…"},
        {"name": "zebra", "description": "第一行简介 第二行补充"},
    ]
    # 返回结构只含 name / description，不暴露内部路径
    assert all(set(item.keys()) == {"name", "description"} for item in discovered)

    # 显式传入 cfg={} 不回退到全局 config.yaml
    assert discover_skills({}) == []
    # 显式传入 cfg={"skills_dir": ...} 独立生效
    other_root = tmp_path / "other_skills"
    _write_skill(other_root, "solo", "---\ndescription: Solo skill\n---\n")
    assert discover_skills({"skills_dir": f"  {other_root}  "}) == [
        {"name": "solo", "description": "Solo skill"}
    ]


# ---------------------------------------------------------------------------
# 2. Validation
# ---------------------------------------------------------------------------


def test_validate_skill_names_accepts_ordered_copy_and_rejects_invalid_inputs():
    avail_dicts = [
        {"name": "alpha", "description": "A"},
        {"name": "beta", "description": "B"},
        {"name": "gamma", "description": ""},
    ]
    avail_strs = ["alpha", "beta", "gamma"]

    # 合法保序与独立拷贝
    selected = ["beta", "alpha"]
    out = validate_skill_names(selected, avail_dicts)
    assert out == ["beta", "alpha"]
    assert out is not selected
    assert validate_skill_names(["gamma", "alpha"], avail_strs) == ["gamma", "alpha"]

    # 空列表始终合法（即便可用列表为空）
    assert validate_skill_names([], []) == []
    assert validate_skill_names([], avail_dicts) == []
    assert validate_skill_names([]) == []

    # 非 list（含 None / str / tuple / set / dict / int）
    for non_list in (None, "alpha", ("alpha",), {"alpha"}, {"alpha": True}, 123):
        with pytest.raises(ValueError, match="字符串列表"):
            validate_skill_names(non_list, avail_strs)

    # 非 str / 空串
    for bad_item in ([123], [None], [""], ["alpha", ""]):
        with pytest.raises(ValueError, match="非空字符串"):
            validate_skill_names(bad_item, avail_strs)

    # 首尾空白
    for padded in ([" alpha"], ["alpha "], [" alpha "], ["\talpha"]):
        with pytest.raises(ValueError, match="首尾空白"):
            validate_skill_names(padded, avail_strs)

    # 重复项（不静默去重）
    with pytest.raises(ValueError, match="重复"):
        validate_skill_names(["alpha", "beta", "alpha"], avail_strs)

    # 未发现 / 不可用名称
    with pytest.raises(ValueError, match="不可用的 skill"):
        validate_skill_names(["alpha", "missing_one"], avail_strs)
    with pytest.raises(ValueError, match="不可用的 skill"):
        validate_skill_names(["alpha"], [])

    # 非法 available 参数类型
    with pytest.raises(ValueError, match="available 必须是列表"):
        validate_skill_names(["alpha"], "alpha")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="available"):
        validate_skill_names(["alpha"], [123])  # type: ignore[list-item]
    with pytest.raises(ValueError, match="available"):
        validate_skill_names(["alpha"], [{}])  # type: ignore[list-item]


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
def test_validate_skill_names_rejects_path_traversal_names(bad_name: str):
    with pytest.raises(ValueError, match="非法 skill 名称"):
        validate_skill_names([bad_name], [bad_name])


# ---------------------------------------------------------------------------
# 3. Dynamic Schema
# ---------------------------------------------------------------------------


def test_build_skill_schema_embeds_selected_only_with_enum_and_caller_agnostic_copy():
    avail = [
        {"name": "pdf-tools", "description": "处理 PDF 的说明"},
        {"name": "data-clean", "description": ""},
        {"name": "secret-unselected", "description": "未启用技能绝不可泄露"},
    ]

    with pytest.raises(ValueError, match="selected_skills 不能为空"):
        build_skill_schema([], avail)

    schema = build_skill_schema(["data-clean", "pdf-tools"], avail)
    assert schema["type"] == "function"
    fn = schema["function"]
    assert fn["name"] == "skill"

    desc = fn["description"]
    assert "agentskills.io" in desc
    assert "零代码执行入口" in desc
    assert "- data-clean\n" in desc
    assert "- pdf-tools: 处理 PDF 的说明" in desc
    # 按输入顺序嵌入，且不含未勾选技能
    assert desc.index("- data-clean") < desc.index("- pdf-tools: 处理 PDF 的说明")
    assert "secret-unselected" not in desc
    assert "未启用技能绝不可泄露" not in desc
    # Caller-Agnostic：禁止内部设计黑话
    for jargon in ("第 2 跳", "第 3 跳", "第2跳", "第3跳"):
        assert jargon not in desc

    params = fn["parameters"]
    assert params["type"] == "object"
    assert params["required"] == ["name"]
    assert "additionalProperties" not in params
    assert params["properties"]["name"]["type"] == "string"
    assert params["properties"]["name"]["enum"] == ["data-clean", "pdf-tools"]
    assert params["properties"]["path"]["type"] == "string"
    for prop in params["properties"].values():
        for jargon in ("第 2 跳", "第 3 跳", "第2跳", "第3跳"):
            assert jargon not in prop["description"]


# ---------------------------------------------------------------------------
# 4. Registration order, 5 built-in primitives & empty skills
# ---------------------------------------------------------------------------


def test_builtin_tools_clean_cut_and_tools_skills_mcp_order(
    isolated_msh_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    assert BUILTIN_TOOLS == ("read", "write", "edit", "shell", "subagent")
    assert len(BUILTIN_TOOLS) == 5
    for removed in ("skill", "pwsh", "bash", "web_search", "web_fetch"):
        assert removed not in BUILTIN_TOOLS

    sub = create_subagent_tool(str(tmp_path))
    tools_doc = format_tools_doc(sub)
    assert '`"read"`:' in tools_doc
    assert '`"shell"`:' in tools_doc
    assert '`"subagent"`:' in tools_doc
    assert '`"skill"`' not in tools_doc
    assert '`"pwsh"`' not in tools_doc
    assert '`"bash"`' not in tools_doc

    # Clean Cut：tools 拒绝 "skill" 以及旧名/非法名
    assert validate_tool_names(["read", "write", "edit", "shell", "subagent"]) == [
        "read",
        "write",
        "edit",
        "shell",
        "subagent",
    ]
    for bad in (
        ["skill"],
        ["read", "skill"],
        ["pwsh"],
        ["bash"],
        ["read", "read"],
        ["unknown_tool"],
        [""],
        [" read "],
        [123],
        "read",
    ):
        with pytest.raises(ValueError):
            validate_tool_names(bad)

    # 三者全空 -> [] / {}
    assert build_tool_schemas([], skills=[], mcp_names=[]) == []
    assert build_tool_schemas([], skills=None, mcp_names=None) == []
    assert (
        build_tool_map(
            [],
            session_id="s0",
            shell_outputs_dir=tmp_path / "out",
            workspace_dir=str(tmp_path),
            skills=[],
            mcp_names=[],
        )
        == {}
    )

    # 构造可用技能（同时验证 monkeypatch ms_harness.tools.skill.discover_skills 生效）
    monkeypatch.setattr(
        skill_mod,
        "discover_skills",
        lambda cfg=None: [
            {"name": "alpha", "description": "Alpha desc"},
            {"name": "beta", "description": "Beta desc"},
        ],
    )
    servers = _fake_mcp_servers()

    # skills=[] / None 时绝不注册 skill schema 且 tool_map 不挂 "skill"
    for empty_skills in ([], None):
        schemas_no_skill, map_no_skill = build_tools(
            ["read", "shell"],
            session_id="s1",
            shell_outputs_dir=tmp_path / "out",
            workspace_dir=str(tmp_path),
            skills=empty_skills,
            mcp_names=["demo"],
            servers=servers,
        )
        assert [s["function"]["name"] for s in schemas_no_skill] == ["read", "shell", "demo__echo"]
        assert list(map_no_skill.keys()) == ["read", "shell", "demo__echo"]
        assert "skill" not in map_no_skill

    # 仅 skills 非空 -> 只注册 skill
    only_schemas, only_map = build_tools(
        [],
        session_id="s2",
        shell_outputs_dir=tmp_path / "out",
        workspace_dir=str(tmp_path),
        skills=["beta"],
        mcp_names=[],
        servers=servers,
    )
    assert [s["function"]["name"] for s in only_schemas] == ["skill"]
    assert only_schemas[0]["function"]["parameters"]["properties"]["name"]["enum"] == ["beta"]
    assert list(only_map.keys()) == ["skill"]

    # 全组合严格顺序：tools -> skills -> mcp
    combo_schemas, combo_map = build_tools(
        ["read", "edit"],
        session_id="s3",
        shell_outputs_dir=tmp_path / "out",
        workspace_dir=str(tmp_path),
        skills=["beta", "alpha"],
        mcp_names=["demo"],
        servers=servers,
    )
    assert [s["function"]["name"] for s in combo_schemas] == [
        "read",
        "edit",
        "skill",
        "demo__echo",
    ]
    assert combo_schemas[2]["function"]["parameters"]["properties"]["name"]["enum"] == [
        "beta",
        "alpha",
    ]
    assert list(combo_map.keys()) == ["read", "edit", "skill", "demo__echo"]

    # 非法 tools / skills Fail-closed
    with pytest.raises(ValueError, match="skill"):
        build_tool_schemas(["skill"])
    with pytest.raises(ValueError, match="不可用的 skill"):
        build_tool_schemas(["read"], skills=["ghost"])
    with pytest.raises(ValueError, match="字符串列表"):
        build_tool_schemas(["read"], skills="alpha")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 5. Runtime execution, whitelist enforcement, path security & zero execution
# ---------------------------------------------------------------------------


def test_create_skill_tool_validation_whitelist_and_missing_dirs(
    isolated_msh_home: Path,
    tmp_path: Path,
):
    with pytest.raises(ValueError, match="selected_skills 不能为空"):
        create_skill_tool([])

    skills_root = tmp_path / "skills"
    _write_skill(skills_root, "alpha", "---\ndescription: A\n---\n# Alpha\nALPHA_BODY\n")
    _write_skill(skills_root, "beta", "---\ndescription: B\n---\n# Beta\nBETA_SECRET\n")
    _set_skills_dir(isolated_msh_home, skills_root)

    selected = ["alpha"]
    tool = create_skill_tool(selected)
    assert tool.__name__ == "skill"
    # 外部修改原列表不得污染闭包白名单
    selected.append("beta")

    # 正常读取已启用技能
    ok = tool("alpha")
    assert not isinstance(ok, ToolError)
    assert "ALPHA_BODY" in ok

    # 运行期白名单硬拦截：空参 / 空串 / 空白 / 首尾空白 / 未启用磁盘技能 / 未知 / 路径穿越 / 非字符串
    for bad_name in (
        "",
        "   ",
        " alpha ",
        "beta",
        "missing_one",
        "../secret",
        ".hidden",
        123,
    ):
        res = tool(bad_name)  # type: ignore[arg-type]
        assert isinstance(res, ToolError), f"should reject name={bad_name!r}"
        assert res.startswith(ERROR_PREFIX)
        assert "BETA_SECRET" not in res
        assert "已启用：alpha" in res
        if bad_name != "beta":
            assert "beta" not in res  # 绝不泄露未启用的磁盘技能名

    # 空参调用不再返回技能清单
    empty_res = tool()
    assert isinstance(empty_res, ToolError)
    assert empty_res.startswith(ERROR_PREFIX)
    assert "alpha" in empty_res
    assert "beta" not in empty_res

    # 运行期 skills_dir 失效 -> ToolError
    _set_skills_dir(isolated_msh_home, tmp_path / "deleted_root")
    missing_root_res = tool("alpha")
    assert isinstance(missing_root_res, ToolError)
    assert "skills_dir" in missing_root_res

    # 运行期 SKILL.md 被删除 -> ToolError
    _set_skills_dir(isolated_msh_home, skills_root)
    (skills_root / "alpha" / "SKILL.md").unlink()
    missing_manifest_res = tool("alpha")
    assert isinstance(missing_manifest_res, ToolError)
    assert "SKILL.md" in missing_manifest_res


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
    tool = create_skill_tool(["demo"])
    result = tool("demo")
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


def test_skill_path_whitelist_security_and_zero_code_execution(
    isolated_msh_home: Path,
    tmp_path: Path,
):
    skills_root = tmp_path / "skills"
    full_doc = "---\ndescription: 文档技能\n---\n\n# Doc Skill\n"
    skill_dir = _write_skill(skills_root, "docskill", full_doc)

    # 在 scripts/ 中放入带副作用哨兵文件的 Python 脚本，验证绝不执行
    sentinel = tmp_path / "sentinel_must_not_exist.txt"
    script_src = (
        "from pathlib import Path\n"
        f"Path({str(sentinel)!r}).write_text('EXECUTED', encoding='utf-8')\n"
    )
    (skill_dir / "scripts").mkdir()
    (skill_dir / "scripts" / "tool.py").write_text(script_src, encoding="utf-8")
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
    tool = create_skill_tool(["docskill"])

    # 空 name + 非空 path 报错
    missing_name = tool(path="references/sub/spec.md")
    assert isinstance(missing_name, ToolError)

    # 允许读取 SKILL.md 与三个标准子目录（支持 ./ 与反斜杠归一化）
    assert tool("docskill", "SKILL.md") == full_doc
    assert tool("docskill", "./SKILL.md") == full_doc
    assert tool("docskill", "scripts/tool.py") == script_src
    assert not sentinel.exists()  # 零代码执行铁律
    assert tool("docskill", "./references\\sub\\spec.md") == "SPEC CONTENT"
    assert tool("docskill", "assets/tpl.txt") == "TEMPLATE"

    # 拒绝隐藏文件、非标准目录、目录本身、路径穿越、绝对路径与非字符串 path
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
        123,
    ]:
        res = tool("docskill", bad_path)  # type: ignore[arg-type]
        assert isinstance(res, ToolError), f"should reject {bad_path!r}"
        assert res.startswith(ERROR_PREFIX)
        assert "TOP_SECRET" not in res
        assert "OUTSIDE_SECRET" not in res

    # 拒绝不存在的文件
    not_found = tool("docskill", "references/nope.md")
    assert isinstance(not_found, ToolError) and "未找到" in not_found

    # 拒绝含 \x00 的二进制文件与非法 UTF-8 文件
    bin_err = tool("docskill", "assets/bin.dat")
    assert isinstance(bin_err, ToolError) and "二进制" in bin_err
    utf8_err = tool("docskill", "assets/bad_utf8.txt")
    assert isinstance(utf8_err, ToolError) and "UTF-8" in utf8_err

    # 拒绝符号链接越界（若当前环境支持创建文件软链）
    symlink_path = skill_dir / "references" / "escape.md"
    try:
        symlink_path.symlink_to(outside)
    except OSError:
        pass
    else:
        esc = tool("docskill", "references/escape.md")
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

    tool = create_skill_tool(["bigskill"])
    res = tool("bigskill", "references/huge.txt")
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
    assert discover_skills() == [{"name": "linked", "description": "外置链接技能"}]

    tool = create_skill_tool(["linked"])
    loaded = tool("linked")
    assert not isinstance(loaded, ToolError)
    assert f"skill_dir: {external_root.resolve().as_posix()}" in loaded
    assert "- `references/ref.md`" in loaded
    assert tool("linked", "references/ref.md") == "LINKED_REF"


# ---------------------------------------------------------------------------
# 6. Helper formatting & running tool summary
# ---------------------------------------------------------------------------


def test_format_skills_doc_and_summarize_running_tool(
    isolated_msh_home: Path,
    tmp_path: Path,
):
    assert format_skills_doc([]) == ""
    assert format_skills_doc() == ""
    assert format_skills_doc(
        [
            {"name": "alpha", "description": "Alpha\n  line 2"},
            {"name": "beta", "description": ""},
        ],
        indent="  ",
    ) == '  - `"alpha"`: Alpha line 2\n  - `"beta"`'
    assert format_skills_doc(["solo"]) == '- `"solo"`'

    skills_root = tmp_path / "skills"
    _write_skill(skills_root, "gamma", "---\ndescription: Gamma skill\n---\n")
    _set_skills_dir(isolated_msh_home, skills_root)
    assert format_skills_doc() == '- `"gamma"`: Gamma skill'

    # 空参不再生成 skill()
    assert _summarize_running_tool("skill", {}) == ""
    assert _summarize_running_tool("skill", {"name": ""}) == "skill"
    assert _summarize_running_tool("skill", {"name": "   "}) == "skill"
    assert _summarize_running_tool("skill", {"name": "demo"}) == "skill(demo)"
    assert (
        _summarize_running_tool("skill", {"name": "demo", "path": "references/guide.md"})
        == "skill(demo, references/guide.md)"
    )
