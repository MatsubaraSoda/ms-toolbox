"""E2E 启动桩：让 msh 从假 LLM 拉取模型目录（离线获得 context_length），其余行为与 `msh` 一致"""

import os

from ms_toolbox.harness import llm
from ms_toolbox.harness.main import run

llm.OPENROUTER_MODELS_URL = os.environ["E2E_MODELS_URL"]
llm._uses_model_catalog = lambda: True
run()
