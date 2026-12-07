import argparse
from pathlib import Path
import socket

import uvicorn

from shorekeeper.app import create_app
from shorekeeper.config import CoreConfig, DEFAULT_PORT, HOST, SESSION_TOKEN_PATH, load_session_token


def main() -> None:
    parser = argparse.ArgumentParser(description="Shorekeeper local API")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--token-file", type=Path, default=SESSION_TOKEN_PATH)
    parser.add_argument("--tts-config", type=Path, help="Explicit private TTS configuration; omitted disables TTS")
    parser.add_argument("--core-config", type=Path, help="Explicit private dialogue configuration")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")

    # Reserve the actual listener before startup, so port-conflict checks cannot race.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind((HOST, args.port))
            listener.listen(128)
        except OSError:
            parser.exit(1, f"Cannot listen on {HOST}:{args.port}; port is in use or unavailable. Try --port.\n")

        token_path = args.token_file
        try:
            token = load_session_token(token_path)
        except (OSError, UnicodeError, ValueError):
            parser.exit(1, f"Cannot load session token at {token_path}; check or remove the file and retry.\n")
        print(f"Local session token file: {token_path}", flush=True)
        try:
            core_config = CoreConfig.load(args.core_config) if args.core_config else None
            app = create_app(token, args.tts_config, core_config=core_config)
        except (OSError, UnicodeError, ValueError, KeyError, TypeError):
            parser.exit(1, "Cannot load the private core configuration or inference credentials.\n")
        config = uvicorn.Config(
            app, host=HOST, port=args.port, ws="websockets-sansio",
            access_log=False, proxy_headers=False,
        )
        uvicorn.Server(config).run(sockets=[listener])


if __name__ == "__main__":
    main()
