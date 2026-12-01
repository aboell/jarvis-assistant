import base64
import time
from types import SimpleNamespace

from jarvis.tools import ring


def test_b64_param_takes_the_named_part_and_pads_it():
    key = base64.urlsafe_b64encode(b"\x04" + b"k" * 64).decode().rstrip("=")      # 65-byte key, unpadded
    header = f"dh={key};p256ecdsa=QUJDRA"
    out = ring.b64_param(header, "dh")
    assert base64.urlsafe_b64decode(out) == b"\x04" + b"k" * 64
    assert ring.b64_param("salt=c2FsdHNhbHQ", "salt") == "c2FsdHNhbHQ="
    assert ring.b64_param("salt=c2FsdA==", "salt") == "c2FsdA=="


def test_patched_decrypt_passes_clean_keys(monkeypatch):
    from firebase_messaging import fcmpushclient as fpc

    seen = []
    monkeypatch.setattr(fpc.FcmPushClient, "_decrypt_raw_data",
                        staticmethod(lambda c, k, s, raw: seen.append((k, s)) or b"{}"))
    monkeypatch.setattr(fpc.FcmPushClient, "_jarvis_patched", False, raising=False)
    ring.patch_push_decrypt()
    ring.patch_push_decrypt()                                  # once only
    # the library hands over the header minus 'dh=' / 'salt=', i.e. 'KEY;p256ecdsa=...'
    fpc.FcmPushClient._decrypt_raw_data({}, "QUJDREVG;p256ecdsa=WFla", "c2FsdHNhbHQ", b"x")
    assert seen == [("QUJDREVG", "c2FsdHNhbHQ=")]


def ev(kind="motion", age=5, name="Backyard camera", cam=1):
    return SimpleNamespace(kind=kind, now=time.time() - age, device_name=name, doorbot_id=cam, is_update=False)


def test_fresh_motion_announced_old_skipped_cooldown_kept():
    said = []
    r = ring.Ring({"motion_cooldown_minutes": 5}, None, announce=said.append)
    r.on_event(ev(age=2400))                                   # queued while Jarvis was off
    assert said == []
    r.on_event(ev())
    r.on_event(ev())                                           # same camera within the cooldown
    r.on_event(ev(name="Front North", cam=2))
    r.on_event(ev(kind="ding", name="Front door", cam=3))
    assert said == ["Motion at the Backyard camera, sir.", "Motion at the Front North camera, sir.",
                    "Someone's at the door, sir."]


def test_push_alive():
    assert ring.push_alive(SimpleNamespace(_receiver=SimpleNamespace(is_started=lambda: True)))
    assert not ring.push_alive(SimpleNamespace(_receiver=SimpleNamespace(is_started=lambda: False)))
    assert ring.push_alive(SimpleNamespace())                  # unknown: don't churn
