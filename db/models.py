from datetime import datetime
from sqlalchemy import String, Integer, Float, DateTime, JSON, Boolean, Text, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Alert(Base):
    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    target: Mapped[str] = mapped_column(String(255), index=True)       # container/pod name
    alert_type: Mapped[str] = mapped_column(String(64))                 # cpu_high, mem_high, restart_loop, crashloop...
    status: Mapped[str] = mapped_column(String(16), default="open")     # open | resolved
    breach_count: Mapped[int] = mapped_column(Integer, default=1)

    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    raw_metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    diagnosis: Mapped[str | None] = mapped_column(String, nullable=True)
    notified: Mapped[bool] = mapped_column(default=False)


class ContainerState(Base):
    __tablename__ = "container_states"
    name: Mapped[str] = mapped_column(String(255), primary_key=True)
    last_seen_running: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    missing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)


class ProcessState(Base):
    __tablename__ = "process_states"
    name: Mapped[str] = mapped_column(String(512), primary_key=True)
    high_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PodState(Base):
    __tablename__ = "pod_states"
    name: Mapped[str] = mapped_column(String(255), primary_key=True)
    namespace: Mapped[str] = mapped_column(String(255))
    bad_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_phase: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_waiting_reason: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_restarts: Mapped[int] = mapped_column(Integer, default=0)


class CronJob(Base):
    __tablename__ = "cron_jobs"

    name: Mapped[str] = mapped_column(String(128), primary_key=True)
    schedule: Mapped[str] = mapped_column(String(128))
    command: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_success: Mapped[bool] = mapped_column(Boolean, default=False)
    last_started: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_finished: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_output: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_run: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CronRun(Base):
    __tablename__ = "cron_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_name: Mapped[str] = mapped_column(String(128), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output: Mapped[str] = mapped_column(Text, default="")
