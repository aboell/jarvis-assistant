"""Meetings: a briefing before each one, and notes taken during one.

Prep: a few minutes before a meeting with other people in it (Microsoft 365 calendars, which list
attendees), Jarvis says who's in it, their latest email, what was agreed last time (from earlier
meeting notes) and anything open with them. meeting_prep gives the same on request.

Notes ("Jarvis, take notes"): records the microphone (the user) and what the PC plays (the other
people on a call) separately, transcribes both on this PC as it goes (Whisper), and at the end has
the AI server write a summary, decisions and action items. Everything stays on the user's own
machines. Files: data/meeting_notes/<date time title>.md, plus index.json for "last time" look-ups.
Action items become reminders only after a yes for each one.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta

import numpy as np

from ..config import PROJECT_ROOT
from . import ToolRegistry, params

log = logging.getLogger(__name__)
NOTES_DIR = PROJECT_ROOT / "data" / "meeting_notes"
SR = 16000
CHUNK_SECONDS = 30


def _plain(s: str) -> str:
    return " ".join(re.sub(r"[^\w\s@.]", " ", str(s or "").lower()).split())


def _clock(t: datetime) -> str:
    return t.strftime("%I:%M %p").lstrip("0")


# ---------------------------------------------------------------- calendar look-ups
def events_between(sources, start: datetime, end: datetime) -> list[dict]:
    """The user's events from every calendar source in a window, duplicates (same title and start)
    merged. Events only on someone else's shared calendar are left out: not the user's meetings."""
    from .calendar import merge_events

    evs: list[dict] = []
    for s in sources or []:
        try:
            evs += s.events(start, end)
        except Exception as e:
            log.warning("calendar %s unreadable: %s", getattr(s, "label", "?"), e)
    return sorted((e for e in merge_events(evs) if not e.get("only")), key=lambda e: e["start"])


ONLINE_RX = re.compile(r"teams|zoom|webex|meet\.google|http|online|call|phone|virtual", re.I)


def in_person(e: dict) -> bool:
    loc = (e.get("location") or "").strip()
    return bool(loc) and not e.get("online") and not ONLINE_RX.search(loc)


# ---------------------------------------------------------------- the notes archive
class NotesIndex:
    PATH = NOTES_DIR / "index.json"

    def __init__(self, path=None):
        self.path = path or self.PATH
        try:
            self.items: list[dict] = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.items = []

    def add(self, item: dict) -> None:
        self.items.append(item)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.items, indent=1, default=str), encoding="utf-8")

    def last_with(self, title: str = "", addresses: list[str] | None = None) -> dict | None:
        """The latest notes from a meeting with the same title, or with any of these people."""
        t, addrs = _plain(title), {a.lower() for a in (addresses or []) if a}
        for it in reversed(self.items):
            if (t and _plain(it.get("title", "")) == t) or (addrs & {a.lower() for a in it.get("attendees", [])}):
                return it
        return None

    def latest(self) -> dict | None:
        return self.items[-1] if self.items else None


# ---------------------------------------------------------------- recording
class Recorder:
    """The user's microphone (Jarvis's own mic stream, tapped) and the PC's sound output (loopback),
    each transcribed in 30-second pieces while the meeting goes on."""

    def __init__(self, stt, mic):
        self.stt, self.mic = stt, mic
        self.parts = {"You": [], "Others": []}       # pending int16 frames per speaker
        self.segments: list[tuple[float, str, str]] = []   # (seconds from start, who, text)
        self.done_at = {"You": 0.0, "Others": 0.0}  # seconds already transcribed per speaker
        self.started = 0.0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.loopback_ok = False

    def _tap(self, frame: np.ndarray) -> None:
        with self._lock:
            self.parts["You"].append(frame.copy())

    def _loopback(self) -> None:
        try:
            import soundcard as sc

            spk = sc.default_speaker()
            dev = sc.get_microphone(id=str(spk.name), include_loopback=True)
            with dev.recorder(samplerate=SR, channels=1, blocksize=SR // 10) as r:
                self.loopback_ok = True
                while not self._stop.is_set():
                    d = r.record(numframes=SR // 2)
                    x = (np.clip(d[:, 0], -1, 1) * 32767).astype(np.int16)
                    with self._lock:
                        self.parts["Others"].append(x)
        except Exception as e:
            log.warning("meeting notes: can't record the PC's sound (only the microphone): %s", e)

    def _transcribe(self, who: str, audio: np.ndarray, offset: float) -> None:
        if len(audio) < SR or float(np.abs(audio).max()) < 200:      # under a second, or silence
            return
        x = audio.astype(np.float32) / 32768.0
        lock = getattr(self.stt, "_lock", threading.Lock())
        with lock:
            segs, _ = self.stt.model.transcribe(x, language="en", beam_size=1, vad_filter=True,
                                                condition_on_previous_text=False,
                                                hotwords=getattr(self.stt, "hotwords", None))
            got = [(offset + s.start, who, s.text.strip()) for s in segs if s.text.strip()]
        fix = getattr(self.stt, "correct", lambda t: t)
        with self._lock:
            self.segments += [(t, w, fix(txt)) for t, w, txt in got]

    def _flush(self, final: bool = False) -> None:
        for who in ("You", "Others"):
            with self._lock:
                frames, self.parts[who] = self.parts[who], []
            if not frames:
                continue
            audio = np.concatenate(frames)
            offset = self.done_at[who]
            self.done_at[who] += len(audio) / SR
            try:
                self._transcribe(who, audio, offset)
            except Exception:
                log.exception("meeting notes: transcription failed")

    def _worker(self) -> None:
        while not self._stop.wait(CHUNK_SECONDS):
            self._flush()

    def start(self) -> None:
        self.started = time.time()
        taps = getattr(self.mic, "taps", None)
        if taps is not None:
            taps.append(self._tap)
        for fn in (self._loopback, self._worker):
            t = threading.Thread(target=fn, daemon=True, name=f"notes-{fn.__name__.strip('_')}")
            t.start()
            self._threads.append(t)

    def stop(self) -> str:
        self._stop.set()
        taps = getattr(self.mic, "taps", None)
        if taps is not None and self._tap in taps:
            taps.remove(self._tap)
        for t in self._threads:
            t.join(timeout=5)
        self._flush(final=True)
        return self.transcript()

    def transcript(self) -> str:
        with self._lock:
            segs = sorted(self.segments)
        lines, last = [], None
        for t, who, text in segs:
            stamp = f"[{int(t // 60):02d}:{int(t % 60):02d}]"
            if who == last and lines:
                lines[-1] += " " + text
            else:
                lines.append(f"{stamp} {who}: {text}")
            last = who
        return "\n".join(lines)

    @property
    def minutes(self) -> int:
        return max(1, round((time.time() - self.started) / 60)) if self.started else 0


SUMMARY_SYSTEM = """You write up meeting notes from a transcript. "You" is the person who recorded it (the \
user); "Others" is everyone else on the call. Reply with JSON only, no other text:
{"summary": "3 to 5 plain sentences", "decisions": ["..."], \
"action_items": [{"task": "what to do, as a short imperative", "owner": "you" or a name, \
"due": "YYYY-MM-DD" or ""}]}
Only include decisions and action items that were actually said. Dates: today is {today}."""


def parse_summary(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    m = re.search(r"\{.*\}", text, re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    items = []
    for it in data.get("action_items") or []:
        if isinstance(it, dict) and str(it.get("task", "")).strip():
            items.append({"task": str(it["task"]).strip(), "owner": str(it.get("owner") or "you").strip(),
                          "due": str(it.get("due") or "").strip()})
        elif isinstance(it, str) and it.strip():
            items.append({"task": it.strip(), "owner": "you", "due": ""})
    return {"summary": str(data.get("summary") or text[:800]).strip(),
            "decisions": [str(d).strip() for d in data.get("decisions") or [] if str(d).strip()],
            "action_items": items}


# ---------------------------------------------------------------- the tools
class Meetings:
    def __init__(self, reg: ToolRegistry, cfg):
        self.reg, self.cfg = reg, cfg
        p = cfg.raw.get("productivity", {})
        self.prep_minutes = int(p.get("meeting_prep_minutes", 10))
        self.notes = NotesIndex()
        self.rec: Recorder | None = None
        self.rec_title, self.rec_attendees = "", []
        self.writing = False
        self._announced: set[str] = set()
        self._stop = threading.Event()

    # ---- who the user is
    def _mine(self) -> set[str]:
        m = getattr(self.reg, "mailer", None)
        return {a.address.lower() for a in (m.accounts if m else []) if a.address}

    def _others(self, e: dict) -> list[tuple[str, str]]:
        mine = self._mine()
        return [(n, a) for n, a in (e.get("attendees") or []) if a and a.lower() not in mine]

    # ---- prep
    def prep_facts(self, e: dict) -> dict:
        others = self._others(e)
        mailer = getattr(self.reg, "mailer", None)
        mail = []
        if mailer is not None:
            readers, _ = mailer._readers("")
            since = datetime.now().astimezone() - timedelta(days=30)
            for name, addr in others[:4]:
                best = None
                for a in readers:
                    try:
                        hits = [m for m in a.messages(unread_only=False, sender=addr, limit=3, folder=None)
                                if m["received"] >= since]
                    except Exception:
                        continue
                    if hits and (best is None or hits[0]["received"] > best["received"]):
                        best = hits[0]
                if best:
                    mail.append({"who": name or addr, "subject": best["subject"], "when": best["received"],
                                 "preview": best["preview"][:160]})
        last = self.notes.last_with(e["subject"], [a for _, a in others])
        open_items = []
        ib = getattr(self.reg, "inbox", None)
        names = {w for n, a in others for w in _plain(n).split() if len(w) > 2}
        if ib is not None:
            open_items += [f"waiting for a reply from {x['who']}" + (f" about {x['about']}" if x["about"] else "")
                           for x in ib.follow.open() if names & set(_plain(x["who"]).split())]
        todo = getattr(self.reg, "todo", None)
        if todo is not None:
            open_items += [f"to-do: {t['text']}" for t in todo.open() if names & set(_plain(t["text"]).split())]
        return {"event": e, "others": others, "mail": mail, "last": last, "open": open_items}

    def spoken_prep(self, f: dict, minutes: int | None = None) -> str:
        from .inbox import _day

        e = f["event"]
        who = [n.split()[0] if n else a for n, a in f["others"]]
        lead = (f"In {minutes} minutes: {e['subject']}" if minutes is not None else
                f"{e['subject']} at {_clock(e['start'])}")
        if who:
            lead += " with " + (", ".join(who[:3]) + (f" and {len(who) - 3} others" if len(who) > 3 else ""))
        parts = [lead + "."]
        for m in f["mail"][:2]:
            parts.append(f"{m['who'].split()[0]} last emailed {_day(m['when'])}: {m['subject']}.")
        if f["last"]:
            items = [a["task"] for a in f["last"].get("action_items", [])][:2]
            dec = (f["last"].get("decisions") or [])[:1]
            if dec or items:
                parts.append("Last time: " + "; ".join(dec + items) + ".")
        for o in f["open"][:2]:
            parts.append(o[0].upper() + o[1:] + ".")
        return " ".join(parts)

    def meeting_prep(self, which: str = "next", **_) -> str:
        sources = getattr(self.reg, "calendar_sources", None)
        if not sources:
            return "No calendars are set up."
        now = datetime.now().astimezone()
        evs = [e for e in events_between(sources, now - timedelta(minutes=15), now + timedelta(days=1))
               if not e["all_day"] and e["end"] > now]
        if which and which.lower() not in ("next", ""):
            w = set(_plain(which).split())
            evs = [e for e in evs if w & set(_plain(e["subject"]).split())] or evs
        if not evs:
            return "No more meetings in the next 24 hours."
        f = self.prep_facts(evs[0])
        e = f["event"]
        lines = [f"Meeting: {e['subject']}, {_clock(e['start'])} to {_clock(e['end'])}"
                 + (f" at {e['location']}" if e.get("location") else "") + (" (online)" if e.get("online") else ""),
                 "Others in it: " + (", ".join(f"{n} <{a}>" for n, a in f["others"]) or "nobody listed")]
        for m in f["mail"]:
            lines.append(f"Latest email from {m['who']}: '{m['subject']}' - {m['preview']}")
        if f["last"]:
            L = f["last"]
            lines.append(f"Last meeting notes ({L.get('title')}, {str(L.get('start', ''))[:10]}): {L.get('summary', '')}")
            lines += [f"  decided: {d}" for d in L.get("decisions", [])[:4]]
            lines += [f"  action item: {a['task']} ({a.get('owner', '')})" for a in L.get("action_items", [])[:5]]
        lines += [f"Open: {o}" for o in f["open"]]
        return "\n".join(lines) + "\n\nBrief the user in a few spoken sentences: who, the latest from them, what was agreed."

    def watch(self, announce) -> None:
        """Background: announce prep `prep_minutes` before each meeting with other people in it."""
        from .mail import in_quiet_hours

        quiet = str(self.cfg.raw.get("email", {}).get("quiet_hours", "22:00-07:00"))
        while not self._stop.wait(60):
            try:
                sources = [s for s in (getattr(self.reg, "calendar_sources", None) or []) if hasattr(s, "app")]
                if not sources or in_quiet_hours(quiet):
                    continue
                now = datetime.now().astimezone()
                for e in events_between(sources, now, now + timedelta(minutes=self.prep_minutes + 1)):
                    key = f"{e.get('id') or e['subject']}|{e['start']:%Y%m%d%H%M}"
                    if e["all_day"] or key in self._announced or e["start"] < now + timedelta(minutes=2):
                        continue
                    self._announced.add(key)
                    f = self.prep_facts(e)
                    if not f["others"]:
                        continue
                    mins = max(1, round((e["start"] - now).total_seconds() / 60))
                    announce(self.spoken_prep(f, mins))
            except Exception:
                log.exception("meeting prep check failed")

    # ---- notes
    def _current_meeting(self) -> dict | None:
        sources = getattr(self.reg, "calendar_sources", None)
        if not sources:
            return None
        now = datetime.now().astimezone()
        evs = [e for e in events_between(sources, now - timedelta(hours=3), now + timedelta(minutes=15))
               if not e["all_day"] and e["start"] - timedelta(minutes=15) <= now < e["end"]]
        return evs[0] if evs else None

    def meeting_notes(self, action: str = "start", title: str = "", **_) -> str:
        a = (action or "start").lower()
        if a in ("start", "begin", "take"):
            if self.rec is not None:
                return f"Already taking notes ({self.rec.minutes} min so far)."
            stt, mic = getattr(self.reg, "stt", None), getattr(self.reg, "mic", None)
            if stt is None or mic is None:
                return "Meeting notes need the voice mode running (the microphone and speech recognition)."
            ev = self._current_meeting()
            self.rec_title = title.strip() or (ev["subject"] if ev else "Meeting")
            self.rec_attendees = [ad for _, ad in self._others(ev)] if ev else []
            self.rec = Recorder(stt, mic)
            self.rec.start()
            focus = getattr(self.reg, "focus", None)
            if focus is not None:
                focus.start(12 * 60, reason="meeting notes")
            return (f"Taking notes for '{self.rec_title}': I'm recording your microphone and the call's sound "
                    "on this PC only. Email announcements are held (VIPs still come through). Say 'stop taking "
                    "notes' when it's over.")
        if a in ("stop", "end", "finish"):
            if self.rec is None:
                return "I wasn't taking notes."
            rec, self.rec = self.rec, None
            mins = rec.minutes
            focus = getattr(self.reg, "focus", None)
            held = focus.stop() if focus is not None and focus.reason == "meeting notes" else ""
            threading.Thread(target=self._write_up, args=(rec, self.rec_title, self.rec_attendees, held),
                             daemon=True, name="notes-writeup").start()
            return (f"Stopped after {mins} minute{'s' if mins != 1 else ''}. I'm writing up the notes now and will "
                    "tell you when they're ready (usually within a minute or two).")
        if a == "status":
            if self.rec is not None:
                return f"Taking notes for '{self.rec_title}', {self.rec.minutes} min so far."
            return "Writing up the last meeting's notes now." if self.writing else "Not taking notes."
        if a in ("action_items", "reminders", "make_reminders"):
            return self.action_items()
        last = self.notes.latest()
        if not last:
            return "There are no meeting notes yet."
        return (f"Notes from '{last['title']}' ({str(last['start'])[:16].replace('T', ' ')}): {last['summary']}\n"
                + "".join(f"Decided: {d}\n" for d in last.get("decisions", []))
                + "".join(f"Action item {i}: {x['task']} ({x['owner']}{', due ' + x['due'] if x['due'] else ''})\n"
                          for i, x in enumerate(last.get("action_items", []), 1))
                + f"File: {last.get('file', '')}")

    def _write_up(self, rec: Recorder, title: str, attendees: list[str], held: str) -> None:
        self.writing = True
        try:
            transcript = rec.stop()
            start = datetime.fromtimestamp(rec.started).astimezone()
            if not transcript.strip():
                result = {"summary": "Nothing was said that could be transcribed.", "decisions": [], "action_items": []}
            else:
                complete = getattr(self.reg, "complete", None)
                try:
                    raw = complete(SUMMARY_SYSTEM.replace("{today}", f"{start:%A, %Y-%m-%d}"),
                                   f"Meeting: {title}\nTranscript:\n{transcript[:120000]}", 1500) if complete else ""
                except Exception as e:
                    log.warning("meeting summary failed: %s", e)
                    raw = ""
                result = parse_summary(raw) if raw else {"summary": "(No summary: the AI server couldn't be "
                                                         "reached. The transcript is saved.)",
                                                         "decisions": [], "action_items": []}
            NOTES_DIR.mkdir(parents=True, exist_ok=True)
            safe = re.sub(r"[^\w\- ]+", "", title)[:60].strip() or "Meeting"
            path = NOTES_DIR / f"{start:%Y-%m-%d %H%M} {safe}.md"
            md = [f"# {title}", f"{start:%A, %B %d, %Y, %I:%M %p} · {rec.minutes} min", "", "## Summary",
                  result["summary"], ""]
            if result["decisions"]:
                md += ["## Decisions", *[f"- {d}" for d in result["decisions"]], ""]
            if result["action_items"]:
                md += ["## Action items", *[f"- [ ] {a['task']} ({a['owner']}{', due ' + a['due'] if a['due'] else ''})"
                                            for a in result["action_items"]], ""]
            md += ["## Transcript", "", transcript or "(empty)"]
            path.write_text("\n".join(md), encoding="utf-8")
            self.notes.add({"title": title, "start": start.isoformat(timespec="minutes"), "file": str(path),
                            "attendees": attendees, **result})
            n = len(result["action_items"])
            first = re.split(r"(?<=[.!?])\s", result["summary"], 1)[0]
            say = (f"Your notes from {title} are ready. {first} "
                   + (f"There {'is one action item' if n == 1 else f'are {n} action items'}; say 'go through the "
                      "action items' to make reminders from them." if n else "No action items came up."))
            if held:
                say += " " + held.split(". ", 1)[-1]
        except Exception as e:
            log.exception("meeting write-up failed")
            say = f"I couldn't write up the meeting notes: {e}"
        finally:
            self.writing = False
        announce = getattr(self.reg, "announce", None)
        if announce:
            announce(say)

    def action_items(self) -> str:
        last = self.notes.latest()
        if not last or not last.get("action_items"):
            return "The last meeting notes have no action items."
        from .inbox import parse_when

        mem = getattr(self.reg, "memory", None)
        if mem is None:
            return "Reminders aren't available."
        made, skipped = [], 0
        for it in last["action_items"]:
            mine = _plain(it.get("owner", "you")) in ("you", "me", "", "user") or "you" in _plain(it.get("owner", ""))
            if not mine:
                continue
            due = parse_when(it["due"], future=True) if it.get("due") else None
            when = (due.replace(hour=9, minute=0) if due else
                    (datetime.now().astimezone() + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0))
            if when <= datetime.now().astimezone():
                when = datetime.now().astimezone() + timedelta(hours=1)
            from .memory_tools import _friendly

            if self.reg.confirm(f"Make a reminder: {it['task']}, {_friendly(when)}?"):
                mem.add_reminder(it["task"], when)
                made.append(it["task"])
            else:
                skipped += 1
        self.reg.declined = False
        if not made and not skipped:
            return "None of the action items are yours (they belong to other people)."
        return (f"Made {len(made)} reminder{'s' if len(made) != 1 else ''}"
                + (f": {'; '.join(made)}" if made else "") + (f". Skipped {skipped}." if skipped else "."))


def register(reg: ToolRegistry, cfg) -> None:
    m = Meetings(reg, cfg)
    reg.meetings = m
    reg.add("meeting_prep",
            "A briefing for the next meeting (or one named in `which`): who's in it, their latest email, "
            "what was agreed last time, anything open with them.",
            params({"which": {"type": "string"}}), m.meeting_prep)
    reg.add("meeting_notes",
            "Take notes in a meeting or call: action=start ('take notes'), stop ('stop taking notes'; the "
            "write-up follows a minute later), status, last (the latest notes), action_items (go through the "
            "last notes' action items and make reminders after a yes for each). title = optional.",
            params({"action": {"type": "string"}, "title": {"type": "string"}}), m.meeting_notes)
