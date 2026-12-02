"""Local system tools: time, apps, URLs, media keys, system status."""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import time
import webbrowser
from datetime import datetime
from urllib.parse import urlparse

import psutil

from . import ToolRegistry, params
from ..browser import hand_over


def get_time() -> str:
    now = datetime.now().astimezone()
    return now.strftime("%A, %B %d, %Y, %I:%M %p %Z").replace(" 0", " ")


def make_open_app(apps: dict[str, str]):
    def open_app(name: str) -> str:
        key = name.strip().lower()
        target = apps.get(key)
        if target is None:
            # tolerate "google chrome" vs "chrome", "the browser", etc.
            matches = [k for k in apps if k in key or key in k]
            if len(matches) == 1:
                key, target = matches[0], apps[matches[0]]
        if target is None:
            return (
                f"'{name}' is not on the approved app list. Approved apps: "
                + ", ".join(sorted(apps))
                + ". If the user meant a website, call open_url with its address instead (e.g. https://www.youtube.com)."
            )
        os.startfile(target)  # value comes from config, never from the model
        return f"Opened {key}."

    return open_app


def open_url(url: str) -> str:
    url = url.strip()
    if url and "://" not in url and "." in url and " " not in url:
        url = "https://" + url                       # "amazon.com" -> https://amazon.com
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return "Only http and https web addresses can be opened."
    if not hand_over(url):                           # a Remote Jarvis question: it opens where the user is
        webbrowser.open(url)
    return f"Opened {parsed.netloc} in the browser."


# Windows virtual-key codes for media keys
_MEDIA_KEYS = {
    "play_pause": 0xB3,
    "next": 0xB0,
    "previous": 0xB1,
    "stop": 0xB2,
    "volume_up": 0xAF,
    "volume_down": 0xAE,
    "mute": 0xAD,
}


def media_control(action: str, times: int = 1) -> str:
    vk = _MEDIA_KEYS.get(action)
    if vk is None:
        return f"Unknown action. Use one of: {', '.join(_MEDIA_KEYS)}."
    if sys.platform != "win32":
        return "Media keys are only supported on Windows."
    times = max(1, min(int(times), 25))
    user32 = ctypes.windll.user32
    for _ in range(times):
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, 2, 0)  # KEYEVENTF_KEYUP
        time.sleep(0.03)
    return f"Sent {action}" + (f" x{times}." if times > 1 else ".")


def _gpu_status() -> dict | None:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, check=True,
        ).stdout.strip().splitlines()[0]
        name, util, used, total, temp = [s.strip() for s in out.split(",")]
        return {
            "name": name,
            "utilization_percent": int(util),
            "vram_used_mb": int(used),
            "vram_total_mb": int(total),
            "temperature_c": int(temp),
        }
    except Exception:
        return None


def system_status() -> dict:
    vm = psutil.virtual_memory()
    status = {
        "cpu_percent": psutil.cpu_percent(interval=0.5),
        "ram_used_gb": round(vm.used / 2**30, 1),
        "ram_total_gb": round(vm.total / 2**30, 1),
        "ram_percent": vm.percent,
        "uptime_hours": round((time.time() - psutil.boot_time()) / 3600, 1),
        "disks": {},
    }
    for part in psutil.disk_partitions(all=False):
        if "cdrom" in part.opts or not part.fstype:
            continue
        try:
            u = psutil.disk_usage(part.mountpoint)
        except OSError:
            continue
        status["disks"][part.device] = {"free_gb": round(u.free / 2**30), "percent_used": u.percent}
    gpu = _gpu_status()
    if gpu:
        status["gpu"] = gpu
    return status


def top_processes(sort_by: str = "memory", limit: int = 5) -> list[dict]:
    limit = max(1, min(int(limit), 15))
    procs = []
    for p in psutil.process_iter(["name", "memory_info", "cpu_percent"]):
        try:
            procs.append({
                "name": p.info["name"],
                "memory_mb": round(p.info["memory_info"].rss / 2**20),
                "cpu_percent": p.info["cpu_percent"] or 0.0,
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied, TypeError):
            continue
    key = "cpu_percent" if sort_by == "cpu" else "memory_mb"
    return sorted(procs, key=lambda d: d[key], reverse=True)[:limit]


def register(reg: ToolRegistry, cfg) -> None:
    reg.add(
        "open_app",
        "Open an app. Allowed: " + ", ".join(sorted(cfg.apps)) + ". Not for drives or folders ('open drive D', "
        "'open my downloads'): those open on the HUD with show_file_map. Use 'file explorer' only when the user "
        "explicitly asks for File Explorer.",
        params({"name": {"type": "string"}}, ["name"]),
        make_open_app(cfg.apps),
    )

    reg.add(
        "open_url",
        "Open any website or web page in the user's browser on the PC: 'open YouTube', 'go to amazon.com', "
        "'pull up the NWS radar'. For a site's name, use its usual address (https://www.youtube.com).",
        params({"url": {"type": "string", "description": "Full http(s) URL"}}, ["url"]),
        open_url,
    )

    reg.add(
        "media_control",
        "Media playback and volume keys. Each volume step is about 2%.",
        params({
            "action": {"type": "string", "enum": list(_MEDIA_KEYS)},
            "times": {"type": "integer"},
        }, ["action"]),
        media_control,
    )

    def status(include_processes: bool = False) -> dict:
        s = system_status()
        if include_processes:
            s["top_processes_by_memory"] = top_processes("memory", 5)
        return s

    reg.add(
        "system_status",
        "This PC's CPU, RAM, disk, GPU and uptime; optionally the top processes.",
        params({"include_processes": {"type": "boolean"}}),
        status,
    )
