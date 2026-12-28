"""P12.2 Background OCR queue & idle/schedule governance (pauses when active or low RAM)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

QueueJobState = Literal["QUEUED", "RUNNING", "PAUSED_USER_ACTIVE", "PAUSED_LOW_MEMORY", "DONE"]


@dataclass
class ScheduledOcrJob:
    job_id: str
    total_pages: int
    completed_pages: int = 0
    priority: int = 10
    schedule_hour_start: int = 19  # e.g. after 7 pm local time
    state: QueueJobState = "QUEUED"
    avg_seconds_per_page: float = 4.0

    @property
    def eta_seconds(self) -> float:
        remaining = max(0, self.total_pages - self.completed_pages)
        return round(remaining * self.avg_seconds_per_page, 1)


@dataclass
class BackgroundOcrScheduler:
    """Resumable low-priority OCR scheduler respecting idle state and RG RAM floor."""

    ram_floor_mb: int = 1000
    jobs: list[ScheduledOcrJob] = field(default_factory=list)

    def enqueue(self, job: ScheduledOcrJob) -> None:
        self.jobs.append(job)
        self.jobs.sort(key=lambda j: (j.priority, j.job_id))

    def tick(
        self,
        *,
        now: datetime,
        user_idle: bool,
        available_ram_mb: int,
        pages_per_tick: int = 1,
    ) -> list[tuple[str, QueueJobState]]:
        updates: list[tuple[str, QueueJobState]] = []
        for job in self.jobs:
            if job.state == "DONE":
                continue
            if available_ram_mb < self.ram_floor_mb:
                job.state = "PAUSED_LOW_MEMORY"
                updates.append((job.job_id, job.state))
                continue
            in_window = now.hour >= job.schedule_hour_start or now.hour < 6
            if not user_idle and not in_window:
                job.state = "PAUSED_USER_ACTIVE"
                updates.append((job.job_id, job.state))
                continue
            job.state = "RUNNING"
            job.completed_pages = min(job.total_pages, job.completed_pages + pages_per_tick)
            if job.completed_pages >= job.total_pages:
                job.state = "DONE"
            updates.append((job.job_id, job.state))
            break  # One active page/job at a time on standard profile.
        return updates
