"""Home-automation brands: one module per manufacturer, each ending in a `BRAND = HomeBrand(...)` that says
everything Jarvis needs: how to connect, the words people use for its devices, the HOME screen group, the
model's instructions, the example phrases on the HUD's commands list, the alerts it raises, and what to read
before answering a status question.

Adding a manufacturer: write tools/<brand>.py (docs/adding-a-home-brand.md walks through it, starting from
docs/home-brand-template.py), add its module name to MODULES below, and add a commented-out
[home.<brand>] section to config.example.toml.

Try a brand on its own, without starting Jarvis (reads only; nothing is switched):
    .venv\\Scripts\\python -m jarvis.tools.home_brands             # every brand, and whether it's set up
    .venv\\Scripts\\python -m jarvis.tools.home_brands check govee # sign-in, device list, each device's status

A brand's driver (the object `connect` returns):
    devices: list[home.Device]        required; filled by load() (or in the constructor when it's fixed)
    act(dev, action, value) -> str    required; action "status" must only read, never change anything
    load()                            optional; reads the device list (again every `reload_every` seconds)
    signed_in() -> bool               optional; False skips load() and alerts until the user signs in
    watch(say)                        optional; with `alert` set: call say("The dryer has finished") on events
    start()                           optional; called once at startup, after watch()
    card(dev) -> dict                 optional; extra fields for the device's HOME card
"""

from __future__ import annotations

import importlib
import logging
import re
import sys
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Callable

log = logging.getLogger(__name__)

# The brands, in the order the model's instructions and status questions use. One line per brand.
MODULES = ["lg", "nest", "ring", "meross", "chargepoint", "ge", "mocreo", "govee", "blueair", "dogwatch", "bhyve"]

# HOME screen groups a brand's kinds may go in (tools/home_view.py GROUPS)
GROUP_IDS = ("lights", "climate", "tv", "audio", "appliances", "car", "yard", "security", "plugs", "office")


@dataclass
class HomeBrand:
    key: str                                   # [home.<key>] in config.toml, and home.<key> in code
    title: str                                 # "Meross smart plugs" (HOME > + ADD DEVICES)
    summary: str                               # what it can do, a few words (+ ADD DEVICES)
    setup: str                                 # how to connect it (+ ADD DEVICES)
    connect: Callable                          # (settings: dict, ctx) -> driver; ctx.loop runs async code
    needs: str = ""                            # a setting that must be filled before the brand turns on
    kinds: dict = field(default_factory=dict)  # device kind -> words people use for it ({"plug": {"plug", ...}})
    groups: dict = field(default_factory=dict)  # device kind -> HOME screen group (GROUP_IDS)
    prompt: Callable | str = ""                # the model's instructions; a str may use {names} and {devices}
    commands: list = field(default_factory=list)  # [(what you say, what it does)] for the HUD's commands list
    read_first: Callable | None = None         # (question) -> device to read before the model answers, or None
    alert: str = ""                            # alert category; the driver's watch(say) is started with it
    start: Callable | None = None              # (driver, ctx) -> None: custom startup instead of watch/start
    scenes: bool = False                       # "scene" on its devices goes to the driver (not Lutron scenes)
    reload_every: int = 3600                   # seconds between device-list reads (0 = never again)

    def enabled(self, home_cfg: dict) -> bool:
        conf = home_cfg.get(self.key)
        return (isinstance(conf, dict) and conf.get("enabled", True) is not False
                and (not self.needs or bool(conf.get(self.needs))))

    def describe(self, driver) -> str:
        """The model's instructions for this brand, or "" while it has no devices."""
        devs = list(getattr(driver, "devices", None) or [])
        if not devs or not self.prompt:
            return ""
        if callable(self.prompt):
            return self.prompt(driver) or ""
        return self.prompt.format(names=", ".join(d.name for d in devs),
                                  devices=", ".join(f"{d.name} ({d.kind})" for d in devs))


_brands: list[HomeBrand] | None = None


def brands() -> list[HomeBrand]:
    """Every registered brand (MODULES), loaded once. A module that fails to load is logged and skipped,
    so one broken brand never stops the rest."""
    global _brands
    if _brands is None:
        out = []
        for name in MODULES:
            try:
                mod = importlib.import_module(f"{__package__}.{name}")
                out.append(mod.BRAND)
            except Exception:
                log.exception("home brand %s didn't load", name)
        _brands = out
    return _brands


def get(key: str) -> HomeBrand | None:
    return next((b for b in brands() if b.key == key), None)


def keys() -> set[str]:
    return {b.key for b in brands()}


def kind_words() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for b in brands():
        for kind, words in b.kinds.items():
            out.setdefault(kind, set()).update(words)
    return out


