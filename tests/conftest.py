"""Shared test setup. Scripts live in scripts/ (not a package), so put it on the path, and
redirect every file a module writes to a temporary folder: tests never touch real data."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture
def profile_tmp(tmp_path, monkeypatch):
    """profile_store reading the fixture profile and writing updates to a temp file."""
    import profile_store
    monkeypatch.setattr(profile_store, "PROFILE", FIXTURES / "profile.yaml")
    monkeypatch.setattr(profile_store, "UPDATES", tmp_path / "profile_updates.jsonl")
    return profile_store


@pytest.fixture
def ideas_file(tmp_path):
    """An ideas log with one brief's three ideas (1 = main, 2–3 = backups)."""
    path = tmp_path / "ideas.jsonl"
    rows = [{"week_of": "2026-11-16", "slot": "educational", "kind": k, "pitch": f"Idea {i}",
             "format": "educational", "status": "proposed", "brief": "briefs/2026-11-14.md",
             "created_at": "2026-11-15T02:35:35+00:00"}
            for i, k in enumerate(["main", "backup1", "backup2"], 1)]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path
