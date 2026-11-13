"""Bounded asynchronous jobs with restart-aware persisted status."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from threading import BoundedSemaphore, Lock
from uuid import uuid4

from .store import ID


class Jobs:
    def __init__(self, directory: Path, workers: int = 2, capacity: int = 8):
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="video-job")
        self.slots = BoundedSemaphore(capacity)
        self.lock = Lock()
        self.closed = False
        for path in directory.glob("*.json"):
            record = json.loads(path.read_text())
            if record["status"] in {"queued", "running"}:
                record.update(status="failed", error="Server restarted before this job completed; submit it again")
                self._save(record)

    def _save(self, record: dict):
        path = self.directory / (record["job_id"] + ".json")
        temp = path.with_suffix(".tmp")
        with self.lock:
            temp.write_text(json.dumps(record), encoding="utf-8")
            temp.replace(path)

    def submit(self, operation: str, function) -> dict:
        if self.closed:
            raise ValueError("Job service is closed")
        if not self.slots.acquire(blocking=False):
            raise ValueError("Job queue is full; wait for an existing job to complete")
        record = {"job_id": uuid4().hex, "operation": operation, "status": "queued",
                  "created_at": datetime.now(timezone.utc).isoformat()}
        self._save(record)

        def run():
            try:
                record["status"] = "running"
                self._save(record)
                result = function()
                json.dumps(result, allow_nan=False)
                record["result"] = result
                record["status"] = "completed"
            except Exception as exc:
                logging.getLogger(__name__).exception("Media job failed: %s", record["job_id"])
                record.update(status="failed", error=str(exc)[:2000])
            finally:
                record["finished_at"] = datetime.now(timezone.utc).isoformat()
                self._save(record)
                self.slots.release()

        self.pool.submit(run)
        return {"job_id": record["job_id"], "operation": operation, "status": "queued", "poll_after_seconds": 3}

    def get(self, job_id: str) -> dict:
        if not ID.fullmatch(job_id):
            raise ValueError("Invalid job ID")
        path = self.directory / (job_id + ".json")
        if not path.is_file():
            raise ValueError("Unknown job ID")
        return json.loads(path.read_text(encoding="utf-8"))

    def close(self):
        self.closed = True
        self.pool.shutdown(wait=True)
