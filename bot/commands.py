import discord
import io
import re
import config
from datetime import datetime, timezone
from discord.ext import commands

from collectors.prometheus_client import PrometheusClient
from collectors.k3s_client import get_pod_ports, get_pods
from collectors.processes import get_elevated_processes, get_top_processes, get_top_users
from collectors.docker_stats import get_container_stats
from collectors.docker_control import container_exists, control_container
from logs_fetch.docker_logs import get_container_error_logs, get_container_logs, get_container_ports, get_container_states, list_all_containers, list_containers, summarize_logs
from logs_fetch.k3s_logs import get_pod_logs
from llm.client import ask
from bot.formatter import info_embed
from cron.manager import add_job, delete_job, list_jobs, set_enabled
from rules import thresholds
from db.session import SessionLocal
from db import crud

prom = PrometheusClient()


def _metric(value):
    return f"{value:.1f}%" if value is not None else "unavailable"


async def _status_embed():
    cpu = await prom.node_cpu_percent()
    mem = await prom.node_mem_percent()
    disk = await prom.node_disk_percent()
    fmt = lambda value: f"{value:.1f}%" if value is not None else "unavailable"
    containers = await get_container_states()
    visible_containers = [c for c in containers if not thresholds.is_ephemeral_container(c["name"])]
    running = [c for c in visible_containers if c["running"]]
    down = [c for c in visible_containers if not c["running"]]
    top_processes = await get_top_processes(limit=5)
    async with SessionLocal() as session:
        alerts = await crud.get_active_alerts(session)

    container_lines = [f"🟢 `{c['name']}` — {c['status']}" for c in running[:15]]
    container_lines += [f"🔴 `{c['name']}` — {c['status']}" for c in down[:15]]
    alert_lines = [f"🔴 `{a.alert_type}` — `{a.target}`" for a in alerts[:10]]
    content = (
        f"**Host**\nCPU: **{fmt(cpu)}** · Memory: **{fmt(mem)}** · Disk: **{fmt(disk)}**\n\n"
        f"**Containers** ({len(visible_containers)} total · {len(running)} running · {len(down)} down)\n"
        f"{chr(10).join(container_lines) or 'No containers found.'}\n\n"
        f"**Top processes**\n{top_processes}\n\n"
        f"**Active alerts** ({len(alerts)})\n"
        f"{chr(10).join(alert_lines) or '✅ No active alerts.'}"
    )
    return info_embed("📊 VPS monitoring status", content)


async def _ask_question(question: str):
    cpu = await prom.node_cpu_percent()
    mem = await prom.node_mem_percent()
    disk = await prom.node_disk_percent()
    stats = await get_container_stats()
    elevated_containers = [s for s in stats if s["cpu_percent"] > 5 or s["mem_percent"] > 5]
    elevated_processes = await get_elevated_processes(limit=20, threshold=5.0)
    pods = await get_pods(namespace=config.K3S_NAMESPACE)
    context = (
        f"Alert thresholds: CPU/Memory >= {config.CPU_PERCENT_THRESHOLD}%, Disk >= {config.DISK_PERCENT_THRESHOLD}%.\n"
        f"Host CPU: {_metric(cpu)}, Memory: {_metric(mem)}, Disk: {_metric(disk)}\n"
        f"Elevated containers (>5% CPU or memory): {elevated_containers or 'none'}\n"
        f"Elevated processes (>5% CPU or memory): {elevated_processes or 'none'}\nPods: {pods}"
    )
    return await ask(
        question + " Give a concise answer first and mention only relevant elevated resources. "
        "Use only these safe commands when necessary: `docker stats --no-stream`, `kubectl top pods`, "
        "`docker logs <name>`, or `docker restart <name>`.\n",
        context,
    )


