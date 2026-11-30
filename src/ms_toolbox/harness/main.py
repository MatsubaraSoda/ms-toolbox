from argparse import ArgumentParser

from ms_toolbox.harness.config import get_harness_config


def run():
    parser = ArgumentParser()
    parser.add_argument("--port", type=int, help="指定服务启动端口（未指定时读取 harness/config.yaml 中的 port）")
    args = parser.parse_args()

    port = args.port or get_harness_config()["port"]
    from ms_toolbox.harness.webui import start_webui
    start_webui(port)


if __name__ == "__main__":
    run()
