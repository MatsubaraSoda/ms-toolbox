# VoiceType (`msvt`) — 个人桌面语音输入工具

面向与 AI Agent 对话场景（口述长段背景、交代需求、探讨方案）的 Windows 11 轻量语音转文字（STT）小工具。

## 核心特性与设计定位

* **“语音剪贴板”解耦交互**：将【音频采集】与【转录上屏】解耦。录音期间无需将光标锁定在输入框内，可自由翻阅代码、切换网页或随时暂停思考后再续录；口述完毕后点进目标输入框一键转录上屏。
* **进程常驻 + 音频流按需开关**：进程常驻内存消除冷启动吞字延迟；待命与暂停态彻底关闭麦克风流（不常驻监听、不亮任务栏麦克风隐私占用图标），仅在录音态按需开麦。
* **单槽互斥缓存 & 失败不丢音频**：内存中始终只维护唯一的单槽缓存（要么存未转录的音频，要么存已转录的文本，绝不同时并存）。配置有误、云端请求超时或报错时自动保留音频退回暂停态，支持修复后一键原地重试；转录成功后文本保留在单槽中，支持零网络请求重复打字输出。
* **转录前配置热读取 & 协议层隐私硬锁**：
  * 每次按下发送转录瞬间都会无副作用地实时重读 `config.yaml`，无需重启即可在运行中途无缝切换模型（如 `qwen/qwen3-asr-0.6b` $\leftrightarrow$ `qwen/qwen3-asr-1.7b`）、密钥或超时设置；
  * 所有发往 OpenRouter 的转录请求均在代码协议层强制锁定 `provider: {"zdr": true, "data_collection": "deny"}`，严格要求 **Zero Data Retention（零数据留存，推理后即刻销毁不落盘）** 并拒绝任何数据收集与模型训练。
* **零剪贴板污染 & 全程无焦点防干扰**：
  * 采用 Win32 `SendInput` (`KEYEVENTF_UNICODE`) 直接注入 UTF-16 字符（自动剔除 `\r`/`\n` 严防误触回车发送），全程不触碰系统剪贴板；
  * 配合 AutoHotkey 同款 `0xE8` (`MenuMaskKey`) 掩护机制，按下快捷键瞬间输出且松开 `Alt` 绝不激活浏览器/编辑器顶部菜单栏抢走输入框光标；
  * 悬浮窗采用 Windows 11 Fluent 矢量自绘（零外部图片素材，且作为无焦点工具浮窗不占用任务栏与 `Alt+Tab` 图标），点击任意按钮、拖动面板、点击 `✕` 隐藏或按热键自动唤出均不抢夺当前输入框焦点。

---

## 启动与退出

```powershell
# 全局安装后直接启动（或在 python/ 开发目录下执行 uv run msvt）
msvt
```

* **单实例保护**：内置 Win32 内核命名互斥锁，同一时间仅允许运行一个 `msvt` 实例。
* **窗口操作**：
  * **移动位置**：仅顶部 `28px` 拖拽横条区域响应鼠标拖动（支持混合缩放比双屏平滑跨屏），下半部分按钮周围空白区域防误触不触发移动。
  * **隐藏与唤出 (`✕` / 全局热键)**：悬浮面板不占用任务栏图标；点击标题栏右上角 `✕` 可将面板静默隐藏（若正处于录音中会自动暂停并保留已录音频；若正处于云端转录中则会拦截本次自动打字，仅将结果存入缓存）。隐藏状态下按下任意全局热键（如 `Alt + Q` 或 `Alt + W`），面板会自动无焦点浮现并立即执行对应动作。
  * **彻底退出 (`Ctrl + C`)**：在常驻终端按 `Ctrl + C` 或直接关闭终端窗口，即可安全停麦、注销全局热键并退出进程。

---

## 配置文件

首次运行 `msvt` 时，会自动在 `%LOCALAPPDATA%\ms-toolbox\voicetype\config.yaml` 生成默认配置文件（后续版本升级会自动补齐新增缺省键）：

