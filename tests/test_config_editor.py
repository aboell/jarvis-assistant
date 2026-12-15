"""The SETTINGS screen's config.toml editor: comments kept, secrets never sent, saves checked."""

import copy
import tomllib

import pytest

from jarvis import config_editor as ce
from jarvis.config import ConfigError

SAMPLE = '''# top comment
[llm]
# where the model is
base_url = "http://localhost:1234/v1"   # LM Studio
model = "m"
temperature = 0.4
allowed = [
  '~',        # your user folder
  # 'D:\\',
]

[assistant]
name = "Jarvis"
user_name = ""

[apps]
"file explorer" = "explorer.exe"

[[email.accounts]]
label = "Work"
address = "you@example.com"
password = "s3cret-one"

[[email.accounts]]
label = "Home"
address = "me@example.com"
password = "s3cret-two"

[home.lutron]
host = "10.0.0.6"
names = { "Long Name" = "Short" }

[plex]
url = ""
token = "plex-token"
'''


@pytest.fixture()
def files(tmp_path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text(SAMPLE, encoding="utf-8")
    example = tmp_path / "config.example.toml"
    example.write_text(EXAMPLE, encoding="utf-8")
    monkeypatch.setattr(ce, "DEFAULT_CONFIG", cfg)
    monkeypatch.setattr(ce, "EXAMPLE_CONFIG", example)
    monkeypatch.setattr(ce, "BACKUPS", tmp_path / "backups")
    monkeypatch.setattr(ce, "_overrides", lambda: {})
    monkeypatch.setattr(ce, "load_config", lambda path: None)
    return cfg


EXAMPLE = '''[llm]
# Must point at a LOCAL model server.
base_url = "http://localhost:1234/v1"
temperature = 0.4       # higher = more varied

# Optional: reach a model server over SSH.
# [llm.tunnel]
# ssh_host = "ai"          # an entry in ~/.ssh/config
# local_port = 11435

[assistant]
name = "Jarvis"
'''


def test_unchanged_data_writes_the_same_text():
    assert ce.render(SAMPLE, tomllib.loads(SAMPLE)) == SAMPLE


def test_changes_keep_comments_and_layout():
    d = tomllib.loads(SAMPLE)
    d["llm"]["model"] = "other"
    d["llm"]["temperature"] = 0.7
    d["assistant"]["units"] = "metric"
    del d["assistant"]["user_name"]
    d["llm"]["tunnel"] = {"ssh_host": "box"}
    d["email"]["accounts"].append({"label": "New", "address": "n@example.com"})
    del d["plex"]
    out = ce.render(SAMPLE, d)
    assert tomllib.loads(out) == d
    assert '# where the model is\nbase_url = "http://localhost:1234/v1"   # LM Studio\nmodel = "other"' in out
    assert "  # 'D:\\\\',\n" in out or "# 'D:" in out
    assert "[llm.tunnel]\nssh_host = \"box\"" in out
    assert "[plex]" not in out and "plex-token" not in out
    assert out.startswith("# top comment\n")


def test_windows_paths_are_written_readably():
    assert ce.dump_value("C:\\Tools\\x.exe") == "'C:\\Tools\\x.exe'"
    assert ce.dump_value("it's") == '"it\'s"'
    assert ce.dump_value(6.0) == "6.0"


def test_secrets_never_reach_the_page(files):
    snap = ce.snapshot()
    text = str(snap)
    for secret in ("s3cret-one", "s3cret-two", "plex-token"):
        assert secret not in text
    acct = snap["data"]["email"]["accounts"][0]
    assert acct["password"] == {"$secret": True, "set": True}
    assert snap["data"]["home"]["lutron"]["names"] == {"$toml": '{ "Long Name" = "Short" }'}


def test_kept_secrets_follow_their_item_when_another_is_removed(files):
    snap = ce.snapshot()
    data = copy.deepcopy(snap["data"])
    accts = data["email"]["accounts"]
    for n, a in enumerate(accts):
        a["$index"] = n
        a["password"] = {"$keep": True}
    del accts[0]                                   # remove "Work"; "Home" keeps its own password
    data["plex"]["token"] = {"$keep": True}
    data["assistant"]["user_name"] = "Sam"
    res = ce.save(data)
    assert res["changed"] and res["backup"]
    saved = tomllib.loads(files.read_text(encoding="utf-8"))
    assert saved["email"]["accounts"] == [{"label": "Home", "address": "me@example.com", "password": "s3cret-two"}]
    assert saved["plex"]["token"] == "plex-token"
    assert saved["assistant"]["user_name"] == "Sam"
    assert saved["home"]["lutron"]["names"] == {"Long Name": "Short"}
    assert (files.parent / "backups" / res["backup"]).read_text(encoding="utf-8") == SAMPLE


def test_numbers_keep_their_kind_and_new_secrets_save(files):
    data = ce.snapshot()["data"]
    data["llm"]["temperature"] = 1                 # the page sends 1 for a float field
    data["plex"]["token"] = "new-token"
    for a in data["email"]["accounts"]:
        a["password"] = {"$keep": True}
    ce.save(data)
    saved = tomllib.loads(files.read_text(encoding="utf-8"))
    assert saved["llm"]["temperature"] == 1.0 and isinstance(saved["llm"]["temperature"], float)
    assert saved["plex"]["token"] == "new-token"
    assert [a["password"] for a in saved["email"]["accounts"]] == ["s3cret-one", "s3cret-two"]


def test_raw_editing_keeps_secret_markers(files):
    raw = ce.snapshot()["raw"]
    assert "s3cret" not in raw and "__KEEP:" in raw
    ce.save(raw=raw.replace('name = "Jarvis"', 'name = "Friday"'))
    text = files.read_text(encoding="utf-8")
    assert 'name = "Friday"' in text and "s3cret-one" in text and "__KEEP" not in text


def test_bad_raw_text_is_refused(files):
    with pytest.raises(ConfigError):
        ce.save(raw="[llm\nbroken")
    assert files.read_text(encoding="utf-8") == SAMPLE


def test_a_config_jarvis_cant_load_is_not_saved(files, monkeypatch):
    def refuse(path):
        raise ConfigError("bad")
    monkeypatch.setattr(ce, "load_config", refuse)
    data = ce.snapshot()["data"]
    for a in data["email"]["accounts"]:
        a["password"] = {"$keep": True}
    data["plex"]["token"] = {"$keep": True}
    data["assistant"]["name"] = "X"
    with pytest.raises(ConfigError):
        ce.save(data)
    assert files.read_text(encoding="utf-8") == SAMPLE
    assert not list(files.parent.glob("*.new"))


def test_help_and_optional_sections_come_from_the_example(files):
    secs = {s["path"]: s for s in ce.example_schema(ce.EXAMPLE_CONFIG)["sections"]}
    assert secs["llm"]["fields"][0]["help"] == "Must point at a LOCAL model server."
    assert secs["llm"]["fields"][1]["help"] == "higher = more varied"
    t = secs["llm.tunnel"]
    assert t["optional"] and t["help"] == "Optional: reach a model server over SSH."
    assert [f["key"] for f in t["fields"]] == ["ssh_host", "local_port"]
    assert t["fields"][0]["help"] == "an entry in ~/.ssh/config"


def test_unmask_keeps_unchanged_secret():
    """A secret the page echoed back untouched must survive the save (regression: it used to be dropped)."""
    old = {"llm": {"api_key": "***"}}
    sent = {"llm": {"api_key": {"$secret": True, "set": True}}}
    assert ce.unmask(sent, old) == old
