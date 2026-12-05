import copy
import json
import random
from pathlib import Path
import requests
from ms_toolbox.config import get_config


def load_ui_workflow(filename: str) -> dict:
    """从本地加载 ui workflow"""
    ui_workflow_dir = Path(get_config()["tag"]["ui_workflow_dir"])
    file_path = ui_workflow_dir / filename
    with open(file_path, "r", encoding="utf-8") as f:
        return json.load(f)


def ui_wf_to_api_wf(ui_wf: dict) -> dict:
    """
    使用 `/workflow/convert` 端口，将 ui workflow 转化为 api json 格式  
    插件地址：https://github.com/SethRobinson/comfyui-workflow-to-api-converter-endpoint
    """
    comfy_base_url = get_config()["tag"]["comfy_base_url"]
    url = f"{comfy_base_url}/workflow/convert"
    response = requests.post(url, json=ui_wf)
    response.raise_for_status()
    return response.json()


def edit_api_workflow(api_wf: dict, positive: str | None = None, negative: str | None = None) -> dict:
    """
    需要先将“CLIP文本编码”节点的 title 更换为 `<positive>` 和 `<negative>`  
    然后将准备好的正面/负面提示词写入进 api workflow
    """
    api_wf = copy.deepcopy(api_wf)

    for node in api_wf.values():
        title = node["_meta"]["title"]
        inputs = node["inputs"]

        if title == "<positive>" and positive is not None:
            inputs["text"] = positive
        elif title == "<negative>" and negative is not None:
            inputs["text"] = negative

        if isinstance(inputs.get("seed"), int):
            inputs["seed"] = random.randint(0, 2**32 - 1)

    return api_wf


def queue_api_workflow(api_wf: dict) -> dict:
    """将 api json 推送至 comfy 生图队列"""
    comfy_base_url = get_config()["tag"]["comfy_base_url"]
    url = f"{comfy_base_url}/prompt"
    response = requests.post(url, json={"prompt": api_wf})
    response.raise_for_status()
    return response.json()
