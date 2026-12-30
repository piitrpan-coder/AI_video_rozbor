"""Jednoduchý správce úloh na pozadí pro sledování postupu a zrušení zpracování."""

from __future__ import annotations

import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional


@dataclass
class JobRecord:
    id: str
    kind: str
    status: str = "queued"  # queued | running | completed | failed | cancelled
    phase: str = "Čekám na spuštění…"
    phase_index: int = 0
    total_phases: int = 4
    progress_pct: float = 0.0
    detail: str = ""
    started_at: float = field(default_factory=time.monotonic)
    finished_at: Optional[float] = None
    result: Any = None
    error: Optional[str] = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    active_proc: Optional[subprocess.Popen[str]] = None

    def to_dict(self) -> dict[str, Any]:
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        return {
            "id": self.id,
            "kind": self.kind,
            "status": self.status,
            "phase": self.phase,
            "phase_index": self.phase_index,
            "total_phases": self.total_phases,
            "progress_pct": round(max(0.0, min(100.0, self.progress_pct)), 1),
            "detail": self.detail,
            "elapsed_sec": round(max(0.0, end - self.started_at), 1),
            "result": self.result,
            "error": self.error,
        }


class JobManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, JobRecord] = {}

    def start(self, kind: str, target: Callable[[JobRecord], Any]) -> JobRecord:
        job_id = uuid.uuid4().hex[:12]
        job = JobRecord(id=job_id, kind=kind)
        with self._lock:
            self._jobs[job_id] = job
            # Udržíme paměť malou: ponecháme max. 40 posledních úloh
            if len(self._jobs) > 40:
                oldest = sorted(self._jobs.values(), key=lambda j: j.started_at)
                for item in oldest[:-40]:
                    if item.status in ("completed", "failed", "cancelled"):
                        self._jobs.pop(item.id, None)

        def runner() -> None:
            job.status = "running"
            try:
                res = target(job)
                if job.cancel_event.is_set():
                    job.status = "cancelled"
                    job.phase = "Zrušeno uživatelem"
                else:
                    job.result = res
                    job.progress_pct = 100.0
                    job.phase = "Hotovo"
                    job.status = "completed"
            except Exception as exc:
                if job.cancel_event.is_set():
                    job.status = "cancelled"
                    job.phase = "Zrušeno uživatelem"
                else:
                    job.status = "failed"
                    job.error = str(exc)
                    job.phase = "Chyba při zpracování"
            finally:
                job.active_proc = None
                job.finished_at = time.monotonic()

        thread = threading.Thread(target=runner, name=f"job-{job_id}", daemon=True)
        thread.start()
        return job

    def get(self, job_id: str) -> Optional[JobRecord]:
        with self._lock:
            return self._jobs.get(job_id)

    def cancel(self, job_id: str) -> Optional[JobRecord]:
        job = self.get(job_id)
        if not job:
            return None
        if job.status in ("completed", "failed", "cancelled"):
            return job
        job.cancel_event.set()
        job.phase = "Ruším zpracování…"
        proc = job.active_proc
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        return job


job_manager = JobManager()
