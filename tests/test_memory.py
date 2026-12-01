"""Saved notes: in the prompt, spoken pronunciations, stricter recall, one-time items (never the real memory)."""
from types import SimpleNamespace

from jarvis import pronounce
from jarvis.agent import Agent
from jarvis.config import load_config
from jarvis.memory import Memory
from jarvis.tools import ToolRegistry
from jarvis.tools import memory_tools
from jarvis.voice.tts import clean_for_speech


class FakeEmbed:
    """Embeddings by keyword: each note/query becomes a vector over a small vocabulary."""
    VOCAB = ["wife", "alex", "address", "live", "home", "pronounced", "mph", "sam", "coffee", "spell"]

    def __init__(self):
        self.embeddings = SimpleNamespace(create=self.create)

    def create(self, model, input):
        text = input[0].lower()
        v = [1.0 if w in text else 0.0 for w in self.VOCAB] + [0.35]       # a shared bit: everything ~related
        return SimpleNamespace(data=[SimpleNamespace(embedding=v)])


def test_recall_keeps_only_good_matches(tmp_path):
    m = Memory(tmp_path / "m.db", FakeEmbed())
    m.remember("Alex is the user's wife")
    m.remember("The user's home address is 1 Main St, so that's where they live")
    m.remember("MPH is pronounced miles per hour")
    hits = m.recall("who is my wife Alex")
    assert [h["note"] for h in hits] == ["Alex is the user's wife"]
    assert m.recall("favorite food") == []                 # nothing close: nothing, not the least-bad notes
    assert "Main St" in m.recall("where do I live")[0]["note"]
    # without embeddings: a third of the words must match
    k = Memory(tmp_path / "k.db")
    k.remember("Sam's favorite coffee is a cortado")
    assert k.recall("favorite coffee") and k.recall("what about the garage door code today") == []


def test_notes_are_in_the_prompt_and_follow_changes(tmp_path):
    m = Memory(tmp_path / "m.db")
    reg = ToolRegistry()
    reg.memory = m
    agent = Agent(load_config(), reg)
    assert "Saved notes" not in agent._system_prompt()
    m.remember("Alex is the user's wife")
    p = agent._system_prompt()
    assert "Saved notes" in p and "- Alex is the user's wife" in p and "Older notes" not in p
    nid = m.remember("MPH is pronounced miles per hour")
    assert "- MPH is pronounced miles per hour" in agent._system_prompt()
    m.forget(nid)
    assert "MPH" not in agent._system_prompt()
    assert agent._relevant_notes("anything") == ""         # everything is listed: nothing extra per request


def test_many_notes_list_the_newest_and_add_close_ones_per_request(tmp_path):
    m = Memory(tmp_path / "m.db")
    m.remember("Sam's school is Oak Ridge")          # the oldest: won't fit
    for i in range(60):
        m.remember(f"Filler fact number {i} about nothing in particular at all")
    reg = ToolRegistry()
    reg.memory = m
    agent = Agent(load_config(), reg)
    p = agent._system_prompt()
    assert "Filler fact number 59" in p and "Oak Ridge" not in p and "Older notes aren't listed" in p
    assert len(p.split("Saved notes", 1)[1]) < agent.MEMORY_PROMPT_CHARS + 400
    extra = agent._relevant_notes("which school does Sam go to")
    assert "Oak Ridge" in extra


def test_pronunciation_notes_change_the_speech():
    found = pronounce.set_from_notes([
        "Alex Doughty (last name spelled D-O-U-G-H-T-Y) is the user's wife.",       # not a pronunciation
        "Do-U-G-H-T-Y should be pronounced Dowty",
        "The user said: MPH is pronounced miles per hour",
        "pronounce Nguyen as win",
        "The garage code is 1234"])
    assert found == {"doughty": "Dowty", "mph": "miles per hour", "nguyen": "win"}
    assert clean_for_speech("Call Alex Doughty, going 65 MPH.") == "Call Alex Dowty, going 65 miles per hour."
    assert clean_for_speech("Doughty's car, mph, Nguyen-Smith") == "Dowty's car, miles per hour, Nguyen-Smith"
    pronounce.set_from_notes([])
    assert clean_for_speech("Alex Doughty") == "Alex Doughty"


def test_pronunciations_follow_memory(tmp_path):
    m = Memory(tmp_path / "m.db")
    pronounce.watch(m)
    try:
        assert clean_for_speech("Doughty") == "Doughty"
        nid = m.remember("Doughty is pronounced Dowty")
        assert clean_for_speech("Doughty") == "Dowty"
        m.forget(nid)
        assert clean_for_speech("Doughty") == "Doughty"
    finally:
        pronounce.set_from_notes([])


def test_the_note_safety_net_leaves_one_time_items_to_the_reminder_offer():
    reg = ToolRegistry()
    saved = []
    reg.add("remember", "", {"type": "object", "properties": {"note": {"type": "string"}}},
            lambda note, lasting=False: saved.append((note, lasting)) or "Saved to memory (note 1).")
    agent = Agent(load_config(), reg)
    agent.mode, agent.claude = "server", None
    agent._complete = lambda messages, schemas, on_text: ("That's a one-off. Shall I set a reminder for 4?", [])
    agent.ask("Remember that The kids are to be picked up at 4 o'clock")
    assert saved == []
    agent._complete = lambda messages, schemas, on_text: ("I've made a note of that.", [])
    agent.ask("Remember that The kids are to be picked up at 4 o'clock")
    assert saved and saved[0][1] is True                  # it said it noted it: keep that true


def test_one_time_items_are_offered_as_reminders(tmp_path):
    m = Memory(tmp_path / "m.db")
    reg = ToolRegistry()
    memory_tools.register(reg, SimpleNamespace(), m)
    out = reg.run("remember", {"note": "The kids are to be picked up at 4 o'clock"})
    assert out.startswith("NOT SAVED") and "set_reminder" in out and m.all_notes() == []
    reg.turn_actions = []
    assert reg.run("remember", {"note": "The kids are to be picked up at 4 o'clock", "lasting": True}).startswith(
        "Saved")
    for lasting in ["Trash goes out on Tuesdays", "Mom's birthday is March 3", "Bedtime for the kids is 8",
                    "Doughty is pronounced Dowty"]:
        assert memory_tools.one_time(lasting) == "", lasting
    for once in ["call Dave tomorrow", "the plumber comes at 2:30 pm", "pick up milk tonight",
                 "meeting in 20 minutes"]:
        assert memory_tools.one_time(once), once
