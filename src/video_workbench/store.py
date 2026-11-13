"""Managed file IDs: clients never choose arbitrary output paths."""
import json
import mimetypes
from pathlib import Path
import re
import shutil
from uuid import uuid4

ID = re.compile(r"^[a-f0-9]{32}$")
MEDIA_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac"}


class Store:
    def __init__(self, root: Path, max_bytes: int):
        self.root = root.resolve()
        self.max_bytes = max_bytes
        for name in ("inbox", "assets", "work", "jobs", "models"):
            (self.root / name).mkdir(parents=True, exist_ok=True)

    def workdir(self) -> Path:
        path = self.root / "work" / uuid4().hex
        path.mkdir()
        return path

    def inbox_path(self, relative_path: str) -> Path:
        root = (self.root / "inbox").resolve()
        path = (root / relative_path).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError("Source must be an existing file inside the configured inbox")
        if path.suffix.lower() not in MEDIA_SUFFIXES:
            raise ValueError("Unsupported media extension")
        if path.stat().st_size > self.max_bytes:
            raise ValueError("File exceeds configured upload limit")
        return path

    def add(self, source: Path, *, name: str | None = None, kind: str = "media", metadata: dict | None = None) -> dict:
        if not source.is_file() or source.stat().st_size > self.max_bytes:
            raise ValueError("Missing artifact or artifact exceeds file limit")
        asset_id = uuid4().hex
        directory = self.root / "assets" / asset_id
        directory.mkdir()
        safe_name = re.sub(r"[^a-zA-Z0-9._-]", "_", Path(name or source.name).name)[:160] or "artifact"
        if safe_name in {".", "..", "record.json"}:
            safe_name = "artifact_" + safe_name.replace(".", "_")
        destination = directory / safe_name
        shutil.copyfile(source, destination)
        record = {"asset_id": asset_id, "name": safe_name, "kind": kind,
                  "mime_type": mimetypes.guess_type(safe_name)[0] or "application/octet-stream",
                  "size_bytes": destination.stat().st_size, "metadata": metadata or {}}
        (directory / "record.json").write_text(json.dumps(record), encoding="utf-8")
        return record

    def record(self, asset_id: str) -> dict:
        if not ID.fullmatch(asset_id):
            raise ValueError("Invalid asset ID")
        asset_root = (self.root / "assets").resolve()
        directory = (asset_root / asset_id).resolve()
        if not directory.is_relative_to(asset_root) or directory == asset_root:
            raise ValueError("Asset directory escapes managed storage")
        path = directory / "record.json"
        if not path.resolve().is_relative_to(directory):
            raise ValueError("Asset record escapes managed storage")
        if not path.is_file():
            raise ValueError("Unknown asset ID")
        return json.loads(path.read_text(encoding="utf-8"))

    def path(self, asset_id: str) -> Path:
        record = self.record(asset_id)
        directory = (self.root / "assets" / asset_id).resolve()
        path = (directory / record["name"]).resolve()
        if not path.is_relative_to(directory) or not path.is_file():
            raise ValueError("Artifact is unavailable")
        return path