```yaml
api_key: sk-or-v1-xxxx
url: https://openrouter.ai/api/v1/audio/transcriptions
model: qwen/qwen3-asr-0.6b
timeout_connect: 10.0
timeout_read: 45.0
hotkey_record: alt+q
hotkey_send: alt+w
```

### 配置项说明

| 字段 | 默认值 | 热生效时机 | 说明 |
| :--- | :--- | :--- | :--- |
| `api_key` | *(空，需手动填写)* | **每次发送转录瞬间** | OpenRouter API 密钥。 |
| `url` | `https://openrouter.ai/api/v1/audio/transcriptions` | **每次发送转录瞬间** | OpenRouter 统一语音转写接口端点。 |
| `model` | `qwen/qwen3-asr-0.6b` | **每次发送转录瞬间** | STT 模型标识（默认启用原生 `Auto` 多语种识别，无需手动切语种；运行中途可直接改为 `qwen/qwen3-asr-1.7b`、`openai/whisper-large-v3-turbo` 等模型并保存，下次按发送键即刻生效）。 |
| `timeout_connect` | `10.0` | **每次发送转录瞬间** | HTTP 连接超时秒数（正数）。 |
| `timeout_read` | `45.0` | **每次发送转录瞬间** | HTTP 读取响应超时秒数（正数）。 |
| `hotkey_record` | `alt+q` | 仅启动时绑定 | 录制 / 暂停 / 续录全局快捷键。支持 `alt`、`ctrl`、`shift`、`win` 与字母、数字、`f1`~`f24`、`space` 等常用键组合（修改后需重启 `msvt`）。 |
| `hotkey_send` | `alt+w` | 仅启动时绑定 | 发送转录上屏 / 重打缓存文本全局快捷键（修改后需重启 `msvt`）。 |

### 配置热读取与 OpenRouter 隐私硬锁说明

* **免重启热读取与防丢音容错**：运行期间在外部编辑器修改 `config.yaml` 时，转录瞬间的热读取采用“只读不回写磁盘”策略，不会与编辑器发生文件写冲突。若编辑时不小心手滑写出 YAML 语法错误或填入了无效超时值，按下发送键时已录好的音频会自动保留在 **`PAUSED`** 状态并通过气泡提示具体错误，修正保存后再按一次发送键即可原地重试。
* **强制隐私保护（ZDR + 拒绝数据收集）**：鉴于语音工具会上传个人真实人声，`asr_client.py` 在每次请求体中硬编码启用了不可关闭的 OpenRouter 隐私路由硬锁：
  ```json
  "provider": {
    "zdr": true,
    "data_collection": "deny"
  }
  ```
  强制仅路由至 **Zero Data Retention（零数据留存）** 节点并严禁收集用户音频或用于模型训练；若所选模型在 OpenRouter 上不存在符合 ZDR 要求的托管节点，请求会直接阻断报错并保留本地内存录音，绝不静默降级至非安全节点。

---

## 状态流转与交互速查表

程序在任意时刻严格处于以下 **4 个状态** 之一，响应 **3 类操作**：

