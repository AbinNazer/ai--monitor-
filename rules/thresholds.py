import config
import re

CPU_PERCENT_THRESHOLD = config.CPU_PERCENT_THRESHOLD
MEM_PERCENT_THRESHOLD = config.MEM_PERCENT_THRESHOLD
DISK_PERCENT_THRESHOLD = config.DISK_PERCENT_THRESHOLD

POD_CRASHLOOP_REASONS = {"CrashLoopBackOff", "Error", "ImagePullBackOff"}
POD_RESTART_THRESHOLD = 5  # restarts before flagging
EPHEMERAL_CONTAINER_PATTERN = re.compile(r"-run-[a-f0-9]{6,}$", re.IGNORECASE)


def is_ephemeral_container(name: str) -> bool:
    return bool(EPHEMERAL_CONTAINER_PATTERN.search(name))
