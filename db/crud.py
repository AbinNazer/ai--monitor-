from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from db.models import Alert, ContainerState, PodState, ProcessState


async def get_open_alert(session: AsyncSession, target: str, alert_type: str) -> Alert | None:
    result = await session.execute(
        select(Alert).where(
            Alert.target == target,
            Alert.alert_type == alert_type,
            Alert.status == "open",
        )
    )
    return result.scalar_one_or_none()


async def get_active_alerts(session: AsyncSession):
    result = await session.execute(
        select(Alert).where(Alert.status == "open").order_by(Alert.first_seen.desc())
    )
    return list(result.scalars())


async def get_alerts_since(session: AsyncSession, since):
    result = await session.execute(
        select(Alert).where(Alert.first_seen >= since).order_by(Alert.first_seen.desc())
    )
    return list(result.scalars())


async def create_or_bump_alert(session: AsyncSession, target: str, alert_type: str, raw_metrics: dict) -> Alert:
    alert = await get_open_alert(session, target, alert_type)
    if alert:
        alert.breach_count += 1
        alert.raw_metrics = raw_metrics
    else:
        alert = Alert(target=target, alert_type=alert_type, raw_metrics=raw_metrics, breach_count=1)
        session.add(alert)
    await session.commit()
    await session.refresh(alert)
    return alert


async def mark_diagnosed(session: AsyncSession, alert: Alert, diagnosis: str):
    alert.diagnosis = diagnosis
    alert.notified = True
    await session.commit()


async def resolve_alert(session: AsyncSession, target: str, alert_type: str):
    alert = await get_open_alert(session, target, alert_type)
    if alert:
        was_notified = alert.notified
        alert.status = "resolved"
        from datetime import datetime, timezone
        alert.resolved_at = datetime.now(timezone.utc)
        await session.commit()
        return was_notified
    return False


async def get_container_states(session: AsyncSession):
    result = await session.execute(select(ContainerState))
    return {item.name: item for item in result.scalars()}


async def get_process_states(session: AsyncSession):
    result = await session.execute(select(ProcessState))
    return {item.name: item for item in result.scalars()}


async def touch_process_state(session, name, high, now):
    state = await session.get(ProcessState, name)
    if state is None:
        state = ProcessState(name=name)
        session.add(state)
    state.high_since = state.high_since if high and state.high_since else (now if high else None)
    await session.flush()
    return state


async def touch_container_state(session, name, status, exit_code, now):
    state = await session.get(ContainerState, name)
    if state is None:
        state = ContainerState(name=name)
        session.add(state)
    state.last_status = status
    state.last_exit_code = exit_code
    if status == "running":
        state.last_seen_running = now
        state.missing_since = None
    elif state.missing_since is None:
        state.missing_since = now
    await session.flush()
    return state


async def mark_container_missing(session, name, now):
    state = await session.get(ContainerState, name)
    if state and state.missing_since is None:
        state.missing_since = now
        await session.flush()


async def get_pod_states(session):
    result = await session.execute(select(PodState))
    return {item.name: item for item in result.scalars()}


async def touch_pod_state(session, key, namespace, phase, waiting_reason, restarts, bad, now):
    state = await session.get(PodState, key)
    if state is None:
        state = PodState(name=key, namespace=namespace)
        session.add(state)
    state.last_phase = phase
    state.last_waiting_reason = waiting_reason
    state.last_restarts = restarts
    state.bad_since = now if bad and state.bad_since is None else (state.bad_since if bad else None)
    await session.flush()
    return state


async def reset_alert(session, target, alert_type):
    alert = await get_open_alert(session, target, alert_type)
    if alert:
        alert.breach_count = 0
        alert.notified = False
        alert.diagnosis = None
        alert.raw_metrics = {}
        await session.flush()
