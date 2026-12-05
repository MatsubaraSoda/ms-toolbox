# Tag 工具

与 ComfyUI 生图提示词（Danbooru Tags）生成、扩写及自动排队生图相关的 Python 工具库（`ms_toolbox.tag`）。

## 快速上手

```python
from ms_toolbox.tag import (
    TipoRequest,
    edit_api_workflow,
    load_ui_workflow,
    queue_api_workflow,
    sample_tags,
    tag2nl,
    ui_wf_to_api_wf,
    yaml2tag,
)

# 1. 读取标签树 YAML，展开所有组合并随机抽样 3 条 -> list[str]
all_tags = yaml2tag("tags.yaml")
picked_tags = sample_tags(all_tags, n=3)

# 2. （可选）调用本地 TIPO 模型扩写提示词 -> list[str]
prompts = tag2nl([TipoRequest(tags=t) for t in picked_tags])

# 3. 加载并转换 ComfyUI 工作流，逐条改词并推送队列生图
ui_wf = load_ui_workflow("saved/illustrious.json")
base_api_wf = ui_wf_to_api_wf(ui_wf)

for pos in prompts:
    api_wf = edit_api_workflow(base_api_wf, positive=pos, negative="lowres, bad anatomy")
    queue_api_workflow(api_wf)
```

---

## 配置文件（`config.yaml`）

首次调用时会自动在 `%LOCALAPPDATA%\ms-toolbox\config.yaml` 生成默认配置，按需填写对应字段：

```yaml
tag:
  tipo_worker_python_exe: D:\conda\envs\tipo\python.exe
  comfy_base_url: http://127.0.0.1:8188
  ui_workflow_dir: D:\ComfyUI\user\default\workflows
```

---

## 标签树生成与抽样（`yaml2tag` / `csv2tag` / `sample_tags`）

`yaml2tag(yaml_file_path)` 与 `csv2tag(csv_file_path)` 基于相同的**邻接表**规则，从 `<root>` 开始深度优先展开所有标签组合，返回 `list[str]`。

### 1. 结构与逻辑规则（OR 与 AND）
- **列表项 / 同列行代表 OR 分支**：一个父节点下的每一项代表一个可选分支（重复填写同一分支可提高其出现频次/权重）。整个文件必须包含 `<root>` 作为遍历入口。
- **逗号代表 AND 组合**：单条分支内可用英文逗号 `,` 连接多个子标签（如 `<hidden>审查, 1girl, <hidden>发型`），程序会依次递归展开每个子标签并做笛卡尔积拼接。
- **普通节点保留自身**：未定义子分支的标签作为叶子节点直接输出；有子分支的普通标签（如 `long_hair`）会保留自身，并在其后追加子分支标签（如 `long_hair, ponytail`）。

### 2. 控制节点（`<root>` 与 `<hidden>`）
以 `<root>` 或 `<hidden>` 开头的节点**不会进入最终输出字符串**，仅用于组织树结构：
- **分类节点**（如 `<hidden>审查`、`<hidden>发型`）：用于逻辑分组与分流。
- **空分支**（单独的 `<hidden>`）：作为叶子节点时结算为空，表示“跳过/不附加该子特征”。

### 3. 最小示例

**YAML 写法（`yaml2tag("tags.yaml")`）：**

```yaml
<root>:
  - <hidden>审查, 1girl, <hidden>发型
<hidden>审查:
  - safe
<hidden>发型:
  - short_hair
  - short_hair
  - long_hair
long_hair:
  - ponytail
  - <hidden>
```

**等价的 CSV 写法（`csv2tag("tags.csv")`）：**

```csv
<root>,<hidden>审查,<hidden>发型,long_hair
"<hidden>审查, 1girl, <hidden>发型",safe,short_hair,ponytail
,,short_hair,<hidden>
,,long_hair,
```

两者返回值一致：