def kind_groups() -> dict[str, str]:
    return {kind: gid for b in brands() for kind, gid in b.groups.items()}


def commands(home_cfg: dict, assistant: str = "Jarvis") -> list[list[str]]:
    """The HUD's example phrases for the brands that are set up."""
    return [[say, what.replace("{name}", assistant)] for b in brands() if b.enabled(home_cfg or {})
            for say, what in b.commands]


def validate(b: HomeBrand) -> list[str]:
    """What's wrong with a brand's declaration (empty = fine)."""
    bad = []
    if not re.fullmatch(r"[a-z][a-z0-9_]*", b.key or ""):
        bad.append("key must be lowercase letters, digits or _ (it's the [home.<key>] section)")
    for name in ("title", "summary", "setup"):
        if not str(getattr(b, name) or "").strip():
            bad.append(f"{name} is empty")
    if not callable(b.connect):
        bad.append("connect must be a function (settings, ctx) -> driver")
    if not b.prompt:
        bad.append("prompt is empty: the model won't know what the devices can do")
    if not b.commands:
        bad.append("commands is empty: add at least one example phrase for the HUD")
    for row in b.commands:
        if not (isinstance(row, (tuple, list)) and len(row) == 2 and all(isinstance(s, str) and s for s in row)):
            bad.append(f"commands entry {row!r} should be (what you say, what it does)")
    for kind, words in b.kinds.items():
        if not words or not all(isinstance(w, str) and re.fullmatch(r"[a-z0-9]+", w) for w in words):
            bad.append(f"kinds[{kind!r}] should be a set of lowercase single words")
    for kind, gid in b.groups.items():
        if gid not in GROUP_IDS:
            bad.append(f"groups[{kind!r}] = {gid!r} isn't a HOME group ({', '.join(GROUP_IDS)})")
    if b.alert and not re.fullmatch(r"[a-z]+", b.alert):
        bad.append("alert should be one lowercase word (e.g. 'laundry')")
    return bad


def make_driver(b: HomeBrand, home_cfg: dict, loop, announce=None):
    return b.connect(home_cfg.get(b.key) or {}, SimpleNamespace(loop=loop, announce=announce))


def signed_in(driver) -> bool:
    fn = getattr(driver, "signed_in", None)
    return bool(fn()) if callable(fn) else True


def start(b: HomeBrand, driver, reg, notify) -> None:
    """Startup for one brand: its own start(), or else watch(say) for its alerts, then start()."""
    ctx = SimpleNamespace(reg=reg, notify=notify, say=notify(b.alert or b.key))
    if b.start:
        b.start(driver, ctx)
        return
    if not signed_in(driver):
        return
    if b.alert and callable(getattr(driver, "watch", None)):
        driver.watch(ctx.say)
    if callable(getattr(driver, "start", None)):
        driver.start()


# ---------------------------------------------------------------- python -m jarvis.tools.home_brands
def _main(argv: list[str]) -> int:
    from ..config import load_config

    sys.stdout.reconfigure(encoding="utf-8")
    try:
        home_cfg = (load_config().raw or {}).get("home") or {}
    except Exception as e:
        print(f"config.toml didn't load ({e}); showing the brands only.")
        home_cfg = {}
    if len(argv) < 2 or argv[0] != "check":
        for b in brands():
            state = "set up" if b.enabled(home_cfg) else ("off" if b.key in home_cfg else "not set up")
            print(f"{b.key:12} {b.title} - {state}")
            for problem in validate(b):
                print(f"{'':12}   ! {problem}")
        print("\nTry one: python -m jarvis.tools.home_brands check <brand>")
        return 0
    b = get(argv[1])
    if b is None:
        print(f"No brand {argv[1]!r}. Known: {', '.join(sorted(keys()))}. New ones go in MODULES in home_brands.py.")
        return 1
    problems = validate(b)
    for p in problems:
        print(f"! {p}")
    if not b.enabled(home_cfg):
        need = f" with {b.needs} filled in" if b.needs else ""
        print(f"[home.{b.key}] isn't set up in config.toml{need}. Setup: {b.setup}")
        return 1
    from .home import Loop

    print(f"{b.title}: connecting...")
    driver = make_driver(b, home_cfg, Loop())
    if not signed_in(driver):
        print(f"Not signed in. Setup: {b.setup}")
        return 1
    if callable(getattr(driver, "load", None)):
        driver.load()
    devs = list(driver.devices)
    print(f"{len(devs)} device(s).")
    for d in devs:
        try:
            text = driver.act(d, "status", "")
        except Exception as e:
            text = f"error: {type(e).__name__}: {e}"
        print(f"- {d.name} ({d.kind}): {text}")
    print("\nThe model is told:\n  " + (b.describe(driver) or "(nothing: no devices)"))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