async def _diagnose_resource_question(question: str):
    cpu = await prom.node_cpu_percent()
    mem = await prom.node_mem_percent()
    disk = await prom.node_disk_percent()
    container_stats = await get_container_stats()
    container_cpu = {item["name"]: item["cpu_percent"] for item in container_stats}
    container_mem = {item["name"]: item["mem_percent"] for item in container_stats}
    elevated_processes = await get_elevated_processes(limit=20, threshold=5.0)
    states = await get_container_states()
    question_lower = question.lower()
    matching = [item for item in states if item["name"].lower() in question_lower]
    container_scope = bool(matching) or any(word in question_lower for word in ("container", "docker", "containers"))
    all_scope = any(word in question_lower for word in ("everything", "all", "overall", "whole system"))
    if matching:
        names = {item["name"] for item in matching}
    else:
        names = set(container_cpu) | set(container_mem)
    selected = []
    for name in names:
        cpu_value = container_cpu.get(name, 0.0)
        mem_value = container_mem.get(name, 0.0)
        if matching or cpu_value > 5 or mem_value > 5:
            selected.append(f"{name}: CPU={cpu_value:.1f}%, MEM={mem_value:.1f}%")
    container_context = "\n".join(selected[:20]) or "none"
    context = (
        f"Alert thresholds: CPU/Memory >= {config.CPU_PERCENT_THRESHOLD}%, Disk >= {config.DISK_PERCENT_THRESHOLD}%.\n"
        f"Container metrics from docker stats (not cAdvisor):\n{container_context}"
    )
    if not container_scope or all_scope:
        context += f"\n\nHost CPU: {cpu:.1f}%\nHost memory: {mem:.1f}%\nHost disk: {disk:.1f}%\n\nElevated processes (>5% CPU or memory): {elevated_processes or 'none'}"
    ranking = sorted(
        ((name, container_cpu.get(name, 0.0), container_mem.get(name, 0.0)) for name in names),
        key=lambda item: item[1], reverse=True,
    )
    container_report = "\n".join(
        f"`{name}` — CPU **{cpu_value:.1f}%** · Memory **{mem_value:.1f}%**"
        for name, cpu_value, mem_value in ranking[:10]
    )
    if not container_report:
        container_report = "No container CPU/memory series were returned by Prometheus."
    report = f"**Current container usage**\n{container_report}"
    if not container_scope or all_scope:
        report = (
            f"**Host usage**\nCPU: **{_metric(cpu)}** · Memory: **{_metric(mem)}** · Disk: **{_metric(disk)}**\n\n"
            f"**Elevated VPS processes (>5%)**\n{elevated_processes or 'None'}\n\n{report}"
        )
    try:
        answer = await ask(
            question + (
                " Give a short, direct diagnosis first (1-3 sentences): is anything actually abnormal, "
                "and if so what and why. Only list specific processes or containers if they meaningfully "
                "contribute; do not list near-idle entries. If nothing is wrong, say so in one sentence "
                "and stop. If action is needed, give the most relevant concrete fix. Use only these safe "
                "commands when necessary: `docker stats --no-stream`, `kubectl top pods`, "
                "`docker logs <name>`, or `docker restart <name>`."
            ),
            context,
        )
    except Exception as error:
        print(f"Resource AI diagnosis failed: {type(error).__name__}: {error}", flush=True)
        answer = "AI explanation is currently unavailable. The live ranking above is still valid."
    return report + "\n\n**Diagnosis:**\n" + answer


async def _send_log_result(channel, title: str, output: str):
    lines = output.splitlines()
    preview = "\n".join(lines[-25:]) if len(lines) > 25 else output
    suffix = "\n\nFull output is attached." if len(lines) > 25 else ""
    embed = info_embed(title, f"```text\n{preview[-3600:]}\n```{suffix}")
    if len(lines) > 25:
        file = discord.File(io.BytesIO(output.encode()), filename="container-logs.txt")
        await channel.send(embed=embed, file=file)
    else:
        await channel.send(embed=embed)


async def _send_log_summary(channel, title: str, name: str, output: str):
    await channel.send(embed=info_embed(title, summarize_logs(output, name)))


async def _send_resource_result(channel, content: str):
    if len(content) <= 3800:
        await channel.send(embed=info_embed("AI resource diagnosis", content))
        return
    preview = content[:3600] + "\n\nFull diagnosis attached."
    file = discord.File(io.BytesIO(content.encode()), filename="resource-diagnosis.txt")
    await channel.send(embed=info_embed("AI resource diagnosis", preview), file=file)


async def _send_alert_history(channel, today_only: bool = False):
    async with SessionLocal() as session:
        if today_only:
            now = datetime.now(timezone.utc)
            since = now.replace(hour=0, minute=0, second=0, microsecond=0)
            alerts = await crud.get_alerts_since(session, since)
        else:
            alerts = await crud.get_active_alerts(session)
    if not alerts:
        title = "Alerts today" if today_only else "Active alerts"
        await channel.send(embed=info_embed(title, "✅ No alerts found."))
        return
    lines = []
    for alert in alerts[:25]:
        state = "OPEN" if alert.status == "open" else "RESOLVED"
        lines.append(
            f"{'🔴' if alert.status == 'open' else '✅'} **{state}** "
            f"`{alert.alert_type}` — `{alert.target}` · breaches: `{alert.breach_count}`"
        )
    title = "Alerts today" if today_only else "Active alerts"
    await channel.send(embed=info_embed(f"{title} ({len(alerts)})", "\n".join(lines)))


