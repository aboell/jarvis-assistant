"""Voice conversation loop: push-to-talk or wake word, with optional status
overlay and optional web HUD (controller + event hub)."""

from __future__ import annotations

import logging
import queue
import re
import threading
import time

import numpy as np
import sounddevice as sd
from rich.console import Console

from .. import languages, switching
from .stt import (HALLUCINATIONS, Listener, Microphone, Transcriber, WakeWord, find_device,  # noqa: F401
                  make_transcriber)
from .tts import Speaker

log = logging.getLogger(__name__)
console = Console()

# The English words (each language's are in languages/<code>.py; run() uses those of every listed one)
_EN = [languages.get("en")]
YES, NO = languages.words(_EN, "yes"), languages.words(_EN, "no")
EXIT = languages.exit_regex(_EN)
# Whole-utterance "be quiet" commands: stop and say nothing.
HUSH = languages.hush_regex(_EN)


class _NullUI:
    def set(self, state: str, text: str = "") -> None:
        pass


class _UI:
    """Sends state changes to the overlay orb and/or the web HUD."""

    def __init__(self, overlay=None, hub=None):
        self.overlay, self.hub = overlay, hub

    def set(self, state: str, text: str = "") -> None:
        if self.overlay:
            self.overlay.set(state, text)
        if self.hub:
            self.hub.publish({"type": "state", "status": state, "detail": text})


def chime(device=None, freq=880.0, dur=0.12):
    t = np.linspace(0, dur, int(22050 * dur), endpoint=False)
    tone = (0.25 * np.sin(2 * np.pi * freq * t) * np.hanning(len(t))).astype(np.float32)
    sd.play(tone, 22050, device=device)
    sd.wait()


def run_voice(cfg, wake: bool = False, overlay: bool = False, ctl=None, hub=None,
              stop: threading.Event | None = None) -> None:
    stop = stop or threading.Event()
    if not overlay:
        _session(cfg, wake, _UI(None, hub), stop, ctl, hub)
        return

    from .overlay import Overlay

    orb = Overlay(cfg.assistant.name, on_quit=stop.set)
    ui = _UI(orb, hub)

    def worker():
        try:
            _session(cfg, wake, ui, stop, ctl, hub)
        except Exception:
            log.exception("voice session crashed")
            ui.set("error", "Voice session crashed; see jarvis.log")
            time.sleep(3)
        finally:
            orb.close()

    threading.Thread(target=worker, daemon=True, name="voice-session").start()
    try:
        orb.run()
    except KeyboardInterrupt:
        pass
    stop.set()


