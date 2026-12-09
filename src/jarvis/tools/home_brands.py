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
import json
import logging
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

from ..config import PROJECT_ROOT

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
    reauth: str = ""                           # where the HUD can sign it in again ("SETTINGS > home > nest")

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


# ---------------------------------------------------------------- can each brand be reached
# A brand that worked before and now can't be reached (sign-in expired, the service refusing the connection,
# no answer) is said once ("The Google Nest thermostat sign-in has expired..."), shown on the HOME screen as
# a NO ACCESS tile for each of its devices, and told to the model; then once more when it's back.
HEALTH_FILE = PROJECT_ROOT / "data" / "home" / "brand_health.json"
RETRY_SECONDS = 600

_SIGNIN_RX = re.compile(r"invalid_grant|expired|revoked|unauthori[sz]ed|\b401\b|not signed in|needs ?sign ?in|"
                        r"sign-?in (?:failed|required)|log ?in (?:failed|required)|bad credentials", re.I)
_REFUSED_RX = re.compile(r"forbidden|\b403\b|access denied|blocked", re.I)
_NO_ANSWER_RX = re.compile(r"timed? ?out|timeout|unreachable|connection (?:refused|reset|error|aborted)|"
                           r"name resolution|getaddrinfo|cannot connect|\b50[234]\b|temporarily unavailable", re.I)


def classify(err: BaseException) -> str:
    """Why a brand can't be reached: signin | refused | no_answer | error."""
    text = f"{type(err).__name__}: {err}"
    if _SIGNIN_RX.search(text) or type(err).__name__ in ("NeedsSignIn", "NeedsPairing"):
        return "signin"
    if _REFUSED_RX.search(text):
        return "refused"
    if isinstance(err, (TimeoutError, ConnectionError)) or _NO_ANSWER_RX.search(text):
        return "no_answer"
    return "error"


def signin_command(b: HomeBrand) -> str:
    m = re.search(r"python -m jarvis\.tools\.\w+(?: auth)?", b.setup)
    return m.group(0) if m else b.setup


def signin_how(b: HomeBrand) -> str:
    """How to sign a brand in again: its HUD button when it has one, else the command."""
    return f"RE-AUTHORIZE in {b.reauth}" if b.reauth else signin_command(b)


def problem_text(b: HomeBrand, down: dict) -> str:
    """A few words for the HOME tile and the model: what's wrong, since when, and the fix."""
    since = time.strftime("%b %d %H:%M", time.localtime(down.get("since") or time.time()))
    why = {"signin": f"the sign-in has expired; sign in again: {signin_how(b)}",
           "signedout": f"signed out; sign in again: {signin_how(b)}",
           "refused": "the service answered but refused the connection (blocked on its side)",
           "no_answer": "the service isn't answering",
           }.get(down.get("why"), f"isn't working ({down.get('detail') or 'unknown error'})")
    return f"{why} (since {since})"


def spoken(b: HomeBrand, down: dict | None) -> str:
    t = b.title
    if down is None:
        return f"The {t} is reachable again."
    again = ("Use re-authorize in Settings, under " + b.reauth.split(">", 1)[-1].strip().replace(" > ", ", ")
             + ", to reconnect it." if b.reauth else "Sign in again to reconnect it.")
    return {"signin": f"The {t} sign-in has expired, so I can't reach it. {again}",
            "signedout": f"The {t} is signed out, so I can't reach it. {again}",
            "refused": f"The {t} service is refusing my connection, so I can't reach it right now.",
            "no_answer": f"The {t} service isn't answering, so I can't reach it right now.",
            }.get(down.get("why"), f"The {t} isn't working right now, so I can't reach it.")


