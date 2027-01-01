import base64
import copy
import json
import math
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path

from PIL import UnidentifiedImageError

from ms_harness.config import (
    DEFAULT_EFFORT,
    VALID_EFFORTS,
    _atomic_write,
    get_sessions_dir,
)
from ms_harness.tools.fs import READ_MAX_CHARS
from ms_harness.tools.media import (
    DEFAULT_MODALITIES,
    MAX_FILE_BYTES,
    PDF_INLINE_MAX_PAGES,
    PDF_SLICE_MAX_PAGES,
    detect_media,
    encode_audio_block,
    encode_image_bytes,
    encode_pdf_block,
    encode_video_block,
    get_image_dimensions,
    inspect_pdf_pages,
    safe_text_suffix,
    slice_pdf_bytes,
)

# 会话待处理队列文件名（读写逻辑见 queue.py）
QUEUE_FILENAME = "queue.json"


def save_asset_files(assets_dir: Path, files: list[dict]) -> list[dict]:
    """校验前端传来的 Base64 附件（非空、<=20MB、魔数、图片完整性、PDF 未加密且 <=10 页）并落盘，返回元数据"""
    if not isinstance(files, list):
        raise TypeError("files 必须为列表。")

    prepared: list[tuple[str, str, bytes]] = []
    for f in files:
        if not isinstance(f, dict):
            raise TypeError("附件项必须为对象。")
        orig_name = f["name"]
        if not isinstance(orig_name, str) or not orig_name.strip():
            raise ValueError("附件文件名不能为空。")
        data_url = f["data_url"]
        if not isinstance(data_url, str) or "," not in data_url:
            raise ValueError(f"附件 '{orig_name}' 缺少有效的 data_url。")

        _, b64_data = data_url.split(",", 1)
        try:
            raw_bytes = base64.b64decode("".join(b64_data.split()), validate=True)
        except ValueError as e:
            raise ValueError(f"附件 '{orig_name}' Base64 解码失败：{e}") from e

        if not raw_bytes:
            raise ValueError(f"附件 '{orig_name}' 不能为空文件。")
        if len(raw_bytes) > MAX_FILE_BYTES:
            raise ValueError(
                f"附件 '{orig_name}' 超过 {MAX_FILE_BYTES // (1024 * 1024)}MB 大小上限。"
            )

        info = detect_media(raw_bytes, filename=orig_name)
        if info is None:
            raise ValueError(
                f"附件 '{orig_name}' 为不支持的文件格式（仅支持 UTF-8 文本、PNG/JPEG/GIF/WEBP/BMP 图片、PDF 及主流音视频）。"
            )

        if info.modality == "image":
            try:
                get_image_dimensions(raw_bytes)
            except (UnidentifiedImageError, OSError, ValueError) as e:
                raise ValueError(f"图片附件 '{orig_name}' 已损坏或无法解析。") from e
            suffix = info.ext
        elif info.modality == "file":
            total_pages = inspect_pdf_pages(raw_bytes)
            if total_pages > PDF_INLINE_MAX_PAGES:
                raise ValueError(
                    f"PDF 附件 '{orig_name}' 共 {total_pages} 页，超过直传上限（{PDF_INLINE_MAX_PAGES} 页）；"
                    f'请放入工作区目录并让 Agent 使用 read(path, pages="1-{PDF_SLICE_MAX_PAGES}") 分页读取。'
                )
            suffix = info.ext
        elif info.modality in ("audio", "video"):
            suffix = info.ext
        else:
            suffix = safe_text_suffix(orig_name)

        saved_name = f"{uuid.uuid4()}{suffix}"
        prepared.append((saved_name, orig_name, raw_bytes))

    assets_dir.mkdir(parents=True, exist_ok=True)
    saved = []
    for saved_name, orig_name, raw_bytes in prepared:
        (assets_dir / saved_name).write_bytes(raw_bytes)
        saved.append({
            "saved_name": saved_name,
            "orig_name": orig_name,
        })
    return saved