def _format_containers(output: str, down_only: bool = False) -> list[str]:
    rows = []
    for line in output.splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3:
            name, status, image = parts
            marker = "UP" if status.lower().startswith("up") else "DOWN"
            if down_only and marker != "DOWN":
                continue
            rows.append((marker, name, status, image))
    if not rows:
        return ["No containers found."]
    return [f"{'🟢' if state == 'UP' else '🔴'} **{state}** `{name}`\n{status} · `{image}`" for state, name, status, image in rows]


async def _send_container_result(channel, title: str, output: str, down_only: bool = False):
    formatted = _format_containers(output, down_only=down_only)
    chunks, current = [], []
    size = 0
    for line in formatted:
        if current and size + len(line) + 2 > 3500:
            chunks.append("\n\n".join(current))
            current, size = [], 0
        current.append(line)
        size += len(line) + 2
    if current:
        chunks.append("\n\n".join(current))
    for index, chunk in enumerate(chunks, 1):
        suffix = f" ({index}/{len(chunks)})" if len(chunks) > 1 else ""
        await channel.send(embed=info_embed(f"{title}{suffix}", chunk))


async def _send_container_usage(channel):
    stats = await get_container_stats()
    stats = [item for item in stats if not thresholds.is_ephemeral_container(item["name"])]
    stats.sort(key=lambda item: item["cpu_percent"], reverse=True)
    if not stats:
        await channel.send(embed=info_embed("Docker container usage", "No running containers returned CPU statistics."))
        return
    lines = [
        "**Live usage from `docker stats --no-stream`**",
        "Sorted by CPU usage. Stopped containers do not have live CPU statistics.\n",
    ]
    lines.extend(
        f"{'🔴' if item['cpu_percent'] >= config.CPU_PERCENT_THRESHOLD else '🟢'} "
        f"`{item['name']}` — CPU **{item['cpu_percent']:.1f}%** · "
        f"Memory **{item['mem_percent']:.1f}%** ({item.get('mem_usage') or 'unknown'})"
        for item in stats
    )
    content = "\n".join(lines)
    if len(content) <= 3800:
        await channel.send(embed=info_embed("Docker container usage", content))
    else:
        chunks, current, size = [], [], 0
        for line in lines:
            if current and size + len(line) + 1 > 3500:
                chunks.append("\n".join(current))
                current, size = [], 0
            current.append(line)
            size += len(line) + 1
        if current:
            chunks.append("\n".join(current))
        for index, chunk in enumerate(chunks, 1):
            await channel.send(embed=info_embed(f"Docker container usage ({index}/{len(chunks)})", chunk))