class BrandHealth:
    """Whether each configured brand can be reached, kept across restarts (data/home/brand_health.json): the
    devices it had when it last worked (shown as NO ACCESS tiles while it's down) and the current outage,
    announced once. on_change(brand, down | None) is called to announce an outage (None = it's back)."""

    def __init__(self, path: Path | None = None):
        self.path = path or HEALTH_FILE
        self._lock = threading.Lock()
        self.on_change = None
        try:
            self.state: dict = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.state = {}

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.state, indent=1), encoding="utf-8")
        except OSError as e:
            log.debug("brand health not saved: %s", e)

    def ok(self, b: HomeBrand, devices) -> None:
        with self._lock:
            s = self.state.setdefault(b.key, {})
            down = s.pop("down", None)
            s["ok_at"] = time.time()
            s["devices"] = [[d.name, d.kind] for d in list(devices or [])[:50]]
            self._save()
        if down and down.get("announced") and self.on_change:
            self.on_change(b, None)

    def fail(self, b: HomeBrand, why: str, detail: str = "", quiet: bool = False) -> None:
        """Record a failed attempt. It's announced once per outage, for a brand that has worked before: at
        once when the cause is certain (sign-in, refused), after a second failure when it may be a blip."""
        with self._lock:
            s = self.state.setdefault(b.key, {})
            down = s.get("down") or {"since": time.time(), "tries": 0}
            down.update(why=why, detail=str(detail)[:160])
            down["tries"] += 1
            say = (not quiet and self.on_change is not None and bool(s.get("ok_at")) and not down.get("announced")
                   and (why in ("signin", "signedout", "refused") or down["tries"] >= 2))
            if say:
                down["announced"] = True
            s["down"] = down
            self._save()
        if say:
            self.on_change(b, dict(down))

    def down(self, key: str) -> dict | None:
        return (self.state.get(key) or {}).get("down")

    def remembered(self, key: str) -> list[tuple[str, str]]:
        return [(n, k) for n, k in (self.state.get(key) or {}).get("devices") or []]


def account_state(key: str, home_cfg: dict) -> tuple[str, str]:
    """(state, problem) of one brand for + ADD DEVICES, without going online: missing (not set up), signin
    (set up but not signed in yet), noaccess (it stopped working: the outage recorded in brand_health.json),
    or ok."""
    b = get(key)
    if b is None or not b.enabled(home_cfg or {}):
        return "missing", ""
    try:
        if not signed_in(make_driver(b, home_cfg, None)):     # constructors only read settings and files
            return "signin", ""
    except Exception as e:
        return "noaccess", f"its settings don't work ({type(e).__name__}: {e})"[:200]
    down = BrandHealth().down(key)
    if down:
        return "noaccess", problem_text(b, down)
    return "ok", ""


# ---------------------------------------------------------------- CHECK: does a brand work with the saved settings
_check_loop = None


def check(key: str, home_cfg: dict) -> dict:
    """Try one brand with the settings as saved: settings filled in, signed in, the device list. Reads only;
    nothing is switched. {"ok": bool, "step": settings|signin|connect|done, "message", "devices"?, "command"?}"""
    global _check_loop
    b = get(key)
    if b is None:
        return {"ok": False, "step": "settings", "message": f"{key} isn't a home brand."}
    if not b.enabled(home_cfg):
        if b.key not in (home_cfg or {}):
            msg = f"[home.{b.key}] isn't in config.toml yet: add the section and SAVE."
        elif (home_cfg.get(b.key) or {}).get("enabled", True) is False:
            msg = f"[home.{b.key}] is turned off (enabled = false)."
        else:
            msg = f"Fill in {b.needs} in [home.{b.key}] and SAVE."
        return {"ok": False, "step": "settings", "message": msg}
    cmd = signin_command(b) if "python -m" in b.setup else ""
    if _check_loop is None:
        from .home import Loop

        _check_loop = Loop()
    try:
        driver = make_driver(b, home_cfg, _check_loop)
    except Exception as e:
        return {"ok": False, "step": "settings", "message": f"The settings didn't work: {type(e).__name__}: {e}"[:300]}
    if not signed_in(driver):
        return {"ok": False, "step": "signin", "command": cmd,
                "message": (f"Settings saved. Now sign in: RE-AUTHORIZE in {b.reauth}, then CHECK again." if b.reauth
                            else f"Settings saved. Now sign in: run {cmd} in a terminal in the Jarvis folder, then "
                            "CHECK again." if cmd else f"Not signed in yet: {b.setup}.")}
    try:
        if callable(getattr(driver, "load", None)):
            driver.load()
        names = [d.name for d in list(getattr(driver, "devices", None) or [])]
    except Exception as e:
        why = classify(e)
        msg = {"signin": "The sign-in was refused or has expired" + (
                   f": RE-AUTHORIZE in {b.reauth}." if b.reauth else f": run {cmd} again." if cmd else
                   ": check the key or token you entered."),
               "refused": "The service answered but refused the connection (blocked on its side).",
               "no_answer": "The service didn't answer: check the address and that this PC can reach it.",
               }.get(why, f"It didn't work: {type(e).__name__}: {e}")
        return {"ok": False, "step": "signin" if why == "signin" else "connect", "command": cmd,
                "message": msg[:300]}
    if not names:
        return {"ok": True, "step": "done", "devices": [],
                "message": f"Connected to {b.title}, but no devices were found on this account."}
    shown = ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")
    return {"ok": True, "step": "done", "devices": names,
            "message": f"Connected: {len(names)} device{'s' if len(names) != 1 else ''} ({shown})."}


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