def _atomic_write_json(path: Path, data):
    """同目录临时文件 + os.replace，进程中途被杀也不会留下半截存档"""
    text = json.dumps(data, ensure_ascii=False, indent=2)
    _atomic_write(path, lambda f: f.write(text))


def make_default_title(session_id: str) -> str:
    """将 '20261117_205125_07f55bc3-...' 格式化为默认标题 '11-17 20:51 · 07f55bc3'"""
    return f"{session_id[4:6]}-{session_id[6:8]} {session_id[9:11]}:{session_id[11:13]} · {session_id[16:24]}"


def list_sessions() -> list[dict]:
    """扫描本地 sessions/ 文件夹，按最后编辑时间从新到旧排序，返回会话 id 与标题列表"""
    found = []
    for d in get_sessions_dir().iterdir():
        if not (d / "meta.json").exists():
            continue
        try:
            mtime = max(
                (d / "meta.json").stat().st_mtime,
                (d / "ui_messages.json").stat().st_mtime,
            )
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
            if not isinstance(meta, dict):
                raise ValueError("meta.json 顶层不是对象")
        except (OSError, json.JSONDecodeError, KeyError, ValueError) as e:
            print(f"[Session] 跳过损坏的会话目录 {d.name}: {e}")
            continue
        title = meta.get("title") or make_default_title(d.name)
        found.append((mtime, {"id": d.name, "title": title}))

    found.sort(key=lambda item: item[0], reverse=True)
    return [session for _, session in found]


