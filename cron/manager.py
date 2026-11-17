import asyncio
from datetime import datetime, timezone
from croniter import croniter
from db.models import CronJob, CronRun
from db.session import SessionLocal
from sqlalchemy import select
import config


def next_run(schedule: str, now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    return croniter(schedule, now).get_next(datetime).astimezone(timezone.utc)


async def list_jobs():
    async with SessionLocal() as session:
        result = await session.execute(select(CronJob).order_by(CronJob.name))
        return list(result.scalars())


async def add_job(name: str, schedule: str, command: str, notify_success: bool = True):
    croniter(schedule, datetime.now(timezone.utc))
    async with SessionLocal() as session:
        job = await session.get(CronJob, name)
        if job:
            raise ValueError(f"A cron job named `{name}` already exists")
        now = datetime.now(timezone.utc)
        session.add(CronJob(name=name, schedule=schedule, command=command,
                            notify_success=notify_success, next_run=next_run(schedule, now)))
        await session.commit()


async def set_enabled(name: str, enabled: bool):
    async with SessionLocal() as session:
        job = await session.get(CronJob, name)
        if not job:
            raise ValueError(f"Unknown cron job `{name}`")
        job.enabled = enabled
        if enabled:
            job.next_run = next_run(job.schedule)
        await session.commit()


async def delete_job(name: str):
    async with SessionLocal() as session:
        job = await session.get(CronJob, name)
        if not job:
            raise ValueError(f"Unknown cron job `{name}`")
        await session.delete(job)
        await session.commit()


async def run_due_jobs(post_message):
    now = datetime.now(timezone.utc)
    async with SessionLocal() as session:
        result = await session.execute(select(CronJob).where(CronJob.enabled == True))
        jobs = list(result.scalars())
    for job in jobs:
        if not job.next_run or job.next_run > now:
            continue
        started = datetime.now(timezone.utc)
        proc = await asyncio.create_subprocess_shell(job.command, stdout=asyncio.subprocess.PIPE,
                                                     stderr=asyncio.subprocess.STDOUT)
        timed_out = False
        try:
            stdout, _ = await asyncio.wait_for(
                proc.communicate(), timeout=config.CRON_JOB_TIMEOUT_SECONDS
            )
        except asyncio.TimeoutError:
            timed_out = True
            proc.kill()
            stdout, _ = await proc.communicate()
        output = stdout.decode(errors="replace")[-6000:]
        if timed_out:
            output = (f"Job timed out after {config.CRON_JOB_TIMEOUT_SECONDS} seconds and was killed.\n"
                      + output)[-6000:]
            exit_code = -9
        else:
            exit_code = proc.returncode
        finished = datetime.now(timezone.utc)
        async with SessionLocal() as session:
            current = await session.get(CronJob, job.name)
            if not current:
                continue
            current.last_started = started
            current.last_finished = finished
            current.last_exit_code = exit_code
            current.last_output = output
            current.next_run = next_run(current.schedule, finished)
            session.add(CronRun(job_name=current.name, started_at=started, finished_at=finished,
                                exit_code=exit_code, output=output))
            await session.commit()
        if exit_code != 0 or job.notify_success:
            status = "✅ completed" if exit_code == 0 else "🚨 failed"
            await post_message(f"{status}: cron job `{job.name}`\nExit code: {exit_code}\n```text\n{output[-3000:]}\n```")
