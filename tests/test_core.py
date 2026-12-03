from datetime import datetime, timedelta

import pytest

from jarvis.agent import Agent
from jarvis.config import ConfigError, LLMConfig, assert_local_llm, load_config
from jarvis.memory import Memory
from jarvis.tools import ToolRegistry, params
from jarvis.tools.system import make_open_app, open_url
from jarvis.voice.tts import clean_for_speech


# ---------- local-only guard ----------
@pytest.mark.parametrize("url", ["http://localhost:1234/v1", "http://127.0.0.1:1234/v1", "http://192.168.1.50:1234/v1"])
def test_local_llm_allowed(url):
    assert_local_llm(LLMConfig(base_url=url))


@pytest.mark.parametrize("url", ["https://api.openai.com/v1", "https://8.8.8.8/v1"])
def test_cloud_llm_refused(url):
    with pytest.raises(ConfigError):
        assert_local_llm(LLMConfig(base_url=url))


def test_cloud_llm_override():
    assert_local_llm(LLMConfig(base_url="https://8.8.8.8/v1", allow_non_local_llm=True))


def test_example_config_loads():
    cfg = load_config()
    assert cfg.llm.model
    assert "notepad" in cfg.apps


# ---------- tool registry ----------
def test_registry_runs_and_handles_bad_json():
    reg = ToolRegistry()
    reg.add("add", "add", params({"a": {"type": "integer"}, "b": {"type": "integer"}}), lambda a, b: a + b)
    assert reg.run("add", '{"a": 2, "b": 3}') == "5"
    assert reg.run("add", "{not json").startswith("Error")
    assert reg.run("nope", "{}").startswith("Error")
    assert reg.run("add", '{"a": 1}').startswith("Error")


def test_confirmation_declined_blocks_tool():
    ran = []
    reg = ToolRegistry(confirm=lambda q: False)
    reg.add("danger", "x", params(), lambda: ran.append(1), confirm=True)
    out = reg.run("danger", "{}")
    assert out.startswith("NOT DONE") and not ran and reg.declined


def test_confirmation_approved_runs_tool():
    reg = ToolRegistry(confirm=lambda q: True)
    reg.add("danger", "x", params(), lambda: "done", confirm=True)
    assert reg.run("danger", "{}") == "done"


# ---------- system tools ----------
def test_open_app_rejects_unlisted(monkeypatch):
    opened = []
    from jarvis import platforms as osx

    monkeypatch.setattr(osx, "open_app", lambda t: opened.append(t))
    open_app = make_open_app({"notepad": "notepad.exe"})
    assert "not on the approved" in open_app("cmd.exe /c del *")
    assert opened == []
    assert open_app("Notepad") == "Opened notepad."
    assert opened == ["notepad.exe"]


def test_open_url_only_http(monkeypatch):
    monkeypatch.setattr("webbrowser.open", lambda u: None)
    assert open_url("file:///C:/Windows/System32").startswith("Only")
    assert open_url("javascript:alert(1)").startswith("Only")
    assert "example.com" in open_url("https://example.com/page")


# ---------- memory ----------
def test_memory_keyword_fallback_and_reminders(tmp_path):
    m = Memory(tmp_path / "t.db", embed_client=None)
    m.remember("Sam's favorite coffee is a cortado")
    m.remember("The garage code is unrelated")
    hits = m.recall("favorite coffee")
    assert hits and "cortado" in hits[0]["note"]

    past = datetime.now().astimezone() - timedelta(seconds=1)
    future = datetime.now().astimezone() + timedelta(hours=1)
    m.add_reminder("due now", past)
    m.add_reminder("later", future)
    due = m.due_reminders()
    assert [r["text"] for r in due] == ["due now"]
    assert m.due_reminders() == []  # delivered only once
    assert [r["text"] for r in m.pending_reminders()] == ["later"]


# ---------- agent history trimming ----------
def test_history_trim_keeps_tool_pairs():
    cfg = load_config()
    cfg.llm.history_char_budget = 300
    agent = Agent(cfg, ToolRegistry())
    for i in range(10):
        agent.history += [
            {"role": "user", "content": f"question {i} " + "x" * 40},
            {"role": "assistant", "content": "", "tool_calls": [{"id": str(i)}]},
            {"role": "tool", "tool_call_id": str(i), "content": "r" * 40},
            {"role": "assistant", "content": "answer " + "y" * 40},
        ]
    trimmed = agent._trimmed_history()
    assert trimmed[0]["role"] == "user"
    assert trimmed[-1]["content"].startswith("answer")
    assert len(trimmed) < len(agent.history)


