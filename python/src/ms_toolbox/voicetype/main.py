"""VoiceType (msvt) 命令行启动入口。"""

from ms_toolbox.voicetype.config import VOICETYPE_CONFIG_YAML, get_voicetype_config


def run() -> None:
    """启动 VoiceType 语音输入小工具。"""
    cfg = get_voicetype_config()
    api_key = str(cfg.get("api_key") or "").strip()
    key_status = "已就绪" if api_key else "未配置（请在 config.yaml 中填写 api_key）"

    print(f"[VoiceType] 配置文件: {VOICETYPE_CONFIG_YAML}")
    print(
        f"[VoiceType] 模型: {cfg['model']} | "
        f"录音/暂停: {cfg['hotkey_record']} | 发送: {cfg['hotkey_send']} | "
        f"超时: ({cfg['timeout_connect']}s, {cfg['timeout_read']}s)"
    )
    print(f"[VoiceType] API Key: {key_status}")


if __name__ == "__main__":
    run()