| 当前状态 | `hotkey_record` (`Alt+Q`) / 中间主圆钮 | `hotkey_send` (`Alt+W`) / 右侧发送钮 | 左下角设置菜单 $\rightarrow$ `重置当前缓存` |
| :--- | :--- | :--- | :--- |
| **`IDLE`**（待命）<br>*(麦关，音频空)* | 清空旧缓存文本 $\rightarrow$ 开启麦克风<br>👉 进入 **`RECORDING`** | • 若持有缓存文本：不发网络请求，立即再次打字上屏（保留缓存，保持 **`IDLE`**）<br>• 若无缓存文本：按钮置灰无操作 | 清空音频与缓存文本<br>（保持 **`IDLE`** 归零） |
| **`RECORDING`**（录音中）<br>*(麦开，文本空)* | 关闭麦克风（保留已录音频）<br>👉 进入 **`PAUSED`** | 自动停麦 👉 进入 **`TRANSCRIBING`** 请求云端：<br>• **成功**：清空音频 $\rightarrow$ 缓存文本 $\rightarrow$ 打字上屏 $\rightarrow$ 回到 **`IDLE`**<br>• **失败**：头顶气泡提示错误（**保留音频不删**） $\rightarrow$ 退回 **`PAUSED`** | 自动停麦 $\rightarrow$ 清空音频与文本<br>👉 回到 **`IDLE`** |
| **`PAUSED`**（已暂停）<br>*(麦关，有音频)* | 重新开启麦克风向尾部追加续录<br>👉 进入 **`RECORDING`** | 直接进入 **`TRANSCRIBING`** 请求云端：<br>• **成功**：清空音频 $\rightarrow$ 缓存文本 $\rightarrow$ 打字上屏 $\rightarrow$ 回到 **`IDLE`**<br>• **失败**：头顶气泡提示错误（**保留音频不删**） $\rightarrow$ 保持 **`PAUSED`** | 清空音频与文本<br>👉 回到 **`IDLE`** |
| **`TRANSCRIBING`**（转录中）<br>*(麦关，等待云端)* | 锁定忽略（防并发冲突） | 锁定忽略（防重复提交） | 锁定禁用 |

---

## 模块架构布局

源码位于 `python/src/ms_toolbox/voicetype/`，采用一层平铺结构：

```text
python/src/ms_toolbox/voicetype/
├── __init__.py
├── config.py        # YAML 配置文件加载与缺省项同步
├── win32.py         # [Win32 隔离层] 单实例锁、无焦点工具浮窗控制、全局热键线程与 0xE8 掩护、SendInput 上屏
├── recorder.py      # [音频采集层] sounddevice 默认 MME 麦克风按需开关、续录拼接与内存 WAV 封装
├── asr_client.py    # [网络请求层] OpenRouter STT 接口调用、超时控制与空结果校验
├── ui_widgets.py    # [界面零件层] PySide6 Fluent 调色板、呼吸/旋转主圆钮与自绘图标按钮
├── ui_overlay.py    # [悬浮窗口层] 头顶自适应状态气泡、设置弹出菜单、28px 拖拽标题栏与顶层无焦点窗口
└── main.py          # [主控制器层] msvt 启动入口、4 状态 × 3 动作单槽互斥状态机与终端日志输出
```

---

## 使用边界与注意事项

1. **管理员权限窗口隔离（Windows UIPI）**：
   如果目标终端或 IDE 是以**管理员身份**运行的，普通权限启动的 `msvt` 调用 `SendInput` 会被 Windows UIPI 安全机制拦截（此时已转写成功的文本仍会保存在缓存中，不会丢失）。如需向管理员窗口打字，请同样以管理员身份启动 `msvt`。
2. **麦克风选择与音量增益**：
   `msvt` 不内置设备选择器或软件增益滑块，始终直连 Windows 11 系统默认输入设备（由 MME 自动重采样为 `16kHz / 单声道 / int16`）。切换麦克风或调节输入音量统一在 Windows 系统声音设置及硬件驱动（如 Logitech G HUB）中完成。
3. **纯 Qt 6 原生桌面输入框兼容性备忘**：
   单次原子批量 `SendInput(KEYEVENTF_UNICODE)` 对浏览器（Edge / Chrome 及 Web 前端应用）、Electron（VS Code / Cursor）、Windows Terminal 及原生 Win32 / wxPython 控件均 100% 兼容。但 Qt 6 自身的 `QWindowsKeyMapper` 在同一批次零间隔接收多个 `VK_PACKET` 事件时会漏掉普通 BMP 字符；若未来需开发带文本输入框的自用 GUI 并配合 `msvt` 使用，建议优先选用 Web 前端技术栈，或在 `win32.py` 中针对 `Qt6*` 窗口类名按逐字符微间隔方式适配。
