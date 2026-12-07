"""Fetch pinned M00 artifacts with resumable, size-checked ranges."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import re
from time import sleep
from pathlib import Path
import shutil
import subprocess


LOCK = Path(__file__).resolve().parents[2] / "configs" / "model-lock.json"
CHUNK = 64 * 1024 * 1024


def digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def fetch_range(url: str, start: int, size: int, path: Path) -> Path:
    if path.is_file() and path.stat().st_size == size:
        return path

    temporary = path.with_suffix(".partial")
    piece = path.with_suffix(".piece")
    failures = 0
    offset = temporary.stat().st_size if temporary.exists() else 0
    while offset < size:
        piece.unlink(missing_ok=True)
        result = subprocess.run(
            [
                "curl.exe", "--fail", "--location", "--silent", "--show-error",
                "--connect-timeout", "10", "--max-time", "75",
                "--range", f"{start + offset}-{start + size - 1}",
                "--output", str(piece), "--write-out", "%{http_code} %header{content-range}", url,
            ],
            capture_output=True, text=True,
        )
        received = piece.stat().st_size if piece.exists() else 0
        response = re.fullmatch(r"206 bytes (\d+)-(\d+)/\d+", result.stdout.strip())
        if (response is not None and int(response[1]) == start + offset
                and 0 < received <= int(response[2]) - int(response[1]) + 1 <= size - offset):
            with temporary.open("ab") as output, piece.open("rb") as source:
                shutil.copyfileobj(source, output)
            piece.unlink()
            offset += received
            failures = 0
        else:
            piece.unlink(missing_ok=True)
            failures += 1
            if failures >= 4:
                raise RuntimeError(f"Range {start + offset} stalled for {path.parent.name}: "
                                   f"HTTP {result.stdout}; curl exit {result.returncode}")
            sleep(min(failures * 2, 6))
    if offset != size:
        raise ValueError(f"Unexpected persisted size for {path.name} at byte {start}")
    temporary.replace(path)
    return path


def verify(path: Path, artifact: dict) -> None:
    actual = digest(path)
    if path.stat().st_size != artifact["bytes"] or actual != artifact["sha256"]:
        raise ValueError(f"{path.name} integrity check failed (SHA-256 {actual})")
    print(f"verified {artifact['name']} {actual}", flush=True)


def fetch(artifact: dict, url_template: str, destination: Path, workers: int) -> None:
    target = destination / artifact["name"]
    if target.exists():
        verify(target, artifact)
        return

    size = artifact["bytes"]
    staging = destination / (target.name + ".ranges")
    staging.mkdir(parents=True, exist_ok=True)
    url = url_template.format(name=target.name)
    chunks = list(range(0, size, CHUNK))
    assembled = staging / "assembled"
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(fetch_range, url, start, min(CHUNK, size - start),
                        staging / f"{start:014d}.range")
            for start in chunks
        ]
        try:
            for index, future in enumerate(as_completed(futures), start=1):
                future.result()
                if index == len(chunks) or index % 16 == 0:
                    print(f"{target.name} {index}/{len(chunks)} ranges", flush=True)
        except (RuntimeError, OSError, ValueError, KeyboardInterrupt):
            for future in futures:
                future.cancel()
            raise
    with assembled.open("wb") as output:
        for future in futures:
            with future.result().open("rb") as part:
                shutil.copyfileobj(part, output, length=1024 * 1024)

    verify(assembled, artifact)
    assembled.replace(target)
    for start in chunks:
        (staging / f"{start:014d}.range").unlink()
    staging.rmdir()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("weights", "cuda-13.5", "cuda-12.4"))
    parser.add_argument("destination", type=Path)
    parser.add_argument("--workers", type=int, default=12, choices=range(1, 33))
    parser.add_argument("--file", help="fetch only this pinned file")
    parser.add_argument("--modelscope", action="store_true", help="use the SHA-matched ModelScope mirror")
    args = parser.parse_args()
    if args.modelscope and args.kind != "weights":
        parser.error("--modelscope applies only to model weights")
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    if args.kind == "weights":
        model = lock["gguf"]
        artifacts = model["files"]
        if args.modelscope:
            mirror = model["download_mirror"]
            url = (f"https://{mirror['host']}/api/v1/models/{mirror['id']}/repo"
                   f"?Revision={mirror['revision']}&FilePath={{name}}")
        else:
            url = f"https://huggingface.co/{model['id']}/resolve/{model['revision']}/{{name}}?download=true"
    else:
        runtime = lock["runtime"]
        artifacts = [asset for asset in runtime["archives"] if args.kind in asset["name"]]
        url = f"https://github.com/{runtime['repository']}/releases/download/{runtime['tag']}/{{name}}"
    if args.file:
        artifacts = [asset for asset in artifacts if asset["name"] == args.file]
        if not artifacts:
            parser.error("file is absent from selected lock group")
    args.destination.mkdir(parents=True, exist_ok=True)
    for artifact in artifacts:
        fetch(artifact, url, args.destination, args.workers)


if __name__ == "__main__":
    main()