def test_clean_for_speech():
    assert clean_for_speech("**Hi** it's 44°F [here](http://x.y)") == "Hi it's 44 degrees here"


# ---------- repeated tool calls (model loops) ----------
def _looping_agent(script):
    """An agent whose model replies from `script`: a list of (content, tool_calls); tools=[] calls are logged."""
    cfg = load_config()
    reg = ToolRegistry()
    calls = []
    reg.add("get_weather", "weather", {"type": "object", "properties": {}}, lambda: calls.append(1) or "cold, 30F")
    agent = Agent(cfg, reg)
    agent.mode, agent.claude = "server", None
    offered = []

    def fake_complete(messages, schemas, on_text):
        offered.append(bool(schemas))
        return script(len(offered), bool(schemas))
    agent._complete = fake_complete
    return agent, calls, offered


def test_repeated_tool_call_is_not_rerun_and_forces_an_answer():
    tc = lambda n: [{"id": f"c{n}", "name": "get_weather", "arguments": "{}"}]
    # keeps calling get_weather while tools are offered; answers once they're taken away
    agent, calls, offered = _looping_agent(lambda n, tools: ("", tc(n)) if tools else ("Cold, 30 degrees.", []))
    assert agent.ask("weather tomorrow?") == "Cold, 30 degrees."
    assert calls == [1]                                  # the lookup ran once
    assert offered == [True, True, False]                # 2nd call was a repeat -> answer without tools


def test_failed_loop_leaves_no_tool_chatter_in_history():
    n_calls = iter(range(100))
    # a different call every round and never an answer
    agent, calls, offered = _looping_agent(
        lambda n, tools: ("", [{"id": f"c{n}", "name": "get_weather", "arguments": f'{{"n": {next(n_calls)}}}'}])
        if tools else ("", []))
    reply = agent.ask("weather?")
    assert "round in circles" in reply
    assert [m["role"] for m in agent.history] == ["user", "assistant"]      # no tool calls kept


# ---------- names: corrections, duplicate notes, promised notes ----------
def test_transcript_corrections():
    from jarvis.voice.stt import make_corrector

    fix = make_corrector({"Alex Dowty": "Alex Doughty", "D-O-U-G-H-T-Y": "Doughty"})
    assert fix("I want you to call alex dowty.") == "I want you to call Alex Doughty."
    assert fix("It's spelled D-O-U-G-H-T-Y") == "It's spelled Doughty"
    assert fix("ring the doorbell, Alex Dowtyamy") == "ring the doorbell, Alex Dowtyamy"   # whole words only


def test_duplicate_notes_are_not_saved_twice(tmp_path):
    from jarvis.memory import Memory

    m = Memory(tmp_path / "m.db")
    a = m.remember_once("Alex Doughty is the user's wife.")
    b = m.remember_once("alex doughty is the user's wife")
    assert a[1] is True and b == (a[0], False)
    assert len(m.list_notes()) == 1


def _note_agent(reply_text, call_remember=False):
    cfg = load_config()
    reg = ToolRegistry()
    saved = []
    reg.add("remember", "", {"type": "object", "properties": {"note": {"type": "string"}}},
            lambda note, lasting=False: saved.append(note) or "Saved to memory (note 1).")
    agent = Agent(cfg, reg)
    agent.mode, agent.claude = "server", None
    state = {"n": 0}

    def fake_complete(messages, schemas, on_text):
        state["n"] += 1
        if call_remember and state["n"] == 1:
            return "", [{"id": "r1", "name": "remember", "arguments": '{"note": "Doughty is spelled D-O-U-G-H-T-Y"}'}]
        return reply_text, []
    agent._complete = fake_complete
    return agent, saved


def test_promised_note_is_actually_saved():
    agent, saved = _note_agent("Of course, sir. I've made a note of that.")
    agent.ask("Make a note that when I say Alex Dowty the Dowty is actually spelled with D-O-U-G-H-T-Y.")
    assert saved == ["The user said: When I say Alex Dowty the Dowty is actually spelled with D-O-U-G-H-T-Y"]


def test_promised_note_not_doubled_or_invented():
    agent, saved = _note_agent("Done.", call_remember=True)
    agent.ask("Remember that Doughty is spelled D-O-U-G-H-T-Y.")
    assert saved == ["Doughty is spelled D-O-U-G-H-T-Y"]                     # the model saved it; no second copy
    for q in ["Notepad is my favorite editor.", "Remember when we went to Springfield?", "What's the weather?"]:
        agent, saved = _note_agent("Sure.")
        agent.ask(q)
        assert saved == [], q


