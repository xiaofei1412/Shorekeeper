"""Exercise the Shorekeeper text API over the authenticated loopback listener."""

import argparse
import http.client
import json
from pathlib import Path
import sys
from urllib.parse import urlencode
from uuid import uuid4

from websockets.exceptions import ConnectionClosedOK, InvalidStatus
from websockets.sync.client import connect

from shorekeeper.config import DEFAULT_PORT, HOST, SESSION_TOKEN_PATH, read_session_token


def show(data) -> None:
    print(json.dumps(data, ensure_ascii=False), flush=True)


def request(port: int, headers: dict, method: str, path: str, payload=None):
    connection = http.client.HTTPConnection(HOST, port, timeout=5)
    try:
        connection.request(method, path, json.dumps(payload) if payload is not None else None, headers)
        with connection.getresponse() as response:
            data = json.load(response)
            show(data)
            return data if response.status < 400 else None
    finally:
        connection.close()


def stream(port: int, headers: dict, job_id: str, after: int) -> int:
    query = urlencode({"job_id": job_id, "after_seq": after})
    try:
        with connect(f"ws://{HOST}:{port}/api/v1/stream?{query}", proxy=None,
                     additional_headers={"Authorization": headers["Authorization"]}) as connection:
            while True:
                frame = json.loads(connection.recv(timeout=120))
                show(frame)
                if frame["type"] in ("completed", "cancelled", "failed"):
                    return int(frame["type"] == "failed")
    except ConnectionClosedOK:
        return 0
    except InvalidStatus as exc:
        show(json.loads(exc.response.body))
        return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--token-file", type=Path, default=SESSION_TOKEN_PATH)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    actions = parser.add_subparsers(dest="action", required=True)
    send = actions.add_parser("send", help="Submit UTF-8 text read from stdin, then follow the reply")
    send.add_argument("--key", default=None, help="Reuse the same key when retrying a submission")
    follow = actions.add_parser("stream")
    follow.add_argument("job_id")
    follow.add_argument("--after-seq", type=int, default=0)
    history = actions.add_parser("history")
    history.add_argument("--after-seq", type=int, default=0)
    cancel = actions.add_parser("cancel")
    cancel.add_argument("job_id")
    args = parser.parse_args()

    try:
        headers = {"Authorization": f"Bearer {read_session_token(args.token_file)}",
                   "Content-Type": "application/json"}
        if args.action == "send":
            data = request(args.port, headers, "POST", "/api/v1/events",
                           {"text": sys.stdin.read(), "idempotency_key": args.key or str(uuid4())})
            return 1 if data is None else stream(args.port, headers, data["job_id"], 0)
        if args.action == "stream":
            return stream(args.port, headers, args.job_id, args.after_seq)
        if args.action == "history":
            path = f"/api/v1/events?after_seq={args.after_seq}"
            return int(request(args.port, headers, "GET", path) is None)
        return int(request(args.port, headers, "POST", f"/api/v1/jobs/{args.job_id}/cancel") is None)
    except (OSError, ValueError, http.client.HTTPException):
        print("The local service or its session file could not be used.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
