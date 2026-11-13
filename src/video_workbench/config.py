from dataclasses import dataclass
import os
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    token: str = ""
    public_url: str = ""
    allowed_download_hosts: tuple[str, ...] = ("files.oaiusercontent.com", ".oaiusercontent.com", "files.openai.com")
    max_file_bytes: int = 1024 * 1024 * 1024
    max_duration_seconds: int = 7200
    model_name: str = "base"
    device: str = "cpu"
    compute_type: str = "int8"

    @classmethod
    def from_env(cls):
        return cls(
            data_dir=Path(os.getenv("VIDEO_DATA_DIR", "data")).expanduser().resolve(),
            token=os.getenv("VIDEO_API_TOKEN", ""),
            public_url=os.getenv("VIDEO_PUBLIC_URL", "").rstrip("/"),
            allowed_download_hosts=tuple(x.strip().lower() for x in os.getenv(
                "VIDEO_DOWNLOAD_HOSTS", "files.oaiusercontent.com,.oaiusercontent.com,files.openai.com"
            ).split(",") if x.strip()),
            max_file_bytes=int(os.getenv("VIDEO_MAX_FILE_BYTES", str(1024**3))),
            max_duration_seconds=int(os.getenv("VIDEO_MAX_DURATION_SECONDS", "7200")),
            model_name=os.getenv("WHISPER_MODEL", "base"),
            device=os.getenv("WHISPER_DEVICE", "cpu"),
            compute_type=os.getenv("WHISPER_COMPUTE_TYPE", "int8"),
        )
