"""A config.toml with a typo gives a message a person can act on, not a Python traceback."""

import pytest

from jarvis.config import ConfigError, load_config

GOOD = '[assistant]\nname = "Jarvis"\n\n[remote]\nenabled = true\n'


def error_for(tmp_path, text: str, encoding: str = "utf-8") -> str:
    p = tmp_path / "config.toml"
    p.write_bytes(text.encode(encoding))
    with pytest.raises(ConfigError) as e:
        load_config(p)
    return str(e.value)


def test_unquoted_address_in_a_list(tmp_path):
    msg = error_for(tmp_path, GOOD + "host = [192.168.1.20]          # this PC's address\nport = 8765\n")
    assert "line 6" in msg and "  6 | host = [192.168.1.20]" in msg
    assert 'host = ["192.168.1.20"]' in msg                        # the fix, spelled out
    lines = msg.splitlines()
    shown = next(i for i, x in enumerate(lines) if x.startswith("  6 | "))
    caret = lines[shown + 1].index("^")
    assert lines[shown][caret] == "."                               # points where TOML gave up (column 16)
    assert "Traceback" not in msg and str(tmp_path) in msg


def test_unquoted_network_and_single_address(tmp_path):
    assert 'allow = ["192.168.1.0/24"]' in error_for(tmp_path, GOOD + "allow = [192.168.1.0/24]\n")
    assert 'host = "10.0.0.2"' in error_for(tmp_path, GOOD + "host = 10.0.0.2\n")


@pytest.mark.parametrize("line, hint", [
    ('allow = ["192.168.1.0/24" "10.0.0.0/24"]', "commas between items"),
    ('name = "Jarvis', "closing quote"),
    ('music = "C:\\Users\\me\\Music"', "single quotes"),
    ("name = Jarvis", "Text needs quotes"),
    ("enabled = false", "appears twice"),
    ("this is a note", "needs a # in front"),
])
def test_common_mistakes(tmp_path, line, hint):
    assert hint in error_for(tmp_path, GOOD + line + "\n")


def test_not_utf8(tmp_path):
    msg = error_for(tmp_path, GOOD + 'greeting = "¡Hola, señor!"\n', encoding="cp1252")
    assert "UTF-8" in msg and "Save As" in msg


def test_good_file_with_bom_still_loads(tmp_path):
    p = tmp_path / "config.toml"
    p.write_bytes(b"\xef\xbb\xbf" + GOOD.encode())                # Notepad's "UTF-8 with BOM"
    assert load_config(p).raw["remote"]["enabled"] is True