def test_two_step_note_is_actually_saved():
    # "If I ask you to write down a note..." -> "What note would you like me to jot down?" -> the note
    agent, saved = _note_agent("Very well, sir. I've noted your test note.")
    agent.history.append({"role": "assistant", "content": "Of course, sir. What note would you like me to jot down for you?"})
    agent.ask("Just a test note, I don't know where it goes.")
    assert saved == ["The user said: Just a test note, I don't know where it goes."]
    # an ordinary answer after an ordinary question isn't a note
    agent, saved = _note_agent("Noted, sir.")
    agent.history.append({"role": "assistant", "content": "Shall I check the weather?"})
    agent.ask("No thanks, I'm fine for now.")
    assert saved == []


class _FakeTrips:
    def __init__(self):
        self.trip = {"name": "Eppley Airfield, Springfield"}

    def end_trip(self):
        self.trip = None
        return "Stopped watching traffic to Eppley Airfield, Springfield."


def test_cancelled_trip_is_actually_ended():
    # the model said "I've cancelled your trip" without calling end_trip; the heartbeat kept the trip
    for said in ["cancel the trip to Epley.", "Stop watching traffic", "end my drive please",
                 "forget about the trip"]:
        agent, _ = _note_agent("I've cancelled your trip to Eppley Airfield, sir.")
        agent.tools.trips = _FakeTrips()
        agent.ask(said)
        assert agent.tools.trips.trip is None, said
    for said in ["How's traffic?", "Stop at the gas station on the way to the airport on my trip",
                 "What's my ETA?", "Should I cancel the trip?"]:
        agent, _ = _note_agent("Sure.")
        agent.tools.trips = _FakeTrips()
        agent.ask(said)
        assert agent.tools.trips.trip is not None, said


def test_eta_spoken_letter_by_letter():
    assert clean_for_speech("Your ETA is 4:40. Two ETAs.") == "Your E-T-Eigh is 4:40. Two E-T-Eighs."
    assert clean_for_speech("The beta and Etna") == "The beta and Etna"


# ---------- the AI server's prompt cache ----------
def test_prompt_prefix_has_no_date_and_questions_carry_it():
    cfg = load_config()
    agent = Agent(cfg, ToolRegistry())
    today = datetime.now()
    sp = agent._system_prompt()
    assert str(today.year) not in sp and today.strftime("%B") not in sp     # stable all day, every day
    agent._complete = lambda messages, schemas, on_text: ("Hi.", [])
    agent.ask("hello")
    asked = agent.history[0]["content"]
    assert f"{today:%A, %B} {today.day}, {today.year}, " in asked and ("AM)" in asked or "PM)" in asked)


def test_keep_warm_only_after_a_reload_and_never_during_a_question():
    from datetime import date

    cfg = load_config()
    agent = Agent(cfg, ToolRegistry())
    warmed, states = [], iter(["ours", "absent", "ours", "ours", "other", "ours", "ours"])
    agent._ollama_state = lambda: next(states)
    agent._warm = lambda backend, prefixes: warmed.append(prefixes) or True
    agent._warmed_on = date.today()
    last = agent._keep_warm_step("ours")        # still loaded since start-up: nothing to do
    last = agent._keep_warm_step(last)          # unloaded (server restart): never loads it itself
    assert warmed == []
    Agent._active = 1                           # reloaded, but a question is running: wait
    last = agent._keep_warm_step(last)
    Agent._active = 0
    assert warmed == [] and last == "absent"
    last = agent._keep_warm_step(last)          # next look: warm it
    assert len(warmed) == 1 and last == "ours"
    last = agent._keep_warm_step(last)          # another job's model: leave it alone
    assert len(warmed) == 1
    last = agent._keep_warm_step(last)          # ours again: warm
    agent._warmed_on = date(2000, 1, 1)
    agent._keep_warm_step(last)                 # a new day: warm once more
    assert len(warmed) == 3


def test_car_tool_list_without_flipping_the_shared_flag():
    reg = ToolRegistry()
    reg.add("open_app", "Open an app", params({}), lambda: "ok")
    reg.add("get_time", "Time", params({}), lambda: "noon")
    assert len(reg.schemas()) == 2 and not reg.remote
    car = [s["function"]["name"] for s in reg.schemas(remote=True)]
    assert "get_time" in car and "open_app" in car and not reg.remote          # the phone app has every tool