def _session(cfg, wake: bool, ui, stop: threading.Event, ctl=None, hub=None) -> None:
    from ..cli import _show_tool, build
    from ..memory import ReminderWatcher

    v = cfg.voice
    name = cfg.assistant.name
    in_dev = find_device(v.input_device, "input")
    out_dev = find_device(v.output_device, "output")

    from ..startup_progress import StartupProgress

    # the languages Jarvis listens and speaks in ([voice] languages; English only by default)
    langs = languages.enabled(cfg)
    yes_rx, no_rx = languages.words(langs, "yes"), languages.words(langs, "no")
    exit_rx, hush_rx = languages.exit_regex(langs), languages.hush_regex(langs)
    heard_nothing = languages.hallucinations(langs) | HALLUCINATIONS

    progress = StartupProgress(lambda text: ui.set("thinking", text + "…"))
    progress.step("Loading the voice models")
    with console.status("[cyan]Loading voice models (first run downloads them)...[/]"):
        speaker = Speaker(v.tts_voice, output_device=out_dev, speed=v.tts_speed, engine=v.tts_engine,
                          comma_pause=v.comma_pause)
        languages.setup_speaker(cfg, speaker)            # a voice for each language after the main one
        stt = make_transcriber(v, languages=[lang.code for lang in langs])
        mic = Microphone(in_dev)
        listener = Listener(mic, v.silence_seconds, v.max_utterance_seconds)
        waker = WakeWord(v.wake_word, v.wake_threshold) if wake else None
    from .duck import make_ducker

    speaker.ducker = make_ducker(cfg)    # music and videos get quieter while Jarvis talks

    speak_lock = threading.Lock()
    turn = {"source": "voice"}   # where the current request came from

    def publish(ev: dict) -> None:
        if hub:
            hub.publish(ev)

    # the HUD caption follows the voice: each piece is shown as it starts playing
    speaker.on_piece = lambda text, secs: publish({"type": "say", "text": text, "seconds": round(secs, 2)})

    def muted() -> bool:
        """Speak is off on the HUD: Jarvis says nothing out loud, replies or announcements (email, reminders,
        home alerts, meeting prep...). They still show on the HUD."""
        return ctl is not None and not ctl.speak_replies

    def alert_chime(freq: float) -> None:
        if not muted():
            chime(out_dev, freq=freq)

    def forced_language() -> str | None:
        """The HUD's language switch: a code when it's set to one language, None on AUTO."""
        return ctl.forced_language() if ctl is not None and hasattr(ctl, "forced_language") else None

    def lang_now():
        """The Language of the request being answered (the main one for typed requests)."""
        return speaker.language(turn.get("lang"))

    def speak(text: str, barge: bool = False, lang: str | None = None) -> None:
        """Say `text`. barge=True (replies) lets the wake word interrupt it. Nothing at all while muted.
        `lang`: the language code it's in (None: the main language, e.g. announcements)."""
        if muted():
            return
        if not barge:
            interrupted.clear()        # an announcement: a stop from before doesn't silence it
        with speak_lock:
            ui.set("speaking", text)
            if barge:
                start_speaking()
            else:
                mic.paused = True      # don't transcribe our own voice
            try:
                speaker.say(text, lang)
            finally:
                speaking.clear()
                time.sleep(0.2)
                mic.flush()
                mic.paused = False
                if not interrupted.is_set():
                    ui.set("idle", text)

    def listen(start_timeout: float = 6.0) -> str:
        ui.set("listening", "")
        listener.start_frames = int(start_timeout * 16000 / 1280)
        audio = listener.record()
        if audio is None:
            ui.set("idle", "")
            return ""
        ui.set("thinking", "Transcribing…")
        t = time.perf_counter()
        text = stt.transcribe(audio, language=forced_language())
        lang = getattr(stt, "last_language", None)
        turn["lang"] = lang if len(langs) > 1 else None
        log.info("STT %.1fs audio -> %.2fs%s: %r", len(audio) / 16000, time.perf_counter() - t,
                 f" ({lang})" if len(langs) > 1 else "", text)
        return "" if text.lower().strip(" .!?,¿¡") in heard_nothing else text

    active = {"stream": None}  # speech stream for the reply in progress

    # ---- interrupting a reply: HUD stop button / Esc, or the wake word said while Jarvis talks
    interrupted = threading.Event()   # current reply was stopped: say nothing more
    speaking = threading.Event()      # a reply is being spoken (barge-in watch active)
    barged = threading.Event()        # stopped by voice: listen for the next request
    barge_on = bool(waker is not None and v.barge_in)

    def interrupt(source: str = "web") -> None:
        """Stop what Jarvis is doing now: speech (a reply or an announcement), the answer being written,
        or listening. Nothing is muted: the next request works as usual."""
        busy = speaking.is_set() or speaker.level > 0 or (hub is not None and hub.state.get("status") != "idle")
        speaker.stop()                 # also an announcement, even right after an earlier stop
        listener.cancel.set()          # stop listening (the request in progress is dropped)
        if interrupted.is_set():
            return
        interrupted.set()
        agent.cancelled.set()          # stop generating the rest of the answer
        log.info("stopped (%s)", source)
        if busy:
            publish({"type": "notice", "text": "Stopped."})
        ui.set("idle", "Stopped")

    if ctl is not None:
        ctl.on_stop = interrupt

    def barge_watch() -> None:
        """While a reply is spoken, listen for the wake word to cut it off."""
        while not stop.is_set():
            if not speaking.wait(0.2):
                continue
            if ctl is not None and not ctl.mic_enabled.is_set():
                time.sleep(0.1)
                continue
            waker.model.reset()
            while speaking.is_set() and not stop.is_set() and not interrupted.is_set():
                f = mic.read(timeout=0.3)
                if f is None:
                    continue
                if max(waker.model.predict(f).values()) >= v.barge_threshold:
                    barged.set()
                    interrupt("voice")
            waker.model.reset()
            while speaking.is_set() and not stop.is_set():   # wait for the reply to wind down
                time.sleep(0.05)

    if barge_on:
        threading.Thread(target=barge_watch, daemon=True, name="barge-in").start()

    def start_speaking() -> None:
        # with barge-in the mic stays live during replies (only the wake word is checked)
        mic.flush()
        mic.paused = not barge_on
        speaking.set()

    def finish_active_stream() -> None:
        s = active["stream"]
        if s is not None:
            active["stream"] = None
            s.finish()

    def confirm(question: str) -> bool:
        finish_active_stream()  # let any half-spoken reply finish first
        console.print(f"[bold yellow]Confirm:[/] {question}")
        if ctl is not None and (turn["source"] == "web" or not ctl.mic_enabled.is_set() or muted()):
            return ctl.ask_confirm(question)
        # the question comes from a tool, in the main language; the answer may be in any listed language
        speak(question + " " + langs[0].say("yes_or_no"))
        lang = turn.get("lang")
        ans = listen(6.0)
        turn["lang"] = lang                  # the rest of the reply stays in the request's language
        console.print(f"[dim]  heard: {ans or '(nothing)'}[/]")
        return bool(ans) and bool(yes_rx.search(ans)) and not no_rx.search(ans)

    if ctl is not None:
        ctl.set_languages(langs)                   # the HUD's language switch: AUTO or one of these

        def play_sample(code: str, voice: str) -> str:
            """SETTINGS > VOICE > LANGUAGES ▶: say the language's sample line with `voice` on this PC."""
            lang = languages.get(code)
            engine = lang.engine_of(voice)
            if engine is None:
                raise ValueError(f"{voice} isn't a {lang.name} voice")
            if muted():
                raise ValueError("Speak is off on the HUD")
            with speak_lock:
                speaker.preview(engine, voice, lang.say("sample"), code)
            return f"{lang.name}: {voice} ({engine})"

        ctl.on_sample = play_sample

    progress.step("Setting up the tools and connections")
    agent, memory = build(cfg, voice=True, confirm=confirm)
    agent.tools.mic, agent.tools.stt = mic, stt          # meeting notes record and transcribe with these
    if ctl is not None:
        ctl.agent = agent
        ctl.speaker = speaker          # the remote API reuses the loaded voice
        ctl.stt = stt                  # ...and the loaded Whisper model (/v1/transcribe)
        agent.mode = ctl.mode
        ctl.update({})  # publish settings (e.g. whether Claude is available)
    if hub is not None:
        agent.on_event = hub.publish

        def on_tool(tname, args, result):
            _show_tool(tname, args, result)
            hub.publish({"type": "tool", "name": tname, "args": args, "result": result[:600]})

        agent.on_tool = on_tool

    with console.status("[cyan]Warming up...[/]") as status:
        def step(text):
            progress.step(text)
            status.update(f"[cyan]{text}...[/]")

        agent.warm_up(progress=step)    # cache the system prompt + tools
        step("Getting the voice ready")
        speaker.synthesize("Ready.")    # first Kokoro call is slower
        for lang in langs[1:]:
            try:
                speaker.synthesize(lang.native, lang.code)   # each extra language's voice too
            except Exception as e:
                log.warning("the %s voice failed its warm-up: %s", lang.name, e)
    progress.done()

    def on_due(r):
        console.print(f"\n[bold magenta]⏰ Reminder:[/] {r['text']}")
        publish({"type": "reminder", "text": r["text"]})
        publish({"type": "announce", "kind": "reminder", "text": f"Reminder: {r['text']}"})   # linked devices
        alert_chime(660)
        speak(f"Reminder: {r['text']}")

    watcher = ReminderWatcher(memory, on_due)
    watcher.start()

    # things Jarvis says unprompted (meeting prep, a reply that didn't come, notes ready, focus over)
    def announce(text: str) -> None:
        from ..persona import sir

        text = sir(text)
        publish({"type": "notice", "text": text})
        publish({"type": "announce", "kind": "notice", "text": text})       # linked devices say it too
        console.print(f"[bold cyan]{name}:[/] {text}")
        alert_chime(740)
        speak(text)

    from ..productivity import start_background

    start_background(agent.tools, announce, lambda text: publish({"type": "notice", "text": text}))

    # new email (Microsoft 365 accounts): announced like reminders, quietly at night
    mail_cfg = cfg.raw.get("email", {})
    mailer = getattr(agent.tools, "mailer", None)
    notify = str(mail_cfg.get("notify", "speak")).lower()
    if mailer is not None and notify in ("speak", "hud"):
        from ..tools.mail import MailWatcher, announce_new_mail

        focus = getattr(agent.tools, "focus", None)

        def on_mail(account, msgs):
            def say(text):
                publish({"type": "announce", "kind": "mail", "text": text})   # linked devices say it too
                alert_chime(880)
                speak(text)

            announce_new_mail(account.label, msgs, focus=focus, notify=notify,
                              quiet_hours=str(mail_cfg.get("quiet_hours", "22:00-07:00")), publish=publish, speak=say)

        MailWatcher(mailer, on_mail, interval=60 * float(mail_cfg.get("check_minutes", 2))).start()
    mic.start()

    # live audio levels for the HUD visualizer
    def level_ticker():
        while not stop.is_set():
            if hub and hub.clients:
                lvl = 0.0 if (mic.paused or (ctl and not ctl.mic_enabled.is_set())) else mic.level
                if ctl:
                    ctl.mic_level = lvl
                hub.publish({"type": "level", "mic": round(lvl, 4), "spk": round(speaker.level, 4)})
            time.sleep(0.07)

    if hub:
        threading.Thread(target=level_ticker, daemon=True, name="levels").start()

    def handle(text: str, source: str = "voice", after_barge: bool = False) -> bool:
        """Process one request. Returns False to quit."""
        turn["source"] = source
        forced = forced_language()
        if source != "voice":
            turn["lang"] = forced            # typed or from the car: the switch's language, else the main one
        lang = lang_now()
        lang_code = turn.get("lang")
        # with several languages, the AI is told which one this request was in (it replies in it)
        agent.spoken_language = lang.name if len(langs) > 1 and (source == "voice" or forced) else ""
        console.print(f"[bold green]You{' (web)' if source == 'web' else ''}:[/] {text}")
        publish({"type": "user", "text": text, "source": source})
        if exit_rx.search(text) and source == "voice":
            speak(lang.say("signing_off"), lang=lang_code)
            return False
        interrupted.clear()
        barged.clear()
        if after_barge and hush_rx.match(text):
            # "stop" / "never mind" (e.g. right after cutting a reply off): just go quiet
            ui.set("idle", "")
            return True
        speak_it = ctl is None or ctl.speak_replies
        sw = switching.parse(text)
        if sw is not None:
            # "switch to Claude" / "use this PC" / "use the AI server": handled in code, no model call
            msg = switching.apply(sw, agent, ctl)
            log.info("AI switch: %s", msg)
            console.print(f"[bold cyan]{name}:[/] {msg}")
            publish({"type": "assistant", "text": msg, "backend": "system", "seconds": 0})
            if not sw.rest:
                if speak_it:
                    speak(msg)
                ui.set("idle", msg)
                return True
            if speak_it:
                speak(msg)
            text = sw.rest
            publish({"type": "user", "text": text, "source": source})
        ui.set("thinking", text)
        t0 = time.perf_counter()
        spoken: list[str] = []

        def on_text(delta: str) -> None:
            if interrupted.is_set():
                return                       # stopped: drop the rest of the reply
            publish({"type": "delta", "text": delta})
            spoken.append(delta)
            if not speak_it:
                return
            # Stream the answer into speech as it is generated.
            if active["stream"] is None:
                active["stream"] = speaker.stream(lang_code)
                start_speaking()
                ui.set("speaking", "")
            active["stream"].feed(delta)

        lock = ctl.agent_lock if ctl else threading.Lock()
        try:
            with lock:
                reply = agent.ask(text, on_text=on_text)
        except Exception as e:
            log.exception("agent failed")
            ui.set("error", str(e)[:100])
            from ..agent import explain_llm_error

            reply = explain_llm_error(e) or lang.say("no_model")
            console.print(f"[red]{e}[/]")
        log.info("turn %.2fs via %s", time.perf_counter() - t0, agent.last_backend)
        streamed = "".join(spoken).strip()
        if interrupted.is_set():
            shown = (streamed + " …" if streamed else "") + " [stopped]"
        else:
            shown = reply
        console.print(f"[bold cyan]{name}:[/] {shown}")
        publish({"type": "assistant", "text": shown.strip(), "backend": agent.last_backend,
                 "seconds": round(time.perf_counter() - t0, 2)})

        if interrupted.is_set():
            finish_active_stream()
        elif not speak_it:
            finish_active_stream()
            ui.set("idle", reply)
        elif active["stream"] is not None and reply.strip() and reply.strip() in streamed:
            ui.set("speaking", reply)
            with speak_lock:
                finish_active_stream()
                time.sleep(0.2)
            if not interrupted.is_set():
                ui.set("idle", reply)
        else:
            # Nothing was streamed (e.g. a declined action): speak the reply now.
            finish_active_stream()
            speaking.clear()
            speak(reply or lang.say("no_answer"), barge=True, lang=lang_code)
        speaking.clear()
        mic.flush()
        mic.paused = False
        if source != "car" and not barged.is_set() and not interrupted.is_set():
            offer_car_replies()
        if barged.is_set():
            # "Hey Jarvis" during the reply: take the next request right away
            barged.clear()
            alert_chime(880)
            mic.flush()
            nxt = listen(6.0)
            if nxt:
                return handle(nxt, "voice", after_barge=True)
            ui.set("idle", "")
        return True

    def offer_car_replies() -> None:
        """Replies dictated in the car wait for a yes at the desk: offered after the next desk request."""
        ib = getattr(agent.tools, "inbox", None)
        if ib is None or not ib.saved.items:
            return
        n = len(ib.saved.items)
        if ctl is None or ctl.speak_replies:
            speak(f"You dictated {n} repl{'y' if n == 1 else 'ies'} in the car. Let's go through "
                  f"{'it' if n == 1 else 'them'}.")
        result = ib.review_saved()
        publish({"type": "notice", "text": result})
        if ctl is None or ctl.speak_replies:
            speak(result)

    def follow_ups() -> bool:
        """Keep listening briefly for a follow-up without the wake word."""
        while not stop.is_set():
            if ctl and (not ctl.inbox.empty() or not ctl.mic_enabled.is_set()):
                return True
            text = listen(v.follow_up_seconds)
            if not text:
                return True
            if not handle(text):
                return False
        return True

    # speech settings changed by voice ("speak faster", "use George's voice") apply right away
    def on_setting(key, value):
        if key == "speech_speed":
            speaker.set_options(speed=value)
        elif key == "voice":
            speaker.set_options(voice=value)
        elif key == "comma_pause":
            speaker.comma_pause = value
        elif key == "music_volume_while_speaking" and speaker.ducker:
            speaker.ducker.level = value / 100
            speaker.ducker.enabled = value < 100
        elif key == "end_of_speech_pause":
            listener.silence_frames = int(value * 16000 / 1280)

    from .. import settings as user_settings

    user_settings.listeners.append(on_setting)

    greeting = f"{name} online."
    if cfg.assistant.user_name:
        greeting = f"{name} online. Good to hear from you, {cfg.assistant.user_name}."
    if cfg.assistant.greeting:
        try:
            greeting = cfg.assistant.greeting.format(user=cfg.assistant.user_name or "", name=name)
        except (KeyError, IndexError, ValueError):
            greeting = cfg.assistant.greeting
    console.print(f"[bold cyan]{greeting}[/]")
    publish({"type": "notice", "text": greeting})
    if ctl is None or ctl.speak_replies:
        speak(greeting)

    from ..persona import WAKE as pretty      # what to say ("Hey Jarvis", or a custom wake word's phrase)
    try:
        if ctl is not None:
            # ---- web-controlled loop: typed messages, talk button, mic switch, wake word
            while not stop.is_set():
                try:
                    typed = ctl.inbox.get_nowait()
                except queue.Empty:
                    typed = None
                if typed:
                    handle(typed, "web")
                    continue
                if not ctl.mic_enabled.is_set():
                    mic.paused = True
                    ui.set("idle", "Microphone off")
                    while not stop.is_set() and not ctl.mic_enabled.is_set() and ctl.inbox.empty():
                        time.sleep(0.1)
                    mic.flush()
                    mic.paused = False
                    continue
                if ctl.talk_requested.is_set():
                    ctl.talk_requested.clear()
                    alert_chime(880)
                    mic.flush()
                    text = listen(6.0)
                    if text and (not handle(text) or not follow_ups()):
                        return
                    continue
                if waker is None:
                    ui.set("idle", "Press Talk or type")
                    time.sleep(0.1)
                    continue
                ui.set("idle", f"Say “{pretty}”")
                heard = waker.wait(mic, should_stop=lambda: (
                    stop.is_set() or ctl.talk_requested.is_set()
                    or not ctl.mic_enabled.is_set() or not ctl.inbox.empty()))
                if not heard:
                    continue
                alert_chime(880)
                mic.flush()
                text = listen(6.0)
                if text and (not handle(text) or not follow_ups()):
                    return
        elif wake:
            while not stop.is_set():
                console.print(f"[dim]Listening for '{pretty}'... (Ctrl+C to quit)[/]")
                ui.set("idle", f"Say “{pretty}”")
                if not waker.wait(mic, should_stop=stop.is_set):
                    break
                alert_chime(880)
                mic.flush()
                text = listen(6.0)
                if not text:
                    continue
                if not handle(text) or not follow_ups():
                    return
        else:
            console.print("[dim]Press Enter, then speak. Type q + Enter to quit.[/]")
            while not stop.is_set():
                mic.paused = True
                ui.set("idle", "Press Enter in the console to talk")
                cmd = console.input("[bold green]⏎ to talk[/] ").strip().lower()
                if cmd in ("q", "quit", "exit"):
                    break
                mic.flush()
                mic.paused = False
                alert_chime(880)
                console.print("[dim]  listening...[/]")
                text = listen(6.0)
                if not text:
                    console.print("[dim]  (didn't catch anything)[/]")
                    continue
                if not handle(text):
                    return
    except KeyboardInterrupt:
        console.print()
    finally:
        watcher.stop()
        mic.close()