async def handle_natural_message(message: discord.Message) -> bool:
    """Handle ordinary human-language messages in the configured channel."""
    text = message.content.strip()
    lower = text.lower()
    if not text or lower.startswith(("!", "/")):
        return False

    if "alert" in lower and any(word in lower for word in ("active", "open")):
        await _send_alert_history(message.channel)
        return True
    if "alert" in lower and any(word in lower for word in ("today", "today's", "todays")):
        await _send_alert_history(message.channel, today_only=True)
        return True

    container_usage_request = (
        any(word in lower for word in ("container", "containers", "docker"))
        and any(word in lower for word in ("cpu", "memory", "ram", "usage", "resource", "utilization"))
        and not any(word in lower for word in ("why", "cause", "explain", "how", "problem", "fix"))
    )
    if container_usage_request:
        await _send_container_usage(message.channel)
        return True

    resource_question = (
        (
            any(word in lower for word in ("why", "cause", "causing", "explain", "fix", "problem", "which", "what", "using", "high", "too much"))
            or "is so" in lower
            or ("usage" in lower and any(word in lower for word in ("container", "docker", "system", "host", "vps")))
            or ("most" in lower and any(word in lower for word in ("cpu", "memory", "ram")))
        )
        and any(word in lower for word in ("cpu", "memory", "ram", "load", "resource"))
    )
    if resource_question:
        answer = await _diagnose_resource_question(text)
        await _send_resource_result(message.channel, answer)
        return True

    if lower.strip() in ("top", "top processes", "live top", "live processes") or (
        "top" in lower and any(word in lower for word in ("process", "user", "cpu", "memory", "ram"))
    ):
        output = await get_top_users() if "user" in lower else await get_top_processes()
        await message.channel.send(embed=info_embed("VPS process usage", output))
        return True

    control_match = re.search(
        r"\b(restart|stop|start)\b\s+(?:the\s+)?(?:container\s+)?([\w.-]+)",
        text,
        re.IGNORECASE,
    )
    if control_match:
        action, name = control_match.groups()
        action = action.lower()
        if not await container_exists(name):
            await message.channel.send(embed=info_embed("Container not found", f"No container named `{name}` exists."))
            return True
        success, output = await control_container(name, action)
        status = "✅ Completed" if success else "❌ Failed"
        await message.channel.send(embed=info_embed(f"{status}: {action} `{name}`", output))
        return True

    if any(word in lower for word in ("container", "docker")) and any(
        word in lower for word in ("show", "list", "running", "which", "status", "check", "are", "is")
    ):
        include_stopped = any(word in lower for word in ("down", "stopped", "exited", "not running", "all"))
        output = await (list_all_containers() if include_stopped else list_containers())
        down_only = any(word in lower for word in ("down", "stopped", "exited", "not running")) and "all" not in lower
        title = "Down Docker containers" if down_only else ("All Docker containers" if include_stopped else "Running Docker containers")
        await _send_container_result(message.channel, title, output, down_only=down_only)
        return True

    if any(word in lower for word in ("pod", "kubernetes", "k8s")) and any(
        word in lower for word in ("show", "list", "running", "health", "status")
    ):
        pods = await get_pods()
        lines = [f"`{p['namespace']}/{p['name']}` — {p['phase']} — restarts: {p['restarts']}" for p in pods]
        await message.channel.send(embed=info_embed("Pods", "\n".join(lines) or "No pods found"))
        return True

    is_error_log_request = any(word in lower for word in ("error", "errors", "exception", "failed", "failure")) and any(
        word in lower for word in ("for", "from", "of", "on", "in", "container")
    )
    if "log" in lower or is_error_log_request:
        words = text.split()
        marker = next((i for i, word in enumerate(words) if word.lower() in ("for", "from", "of", "on", "in")), None)
        name = words[marker + 1] if marker is not None and marker + 1 < len(words) else (words[-1] if len(words) > 1 else "")
        # Natural-language punctuation should never become part of a Docker
        # or Kubernetes object name (e.g. "logs for api?").
        name = name.strip("`.,!?;:()[]{}")
        if name:
            source = "k3s" if any(word in lower for word in ("pod", "kubernetes", "k8s")) else "docker"
            full_requested = any(word in lower for word in ("full", "everything", "all lines", "complete", "expand", "dump"))
            if source == "docker" and any(word in lower for word in ("error", "errors", "failed", "failure", "exception")):
                if full_requested:
                    output = await get_container_error_logs(name)
                    await _send_log_result(message.channel, f"Errors in {name} (last 24 hours)", output)
                else:
                    output = await get_container_logs(name, tail=200)
                    await _send_log_summary(message.channel, f"Errors in {name} (last 24 hours)", name, output)
            else:
                if source == "k3s":
                    namespace = config.K3S_NAMESPACE if config.K3S_NAMESPACE not in ("all", "*") else "default"
                    if "/" in name:
                        namespace, name = name.split("/", 1)
                    namespace_match = re.search(r"\b(?:in|namespace)\s+([\w.-]+)", lower)
                    if namespace_match:
                        namespace = namespace_match.group(1)
                    output = await get_pod_logs(name, namespace=namespace)
                else:
                    output = await get_container_logs(name, tail=None)
                if full_requested:
                    await _send_log_result(message.channel, f"Logs: {name} (full)", output)
                else:
                    await _send_log_summary(message.channel, f"Logs: {name}", name, output)
            return True

    if any(word in lower for word in ("port", "ports")):
        words = text.rstrip("?.!").split()
        name = words[-1].strip("`.,") if len(words) > 1 else ""
        is_pod = any(word in lower for word in ("pod", "kubernetes", "k8s"))
        if is_pod:
            namespace = config.K3S_NAMESPACE if config.K3S_NAMESPACE not in ("all", "*") else "default"
            if "/" in name:
                namespace, name = name.split("/", 1)
            output = await get_pod_ports(name, namespace=namespace)
            await message.channel.send(embed=info_embed(f"Ports: {namespace}/{name}", f"```text\n{output}\n```"))
        else:
            output = await get_container_ports(name)
            await message.channel.send(embed=info_embed(f"Ports: {name}", f"```text\n{output}\n```"))
        return True

    if any(word in lower for word in ("status", "health", "cpu", "memory", "ram", "disk")) and not any(
        word in lower for word in ("why", "explain", "how", "what should")
    ):
        await message.channel.send(embed=await _status_embed())
        return True

    answer = await _ask_question(text)
    await message.channel.send(embed=info_embed("AI answer", answer))
    return True