```python
[
    "safe, 1girl, short_hair",
    "safe, 1girl, short_hair",
    "safe, 1girl, long_hair, ponytail",
    "safe, 1girl, long_hair",
]
```

### 4. 随机抽样（`sample_tags`）

`sample_tags(tags: list[str], n: int) -> list[str]` 从标签组合列表中**不放回随机抽取** `n` 条；若总数不足 `n` 条，则返回全部组合。

---

## `tag2nl` — 用 TIPO 扩写提示词

`tag2nl(request: list[TipoRequest]) -> list[str]` 将每条标签请求交给本地 [TIPO](https://huggingface.co/KBlueLeaf/TIPO-500M-ft) 模型扩写，按 1:1 顺序返回扩写后的提示词字符串列表。

### 请求参数（`TipoRequest`）

除 `tags` 必填外，其余参数均有默认值，可按需覆盖：

```python
TipoRequest(
    tags="safe, 1girl, long_hair",
    nl_prompt="",
    black_list="",
    output_format="Both, tag first (recommend)",  # 可选见 tipo_meta.py 中的 DEFAULT_FORMAT
    target_length="long",
    temp=0.5,
    top_p=0.95,
    min_p=0.05,
    top_k=60,
    seed=20090220,
    escape_brackets=False,
)
```

### Worker 环境配置

在 `config.yaml` 的 `tag.tipo_worker_python_exe` 中指向已安装下列依赖的独立 Python（Windows + Conda + CUDA）解释器：

| 库 | 版本 | 说明 |
| --- | --- | --- |
| `tipo-kgen` | 0.3.1 | 扩写核心 |
| `transformers` | 5.20.2 | 官方依赖限制较旧，5.x 实测可用但需额外安装 protobuf |
| `sentencepiece` | 0.2.2 | 解析 `tokenizer.model` |
| `protobuf` | 7.36.2 | transformers 5.x 加载 tokenizer 所需补丁依赖 |
| `tiktoken` | 0.14.0 | 解析失败时的兜底 |
| `torch` | 2.6.0+cu124 | CUDA 推理依赖 |
| `huggingface_hub` | 1.31.0 | 读取本地模型缓存 |

---

## ComfyUI 工作流转换与推送

无需手动导出 API JSON，直接读取 ComfyUI 保存的普通工作流文件转换并排队生图。

### 1. 前置准备与工作流约定
- **安装转换插件**：在 ComfyUI 中安装 `comfyui-workflow-to-api-converter-endpoint`，暴露 `POST /workflow/convert` 接口。
- **节点标题（Title）约定**：在 ComfyUI 面板中双击提示词节点标题进行标记：
  - `<positive>`：正面提示词节点（替换 `inputs.text`）
  - `<negative>`：负面提示词节点（可选，替换 `inputs.text`）
  - 其余参数（大模型、LoRA、分辨率、步数、CFG 等）直接在 ComfyUI 界面调整并保存即可。

### 2. 接口说明

- **`load_ui_workflow(filename: str) -> dict`**
  从 `config.yaml` 配置的 `tag.ui_workflow_dir` 目录读取工作流 JSON（支持子目录，如 `"saved/a.json"`）。
- **`ui_wf_to_api_wf(ui_wf: dict) -> dict`**
  调用 `POST {comfy_base_url}/workflow/convert` 将 UI 工作流转换为 API 格式（保留节点 `_meta.title`）。
- **`edit_api_workflow(api_wf: dict, positive: str | None = None, negative: str | None = None) -> dict`**
  深拷贝一份 `api_wf`，将标题为 `<positive>` / `<negative>` 节点的 `inputs.text` 替换为对应文本，并将所有包含整数 `inputs.seed` 节点的种子刷新为随机整数。
- **`queue_api_workflow(api_wf: dict) -> dict`**
  调用 `POST {comfy_base_url}/prompt` 提交生图任务（生成的 PNG 会自动记录实际运行的 `prompt` 参数，拖回 ComfyUI 即可还原真实提示词与种子）。
