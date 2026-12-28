"""T-307: deck_facts in a snapshot must hold zero rows from the three failed free readers
(graded 2026-12-10, checks/F20_check_1.md item 3). The live store keeps their rows, marked
not-final; the snapshot copy excludes them by model prefix."""
from reality_engine.scripts import snapshot_research_tables as srt


def test_deck_facts_sql_excludes_failed_readers():
    assert srt.DECK_FACTS_EXCLUDED_MODELS == (
        "gemini-3.1-flash-lite@", "gemma-4-31b@", "gemma-4-26b@")
    specs = {name: sql for name, sql, _sort in srt.table_specs()}
    sql = specs["deck_facts"]
    for prefix in srt.DECK_FACTS_EXCLUDED_MODELS:
        assert f"f.model NOT LIKE '{prefix}%'" in sql, prefix


def test_alternate_checkout_announcement_sources(tmp_path):
    data = tmp_path / "reality_engine" / "data"
    data.mkdir(parents=True)
    ei = data / "alternate.db"
    local = data / "bse_announcements.db"
    local.touch()
    assert srt.sources_for(ei)["ei"] == ei.resolve()
    assert srt.sources_for(ei)["an"] == local.resolve()
    analysis = tmp_path / "analysis" / local.name
    analysis.parent.mkdir()
    analysis.touch()
    assert srt.sources_for(ei)["an"] == analysis.resolve()