def _valid_cost(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def _sum_ui_messages_cost(ui_messages: list) -> float:
    total = 0.0
    for msg in ui_messages:
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        usage = msg.get("usage")
        if isinstance(usage, dict):
            cost = _valid_cost(usage.get("cost"))
            if cost is not None and cost > 0:
                total += cost
    return total


class Session:
    def __init__(self, meta: dict, ui_messages: list, api_messages: list):
        self.meta = meta
        self.id = meta["id"]
        self.session_dir = get_sessions_dir() / self.id
        self.ui_messages = ui_messages
        self.api_messages = api_messages

        # 旧会话 meta.json 缺省或为 null 时，从当前 ui_messages 已有的 usage.cost 求和兼容初始化；
        # 一旦 meta.json 已有数值 total_cost（含 copy 重置的 0.0），严格以 meta.json 为准。
        if "total_cost" in meta and meta["total_cost"] is not None:
            parsed = _valid_cost(meta["total_cost"])
            self.total_cost = max(0.0, parsed) if parsed is not None else 0.0
        else:
            self.total_cost = _sum_ui_messages_cost(ui_messages)
        self.meta["total_cost"] = self.total_cost

        self.assets_dir = self.session_dir / "assets"
        self.shell_outputs_dir = self.session_dir / "shell_outputs"
        self.http_dir = self.session_dir / "http_logs"
        self.http_dir.mkdir(parents=True, exist_ok=True)
        self.http_count = len(list(self.http_dir.glob("*.json")))

        # 会话级 Tool Schema 冻结状态：新会话由 create/update_config 冻结并落盘；
        # 无 tool_schemas 的既有历史存档保持只读无损，首次运行按需编译并冻结于内存实例。
        raw_tools = meta.get("tools")
        if raw_tools is None:
            meta["tools"] = []
            raw_tools = []
        self.tools: list[str] = list(raw_tools) if isinstance(raw_tools, list) else []

        raw_skills = meta.get("skills")
        if raw_skills is None:
            meta["skills"] = []
            raw_skills = []
        self.skills: list[str] = list(raw_skills) if isinstance(raw_skills, list) else []

        raw_mcp = meta.get("mcp")
        if raw_mcp is None:
            meta["mcp"] = []
            raw_mcp = []
        self.mcp: list[str] = list(raw_mcp) if isinstance(raw_mcp, list) else []

        raw_schemas = meta.get("tool_schemas")
        if (
            isinstance(raw_schemas, list)
            and isinstance(raw_tools, list)
            and isinstance(raw_skills, list)
            and isinstance(raw_mcp, list)
        ):
            self.tool_schemas: list[dict] | None = copy.deepcopy(raw_schemas)
            self._frozen_tools_key: tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]] | None = (
                tuple(raw_tools),
                tuple(raw_skills),
                tuple(raw_mcp),
            )
        else:
            self.tool_schemas = None
            self._frozen_tools_key = None
        self._frozen_tool_map: dict | None = None
        self._frozen_tool_map_key: tuple | None = None

    def get_frozen_tools(
        self,
        modalities: set[str] | frozenset[str] | None = None,
    ) -> tuple[list[dict], dict]:
        """返回当前会话冻结的 (tool_schemas, tool_map)，避免每步循环重复解析 Docstring 或破坏 KV Cache。"""
        from ms_harness.tools import (
            build_tool_map,
            build_tool_schemas,
            validate_mcp_servers,
            validate_skill_names,
            validate_tool_names,
        )

        raw_tools = self.meta.get("tools", [])
        validated_tools = validate_tool_names(raw_tools)
        raw_skills = self.meta.get("skills", [])
        validated_skills = validate_skill_names(raw_skills)
        raw_mcp = self.meta.get("mcp", [])
        if not isinstance(raw_mcp, list):
            validate_mcp_servers(raw_mcp)

        tools_key = (tuple(validated_tools), tuple(validated_skills), tuple(raw_mcp))
        if self.tool_schemas is not None and self._frozen_tools_key == tools_key:
            schemas = copy.deepcopy(self.tool_schemas)
        else:
            schemas = build_tool_schemas(
                validated_tools,
                skills=validated_skills,
                mcp_names=raw_mcp,
            )
            if self.tool_schemas is None:
                self.tool_schemas = copy.deepcopy(schemas)
                self._frozen_tools_key = tools_key

        workspace_dir = self.meta.get("workspace_dir", "")
        model_id = self.meta.get("model", "")
        active_modalities = DEFAULT_MODALITIES if modalities is None else frozenset(modalities)
        map_key = (tools_key, workspace_dir, model_id, active_modalities)
        if self._frozen_tool_map is not None and self._frozen_tool_map_key == map_key:
            tool_map = dict(self._frozen_tool_map)
        else:
            tool_map = build_tool_map(
                validated_tools,
                session_id=self.id,
                shell_outputs_dir=self.shell_outputs_dir,
                workspace_dir=workspace_dir,
                model_id=model_id,
                modalities=active_modalities,
                skills=validated_skills,
                mcp_names=raw_mcp,
            )
            if self._frozen_tools_key == tools_key:
                self._frozen_tool_map = dict(tool_map)
                self._frozen_tool_map_key = map_key

        return schemas, tool_map

    def add_cost(self, amount) -> bool:
        """只增不减累加真实花费至 total_cost 并原子保存 meta.json；无效或非正数跳过"""
        cost = _valid_cost(amount)
        if cost is None or cost <= 0:
            return False
        self.total_cost += cost
        self.meta["total_cost"] = self.total_cost
        self.save_meta()
        return True

    def update_config(self, cfg: dict):
        """更新当前对话设置并落盘保存 meta.json"""
        from ms_harness.tools import (
            build_tool_schemas,
            validate_mcp_servers,
            validate_skill_names,
            validate_tool_names,
        )

        baseline = self.meta.get("baseline_effort", "")
        updates = {
            k: v
            for k, v in cfg.items()
            if k not in ("effort", "baseline_effort", "total_cost", "tool_schemas")
        }

        has_effort = "effort" in cfg
        next_effort = ""
        if has_effort:
            raw_effort = cfg["effort"]
            if raw_effort is None:
                next_effort = ""
            elif isinstance(raw_effort, str):
                next_effort = raw_effort.strip()
            else:
                raise ValueError(
                    f"effort={raw_effort!r} 非法（合法值：{list(VALID_EFFORTS)}）。"
                )
            if next_effort and next_effort not in VALID_EFFORTS:
                raise ValueError(
                    f"effort={raw_effort!r} 非法（合法值：{list(VALID_EFFORTS)}）。"
                )

        next_frozen_schemas: list[dict] | None = None
        next_tools_key: tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]] | None = None
        if "tools" in cfg or "skills" in cfg or "mcp" in cfg:
            raw_cur_tools = self.meta.get("tools")
            raw_cur_skills = self.meta.get("skills")
            raw_cur_mcp = self.meta.get("mcp")
            cur_tools = list(raw_cur_tools) if isinstance(raw_cur_tools, list) else ([] if raw_cur_tools is None else raw_cur_tools)
            cur_skills = list(raw_cur_skills) if isinstance(raw_cur_skills, list) else ([] if raw_cur_skills is None else raw_cur_skills)
            cur_mcp = list(raw_cur_mcp) if isinstance(raw_cur_mcp, list) else ([] if raw_cur_mcp is None else raw_cur_mcp)

            validated_tools = validate_tool_names(cfg["tools"] if "tools" in cfg else cur_tools)
            validated_skills = validate_skill_names(cfg["skills"] if "skills" in cfg else cur_skills)
            validated_mcp = validate_mcp_servers(cfg["mcp"] if "mcp" in cfg else cur_mcp)

            for key in ("tools", "skills", "mcp"):
                updates.pop(key, None)
            if "tools" in cfg:
                updates["tools"] = validated_tools
            if "skills" in cfg:
                updates["skills"] = validated_skills
            if "mcp" in cfg:
                updates["mcp"] = validated_mcp

            if (
                validated_tools != cur_tools
                or validated_skills != cur_skills
                or validated_mcp != cur_mcp
                or self.tool_schemas is None
            ):
                next_frozen_schemas = build_tool_schemas(
                    validated_tools,
                    skills=validated_skills,
                    mcp_names=validated_mcp,
                )
                updates["tool_schemas"] = next_frozen_schemas
                next_tools_key = (
                    tuple(validated_tools),
                    tuple(validated_skills),
                    tuple(validated_mcp),
                )

        self.meta.update(updates)
        if "tools" in updates:
            self.tools = list(updates["tools"])
        if "skills" in updates:
            self.skills = list(updates["skills"])
        if "mcp" in updates:
            self.mcp = list(updates["mcp"])
        if has_effort:
            if baseline == "":
                self.meta["effort"] = ""
            elif next_effort:
                self.meta["effort"] = next_effort

        if next_frozen_schemas is not None:
            self.tool_schemas = copy.deepcopy(next_frozen_schemas)
            self._frozen_tools_key = next_tools_key
        self._frozen_tool_map = None
        self._frozen_tool_map_key = None

        self.save_meta()

    @classmethod
    def create(cls, cfg: dict, title: str = ""):
        """新建对话：初始化目录并写入 meta.json、ui_messages.json、api_messages.json"""
        from ms_harness.tools import (
            build_tool_schemas,
            validate_mcp_servers,
            validate_skill_names,
            validate_tool_names,
        )

        raw_effort = cfg.get("effort")
        if raw_effort is None:
            effort = DEFAULT_EFFORT
        elif isinstance(raw_effort, str):
            val = raw_effort.strip()
            if val in ("", "default"):
                effort = DEFAULT_EFFORT
            elif val in VALID_EFFORTS:
                effort = val
            else:
                raise ValueError(
                    f"effort={raw_effort!r} 非法（合法值：{list(VALID_EFFORTS)}）。"
                )
        else:
            raise ValueError(
                f"effort={raw_effort!r} 非法（合法值：{list(VALID_EFFORTS)}）。"
            )

        raw_tools = cfg["tools"] if "tools" in cfg else []
        raw_skills = cfg["skills"] if "skills" in cfg else []
        raw_mcp = cfg["mcp"] if "mcp" in cfg else []
        validated_tools = validate_tool_names(raw_tools)
        validated_skills = validate_skill_names(raw_skills)
        validated_mcp = validate_mcp_servers(raw_mcp)
        frozen_schemas = build_tool_schemas(
            validated_tools,
            skills=validated_skills,
            mcp_names=validated_mcp,
        )

        time_str = datetime.now().strftime("%Y%m%d_%H%M%S")
        session_id = f"{time_str}_{uuid.uuid4()}"
        title = title or make_default_title(session_id)

        rest_cfg = {
            k: v
            for k, v in cfg.items()
            if k not in ("effort", "baseline_effort", "total_cost", "tools", "skills", "mcp", "tool_schemas")
        }

        meta = {
            "id": session_id,
            "title": title,
            "effort": effort,
            "baseline_effort": effort,
            "total_cost": 0.0,
            "tools": validated_tools,
            "skills": validated_skills,
            "mcp": validated_mcp,
            "tool_schemas": frozen_schemas,
            **rest_cfg,
        }
        session = cls(meta, ui_messages=[], api_messages=[])
        session.save_meta()
        session.save_messages()
        return session

    @classmethod
    def copy(cls, source_id: str) -> str:
        """复制指定对话到新的 {时间戳}_{uuid4} 目录，重置 id/total_cost 并按最大序号自增标题后缀"""
        sessions_dir = get_sessions_dir()
        source_dir = sessions_dir / source_id
        meta = json.loads((source_dir / "meta.json").read_text(encoding="utf-8"))
        source_title = meta.get("title") or make_default_title(source_id)

        base = re.sub(r" \(\d+\)$", "", source_title)
        max_num = 0
        for s in list_sessions():
            m = re.fullmatch(rf"{re.escape(base)} \((\d+)\)", s["title"])
            if m:
                max_num = max(max_num, int(m.group(1)))

        time_str = datetime.now().strftime("%Y%m%d_%H%M%S")
        new_id = f"{time_str}_{uuid.uuid4()}"
        new_dir = sessions_dir / new_id

        shutil.copytree(source_dir, new_dir)
        # 待处理队列属于原会话，副本不继承
        (new_dir / QUEUE_FILENAME).unlink(missing_ok=True)

        meta["id"] = new_id
        meta["title"] = f"{base} ({max_num + 1})"
        meta["total_cost"] = 0.0
        _atomic_write_json(new_dir / "meta.json", meta)
        return new_id

    @classmethod
    def delete(cls, session_id: str):
        """删除指定对话的本地目录并销毁其关联的活跃 MCP 子进程"""
        from ms_harness.tools.mcp import close_mcp_session_sync

        close_mcp_session_sync(session_id)
        shutil.rmtree(get_sessions_dir() / session_id)

    def rename(self, title: str):
        """修改当前对话标题并落盘保存 meta.json"""
        self.meta["title"] = title
        self.save_meta()

    @classmethod
    def load(cls, session_id: str):
        """按需读档：从指定会话目录还原对话实例"""
        session_dir = get_sessions_dir() / session_id
        meta = json.loads((session_dir / "meta.json").read_text(encoding="utf-8"))
        ui_messages = json.loads((session_dir / "ui_messages.json").read_text(encoding="utf-8"))
        api_messages = json.loads((session_dir / "api_messages.json").read_text(encoding="utf-8"))
        return cls(meta, ui_messages, api_messages)

    def save_meta(self):
        """覆盖保存会话元数据与配置 meta.json"""
        _atomic_write_json(self.session_dir / "meta.json", self.meta)

    def save_messages(self):
        """覆盖保存最新的 ui_messages.json 与 api_messages.json"""
        _atomic_write_json(self.session_dir / "ui_messages.json", self.ui_messages)
        _atomic_write_json(self.session_dir / "api_messages.json", self.api_messages)

    def save_http(self, request_body: dict, response_body: dict):
        """按五位序号保存单次 HTTP 请求与响应流水（00001.json）"""
        self.http_count += 1
        filename = f"{self.http_count:05d}.json"
        data = {
            "request": request_body,
            "response": response_body,
        }
        _atomic_write_json(self.http_dir / filename, data)

    def save_error(self, err_text: str):
        """保存最近一次异常堆栈到 error.txt"""
        (self.session_dir / "error.txt").write_text(err_text, encoding="utf-8")

    def save_assets(self, files: list[dict]) -> list[dict]:
        """将前端传来的 Base64 文件落盘到 assets/ 目录，返回文件元数据"""
        return save_asset_files(self.assets_dir, files)

    def get_interrupt(self) -> dict | None:
        """若末尾 assistant 消息处于中断状态则返回该 interrupt 块，否则返回 None"""
        if not self.ui_messages or self.ui_messages[-1]["role"] != "assistant":
            return None
        blocks = self.ui_messages[-1]["blocks"]
        if blocks and blocks[-1]["type"] == "interrupt":
            return blocks[-1]
        return None

    def pop_interrupt(self) -> dict | None:
        """若末尾存在 interrupt 块则移除并落盘，否则不做任何操作"""
        if self.get_interrupt() is None:
            return None
        block = self.ui_messages[-1]["blocks"].pop()
        self.save_messages()
        return block

    def add_user_message(self, prompt: str, files: list[dict] = None):
        """清理可能残留的旧中断块，保存附件并向双轨消息列表追加用户提问与空 assistant 占位"""
        self.pop_interrupt()
        rewind_to = len(self.api_messages)
        self._apply_effort_update()
        assets = self.save_assets(files) if files else []
        self._append_user(prompt, assets, rewind_to)
        self.ui_messages.append({"role": "assistant", "blocks": []})
        self.save_messages()

    def seed_closed_turn(self, user_text: str, assistant_text: str):
        """向双轨写入一轮已闭合的静态 user + assistant 上下文并原子落盘（不发起 LLM 请求）"""
        rewind_to = len(self.api_messages)
        self._append_user(user_text, [], rewind_to)
        self.api_messages.append({
            "role": "assistant",
            "content": assistant_text,
        })
        self.ui_messages.append({
            "role": "assistant",
            "blocks": [
                {"type": "text", "content": assistant_text},
            ],
        })
        self.save_messages()

    def add_queued_messages(self, items: list[dict]) -> dict:
        """按序写入一批队列项，末尾仅追加一个 assistant 占位并返回它"""
        self.pop_interrupt()
        # 尚无任何输出的旧占位直接收掉，让连续的 user 消息共享下面这一个占位
        # （带 usage 的空回复已产生花费，保留）
        last = self.ui_messages[-1] if self.ui_messages else None
        if last and last["role"] == "assistant" and not last["blocks"] and "usage" not in last:
            self.ui_messages.pop()

        for index, item in enumerate(items):
            rewind_to = len(self.api_messages)
            if index == 0:
                self._apply_effort_update()
            extra = {"client_id": item["id"]}
            if item["kind"] == "notification":
                extra["kind"] = "subagent_notification"
                extra["child_session_id"] = item.get("child_session_id")
                extra["status"] = item.get("status")
                if item.get("child_title"):
                    extra["child_title"] = item["child_title"]
            self._append_user(item["content"], item.get("assets") or [], rewind_to, extra)

        assistant = {"role": "assistant", "blocks": []}
        self.ui_messages.append(assistant)
        self.save_messages()
        return assistant

    def _active_effort(self) -> str:
        """协议轨当前实际生效的思考强度"""
        for msg in reversed(self.api_messages):
            if "configuration_update" in msg:
                return msg["configuration_update"]["reasoning"]["effort"]
        return self.meta.get("baseline_effort", "")

    def _apply_effort_update(self):
        """发送新提问前，按需延迟注入思考强度变更"""
        baseline = self.meta.get("baseline_effort", "")
        target_effort = self.meta.get("effort", "")

        if baseline and target_effort and target_effort != self._active_effort():
            if len(self.api_messages) == 0:
                self.meta["baseline_effort"] = target_effort
                self.save_meta()
            else:
                self.api_messages.append({
                    "role": "system",
                    "content": "",
                    "configuration_update": {
                        "reasoning": {"effort": target_effort},
                    },
                })

    def _append_user(
        self,
        prompt: str,
        assets: list[dict],
        rewind_to: int,
        extra: dict | None = None,
    ):
        """向双轨追加一条 user 消息（不含 assistant 占位、不落盘）"""
        user_ui_msg = {
            "role": "user",
            "content": prompt,
            "rewind_to": rewind_to,
            **(extra or {}),
        }

        text_refs: list[str] = []
        media_blocks: list[dict] = []

        if assets:
            user_ui_msg["assets"] = assets
            for asset in assets:
                orig_name = asset["orig_name"]
                asset_path = (self.assets_dir / asset["saved_name"]).resolve()
                abs_posix = asset_path.as_posix()
                try:
                    raw_bytes = asset_path.read_bytes()
                    if not raw_bytes or len(raw_bytes) > MAX_FILE_BYTES:
                        raise ValueError("附件为空或超过大小上限")
                    info = detect_media(raw_bytes, filename=orig_name)
                    if info is None:
                        raise ValueError("不支持的附件类型")

                    if info.modality == "text":
                        text = raw_bytes.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
                        if len(text) > READ_MAX_CHARS:
                            total_chars = len(text)
                            text = (
                                f"{text[:READ_MAX_CHARS]}\n"
                                f"[文件共 {total_chars} 字符，超出 {READ_MAX_CHARS} 字符内联上限，"
                                f"仅展示前 {READ_MAX_CHARS} 字符；完整文件位于 {abs_posix}，可用 read 分页读取]"
                            )
                        text_refs.append(f"Content from @{orig_name} (path: {abs_posix}):\n{text}")
                    elif info.modality == "image":
                        data_url, _, _ = encode_image_bytes(raw_bytes)
                        media_blocks.append({
                            "type": "text",
                            "text": f"[用户附件: {orig_name} | path: {abs_posix}]",
                        })
                        media_blocks.append({
                            "type": "image_url",
                            "image_url": {"url": data_url, "detail": "auto"},
                        })
                    elif info.modality == "file":
                        pdf_bytes, _, _ = slice_pdf_bytes(raw_bytes)
                        media_blocks.append({
                            "type": "text",
                            "text": f"[用户附件: {orig_name} | path: {abs_posix}]",
                        })
                        media_blocks.append(encode_pdf_block(pdf_bytes, orig_name))
                    elif info.modality == "audio":
                        media_blocks.append({
                            "type": "text",
                            "text": f"[用户附件: {orig_name} | path: {abs_posix}]",
                        })
                        media_blocks.append(encode_audio_block(raw_bytes, info.audio_format))
                    elif info.modality == "video":
                        media_blocks.append({
                            "type": "text",
                            "text": f"[用户附件: {orig_name} | path: {abs_posix}]",
                        })
                        media_blocks.append(encode_video_block(raw_bytes, info.mime_type))
                except Exception:
                    # 缺失/损坏附件降级为文字说明，避免整批排队消息永远无法被吸纳
                    media_blocks.append({
                        "type": "text",
                        "text": f"[附件读取失败: {orig_name}]",
                    })

        user_content: list[dict] = []
        if text_refs:
            ref_body = "\n\n".join(text_refs)
            ref_section = (
                "--- Content from referenced files ---\n\n"
                f"{ref_body}\n\n"
                "--- End of content ---"
            )
            first_text = f"{prompt}\n\n{ref_section}" if prompt else ref_section
            user_content.append({"type": "text", "text": first_text})
        elif prompt:
            user_content.append({"type": "text", "text": prompt})

        user_content.extend(media_blocks)

        self.api_messages.append({"role": "user", "content": user_content})
        self.ui_messages.append(user_ui_msg)

    def rewind(self, ui_index: int) -> tuple[str, list[dict]]:
        """撤回到指定 user 消息之前，并返回该条 user 消息的 (文本, assets)"""
        target_msg = self.ui_messages[ui_index]
        rewind_to = target_msg["rewind_to"]
        content = target_msg["content"]

        self.ui_messages = self.ui_messages[:ui_index]
        self.api_messages = self.api_messages[:rewind_to]
        self.meta["effort"] = self._active_effort()
        self.save_messages()
        self.save_meta()
        return content, target_msg.get("assets") or []