class MonitorCommands(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.hybrid_command(name="status", aliases=["health"])
    async def status(self, ctx: commands.Context):
        await ctx.send(embed=await _status_embed())

    @commands.hybrid_command(name="top")
    async def top(self, ctx: commands.Context, view: str = "processes"):
        output = await get_top_users() if view.lower() in ("users", "user") else await get_top_processes()
        await ctx.send(embed=info_embed("VPS process usage", output))

    @commands.hybrid_command(name="containers", aliases=["docker"])
    async def containers(self, ctx: commands.Context):
        output = await list_containers()
        await _send_container_result(ctx.channel, "Running Docker containers", output)

    @commands.hybrid_command(name="pods", aliases=["k8s"])
    async def pods(self, ctx: commands.Context):
        pods = await get_pods(namespace=config.K3S_NAMESPACE)
        lines = [f"{p['name']} — {p['phase']} — restarts: {p['restarts']}" for p in pods]
        await ctx.send(embed=info_embed("Pods", "\n".join(lines) or "No pods found"))

    @commands.hybrid_command(name="logs")
    async def logs(self, ctx: commands.Context, name: str, mode: str = "summary", source: str = "docker"):
        if source == "k3s":
            output = await get_pod_logs(name)
        else:
            output = await get_container_logs(name)
        if mode.lower() == "full":
            await _send_log_result(ctx.channel, f"Logs: {name} (full)", output)
        else:
            await _send_log_summary(ctx.channel, f"Logs: {name}", name, output)

    @commands.hybrid_command(name="ask")
    async def ask_cmd(self, ctx: commands.Context, *, question: str):
        answer = await _ask_question(question)
        await ctx.send(embed=info_embed("AI answer", answer))

    @commands.hybrid_command(name="cron_add")
    async def cron_add(self, ctx: commands.Context, name: str, schedule: str, *, command: str):
        """Add a monitor-managed cron job. Example: /cron_add backup '0 2 * * *' /opt/backup.sh"""
        try:
            await add_job(name, schedule, command)
            await ctx.send(embed=info_embed("Cron job added", f"`{name}`\nSchedule: `{schedule}`\nCommand: `{command}`"))
        except Exception as error:
            await ctx.send(embed=info_embed("Cron job not added", str(error)))

    @commands.hybrid_command(name="cron_list")
    async def cron_list(self, ctx: commands.Context):
        jobs = await list_jobs()
        if not jobs:
            await ctx.send(embed=info_embed("Cron jobs", "No monitor-managed cron jobs."))
            return
        lines = [f"`{j.name}` — `{j.schedule}` — {'enabled' if j.enabled else 'disabled'} — "
                 f"last exit: {j.last_exit_code if j.last_exit_code is not None else 'never'}\n"
                 f"next: {j.next_run or 'unknown'}\ncommand: `{j.command}`" for j in jobs]
        await ctx.send(embed=info_embed("Cron jobs", "\n\n".join(lines)))

    @commands.hybrid_command(name="cron_enable")
    async def cron_enable(self, ctx: commands.Context, name: str):
        try:
            await set_enabled(name, True)
            await ctx.send(embed=info_embed("Cron job enabled", f"`{name}` will run on its schedule."))
        except Exception as error:
            await ctx.send(embed=info_embed("Cron job error", str(error)))

    @commands.hybrid_command(name="cron_disable")
    async def cron_disable(self, ctx: commands.Context, name: str):
        try:
            await set_enabled(name, False)
            await ctx.send(embed=info_embed("Cron job disabled", f"`{name}` will no longer run."))
        except Exception as error:
            await ctx.send(embed=info_embed("Cron job error", str(error)))

    @commands.hybrid_command(name="cron_delete")
    async def cron_delete(self, ctx: commands.Context, name: str, confirm: str = ""):
        if confirm.lower() != "confirm":
            await ctx.send(embed=info_embed("Confirmation required", f"Use `/cron_delete {name} confirm` to delete this managed job."))
            return
        try:
            await delete_job(name)
            await ctx.send(embed=info_embed("Cron job deleted", f"Managed job `{name}` was deleted."))
        except Exception as error:
            await ctx.send(embed=info_embed("Cron job error", str(error)))


async def setup(bot: commands.Bot):
    await bot.add_cog(MonitorCommands(bot))
