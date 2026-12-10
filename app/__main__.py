import argparse

import uvicorn

from app.main import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="月末官方账单整理工作台")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    server_holder: list[uvicorn.Server] = []

    def request_shutdown() -> None:
        if server_holder:
            server_holder[0].should_exit = True

    app = create_app(on_shutdown=request_shutdown)
    config = uvicorn.Config(
        app,
        host=args.host,
        port=args.port,
        timeout_graceful_shutdown=1,
    )
    server = uvicorn.Server(config)
    server_holder.append(server)
    server.run()


if __name__ == "__main__":
    main()
