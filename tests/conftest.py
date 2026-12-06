import pytest


@pytest.fixture(autouse=True)
def _home_history_sandbox(tmp_path, monkeypatch):
    """No test may write Jarvis's real home history (data/home/history.db)."""
    from jarvis.tools import home_history

    monkeypatch.setattr(home_history, "DB_PATH", tmp_path / "history.db")
    monkeypatch.setattr(home_history, "_recorder", None)
    yield
    if home_history._recorder is not None:
        home_history._recorder.close()


@pytest.fixture(autouse=True)
def _texts_sandbox(tmp_path, monkeypatch):
    """No test may read the real Phone Link message store (the user's texts)."""
    from jarvis.tools import texts

    monkeypatch.setattr(texts, "PHONE_LINK_ROOT", tmp_path / "no-phone-link")
    monkeypatch.setattr(texts, "PHONE_STORE", tmp_path / "no-phone-store" / "texts.db")
    monkeypatch.setattr(texts, "LISTENERS", [])


@pytest.fixture(autouse=True)
def _controls_sandbox(tmp_path, monkeypatch):
    """No test may read or write the real saved HUD switches (data/controls.json)."""
    from jarvis.web import hub

    monkeypatch.setattr(hub, "CONTROLS_PATH", tmp_path / "controls.json")


@pytest.fixture(autouse=True)
def _brand_health_sandbox(tmp_path, monkeypatch):
    """No test may read or write the real record of which home services can be reached
    (data/home/brand_health.json)."""
    from jarvis.tools import home_brands

    monkeypatch.setattr(home_brands, "HEALTH_FILE", tmp_path / "brand_health.json")


@pytest.fixture(autouse=True)
def _pages_sandbox(tmp_path, monkeypatch):
    """No test may read or write the real custom pages, their secrets or sign-ins (data/pages/)."""
    from jarvis import page_sources, pages

    monkeypatch.setattr(page_sources, "PAGES_DIR", tmp_path / "pages")
    monkeypatch.setattr(pages, "_cache", {})
    monkeypatch.setattr(pages, "_sources", {})
