import json
import shutil
import sqlite3

import brief
import reply_agent
from conftest import ROOT


def test_archived_post_reaches_brief_and_accepts_late_update(tmp_path, monkeypatch):
    data = tmp_path / "data"
    shutil.copytree(ROOT / "data", data)
    shutil.copytree(ROOT / "scripts", tmp_path / "scripts")
    shutil.copy(ROOT / "schema.sql", tmp_path)
    monkeypatch.setattr(reply_agent, "ROOT", tmp_path)
    for name, path in {"RAW": "raw", "FILL": "fill_in.csv", "LABELS": "post_labels.csv"}.items():
        monkeypatch.setattr(reply_agent, name, data / path)

    raw = data / "raw"
    post = {"id": "late-update", "timestamp": "2027-01-01T12:00:00+0000",
            "caption": "A melody in the stairwell"}
    for date, media in [("20270101", [post]), ("20270201", [])]:
        (raw / f"ig_pull_{date}.json").write_text(json.dumps({
            "pulled_at": f"{date[:4]}-{date[4:6]}-01T15:00:00+00:00", "media": media}))

    reply_agent.rebuild()
    with sqlite3.connect(data / "posts.db") as conn:
        conn.row_factory = sqlite3.Row
        facts = brief.build_facts(conn)
        latest = next(p for p in facts["posts"] if p["id"] == facts["latest_ig_post_id"])
        assert latest["title"] == post["caption"]
        assert latest["metrics"]["reach"] is None
    ctx = reply_agent.context()
    assert any(p.get("caption_start") == post["caption"] for p in ctx["posts"])
    update, problems = reply_agent.check({
        "type": "post_details", "ig_media_id": post["id"], "idea_number": None,
        "status": None, "op": None, "fields": [{"name": "effort_hours", "value": "3"}]}, ctx)
    assert not problems
    reply_agent.apply_post_and_tiktok([update])
    with sqlite3.connect(data / "posts.db") as conn:
        assert conn.execute("SELECT effort_hours FROM videos JOIN platform_posts "
                            "ON videos.id = video_id WHERE platform_media_id = ?",
                            (post["id"],)).fetchall() == [(3,)]
