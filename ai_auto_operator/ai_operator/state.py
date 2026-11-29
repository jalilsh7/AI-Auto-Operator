"""Atomic, thread-safe persistence for resumable operator runs."""
import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path


class StateStore:
    SCHEMA_VERSION = 2

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()

    def load(self, mission_hash: str = ""):
        with self._lock:
            if not self.path.exists():
                return None
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("state root must be an object")
                if mission_hash and data.get("mission_hash") != mission_hash:
                    return None
                return data
            except (OSError, ValueError, json.JSONDecodeError):
                backup = self.path.with_suffix(self.path.suffix + ".corrupt")
                try:
                    os.replace(self.path, backup)
                except OSError:
                    pass
                return None

    def save(self, mission_hash: str, **updates):
        with self._lock:
            current = {}
            if self.path.exists():
                try:
                    loaded = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict) and loaded.get("mission_hash") == mission_hash:
                        current = loaded
                except (OSError, ValueError, json.JSONDecodeError):
                    current = {}
            current.update(updates)
            current.update({
                "schema_version": self.SCHEMA_VERSION,
                "mission_hash": mission_hash,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            })
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(
                prefix=self.path.name + ".", suffix=".tmp", dir=str(self.path.parent)
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    json.dump(current, handle, ensure_ascii=False, indent=2)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp_name, self.path)
            except Exception:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
                raise
            return current
