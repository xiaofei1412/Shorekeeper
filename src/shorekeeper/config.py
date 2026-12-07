from dataclasses import dataclass
from pathlib import Path
import re
import secrets
import tomllib


HOST = "127.0.0.1"
DEFAULT_PORT = 8765
SESSION_TOKEN_PATH = Path(__file__).resolve().parents[2] / "local" / "runtime" / "session.token"


def load_session_token(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as handle:
            handle.write(secrets.token_urlsafe(32) + "\n")
    except FileExistsError:
        pass
    return read_session_token(path)


def read_session_token(path: Path) -> str:
    token = path.read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise ValueError("Session token file is invalid; remove it to generate a new session token.")
    return token


@dataclass(frozen=True)
class CoreConfig:
    database: Path
    max_pending: int = 8
    max_pending_per_scope: int = 4
    inference_port: int | None = None
    inference_token_file: Path | None = None

    @classmethod
    def load(cls, path: Path) -> "CoreConfig":
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
        dialogue = raw["dialogue"]
        inference = raw.get("inference")
        if (set(raw) - {"dialogue", "inference"}
                or set(dialogue) - {"database", "max_pending", "max_pending_per_scope"}
                or (inference is not None and set(inference) != {"port", "token_file"})):
            raise ValueError("Invalid core configuration keys")

        def local_path(value: str) -> Path:
            if not isinstance(value, str) or not value.strip():
                raise ValueError("A configuration path is empty or invalid")
            return (path.resolve().parent / value).resolve()

        maximum = dialogue.get("max_pending", 8)
        scope_maximum = dialogue.get("max_pending_per_scope", 4)
        if (type(maximum) is not int or type(scope_maximum) is not int
                or not 1 <= scope_maximum <= maximum <= 1024):
            raise ValueError("Invalid dialogue queue limits")
        database = local_path(dialogue["database"])
        if inference is None:
            return cls(database, maximum, scope_maximum)
        port = inference["port"]
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Invalid inference port")
        return cls(database, maximum, scope_maximum, port, local_path(inference["token_file"]))
