"""Tests for OpenCode model discovery used by the desktop model picker."""

from __future__ import annotations

import json
import sqlite3

from open_desktop_ai.runtimes.opencode_runtime import discover_opencode_models


def _make_db(path, rows: list[dict]) -> None:
    con = sqlite3.connect(path)
    con.execute(
        "create table session_message (id text primary key, session_id text, type text, "
        "seq integer, time_created integer, time_updated integer, data text)"
    )
    for i, row in enumerate(rows):
        con.execute(
            "insert into session_message values (?,?,?,?,?,?,?)",
            (f"m{i}", "s", "user", i, i, i, json.dumps(row)),
        )
    con.commit()
    con.close()


def test_discover_opencode_models_reads_config_and_recent_sessions(tmp_path):
    db = tmp_path / "opencode.db"
    _make_db(
        db,
        [
            {"metadata": {"model": {"providerID": "opencode", "modelID": "subq-savant-1.4-free"}}},
            {"metadata": {"model": {"providerID": "opencode", "modelID": "muse-ember-1.1-free"}}},
            {"metadata": {"model": {"providerID": "opencode", "modelID": "subq-savant-1.4-free"}}},
            {"metadata": {"model": {"providerID": "ollama", "modelID": "llama3.2:1b"}}},
        ],
    )
    cfg = tmp_path / "opencode.json"
    cfg.write_text(
        json.dumps(
            {
                "model": "opencode/configured-model",
                "provider": {"custom": {"models": {"my-model": {}}}},
            }
        ),
        encoding="utf-8",
    )

    models = discover_opencode_models(db_path=db, config_path=cfg, limit=10)

    assert models[0] == "opencode/configured-model"
    assert "custom/my-model" in models
    assert "opencode/subq-savant-1.4-free" in models
    assert "ollama/llama3.2:1b" in models
    assert models.count("opencode/subq-savant-1.4-free") == 1


def test_discover_opencode_models_respects_limit(tmp_path):
    db = tmp_path / "opencode.db"
    _make_db(
        db,
        [{"metadata": {"model": {"providerID": "opencode", "modelID": f"model-{i}"}}} for i in range(10)],
    )
    assert len(discover_opencode_models(db_path=db, config_path=tmp_path / "none.json", limit=3)) == 3


def test_discover_opencode_models_missing_sources_is_empty(tmp_path):
    assert discover_opencode_models(db_path=tmp_path / "missing.db", config_path=tmp_path / "missing.json") == []
