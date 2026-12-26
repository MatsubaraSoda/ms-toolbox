"""E2E 启动桩：让 msh 从假 LLM 拉取模型目录（离线获得 context_length），其余行为与 `msh` 一致"""

import os

from ms_harness import catalog
from ms_harness.main import run

catalog.OPENROUTER_MODELS_URL = os.environ["E2E_MODELS_URL"]
catalog.OPENROUTER_PROVIDERS_URL = os.environ["E2E_MODELS_URL"].replace(
    "/api/v1/models", "/api/v1/providers"
)
catalog._uses_model_catalog = lambda: True
run()
