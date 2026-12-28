import pytest

from reality_engine.scripts import command_board as b


def test_an_area_has_one_owner_until_it_is_done():
    d: dict = {}
    b.act(d, "claim", area="deck-list", by="ds-a", under="opus", text="one list")
    with pytest.raises(ValueError, match="held by ds-a"):
        b.act(d, "claim", area="deck-list", by="ds-c", under="neon", text="same work")
    with pytest.raises(ValueError, match="belongs to"):
        b.act(d, "done", area="deck-list", by="ds-c", text="not mine")
    b.act(d, "stuck", area="deck-list", by="ds-a", text="two attempts failed")
    assert "[stuck] deck-list" in b.show(d)
    b.act(d, "done", area="deck-list", by="opus", text="solved")
    assert b.show(d) == "nothing open" and "solved" in b.show(d, True)
    b.act(d, "claim", area="deck-list", by="ds-c", under="neon", text="second round")
    assert d["deck-list"]["by"] == "ds-c" and len(d["deck-list"]["log"]) == 4


def test_only_a_commander_answers_a_question():
    d: dict = {}
    n = b.act(d, "ask", by="ds-a", under="opus", text="may I widen the list?")
    with pytest.raises(ValueError, match="only a commander"):
        b.act(d, "answer", area=n, by="ds-a", text="yes")
    b.act(d, "answer", area=n, by="neon", text="yes")
    assert b.act(d, "ask", by="ds-a", under="opus", text="next") == "?2"


def test_the_board_file_survives_a_refused_write(tmp_path, capsys):
    f = tmp_path / "x" / "board.json"
    assert b.main(["--board", str(f), "claim", "a", "--by", "one", "--under", "opus", "goal"]) == 0
    assert b.main(["--board", str(f), "claim", "a", "--by", "two", "--under", "neon", "goal"]) == 1
    capsys.readouterr()
    assert b.main(["--board", str(f), "show"]) == 0
    assert "one -> opus" in capsys.readouterr().out
