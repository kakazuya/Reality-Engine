"""Call audio pilot (T-263): marking, speaker kinds, scoring."""
from __future__ import annotations

from reality_engine.scripts.audio_colab_check import seal
from reality_engine.scripts.audio_colab_text import (
    mark_figures,
    merge,
    prep,
    reference_turns,
    word_errors,
)


def words(text: str, start: float, voice_end: float) -> list:
    parts = text.split()
    step = (voice_end - start) / len(parts)
    return [[w, start + i * step, start + (i + 1) * step] for i, w in enumerate(parts)]


def test_prep_reads_spoken_and_written_numbers_alike():
    assert prep("Q three, twenty two point eight percent") == prep("Q3 22.8%")
    assert prep("FY twenty five revenue of 1,118 crores") == ["fy25", "revenue", "of", "1118", "crore"]


def test_word_errors_counts_substitution_deletion_insertion():
    assert word_errors("a b c d".split(), "a x c d e".split()) == 2
    assert word_errors("a b c".split(), []) == 3


def test_a_figure_is_sure_only_when_the_other_engine_agrees():
    turns = [{"text": "revenue was 118 crore and margin 17 percent"}]
    mark_figures(turns, [prep("revenue was 180 crore and margin 17 percent")], need=1, min_block=2)
    agreed = {f["token"]: f["agreed"] for f in turns[0]["figures"]}
    assert agreed["17"] and not agreed["118"]
    assert all(f["unsure"] and not f["sure"] for f in turns[0]["figures"])
    assert "118[?]" in turns[0]["text_marked"]


def test_speaker_kind_follows_the_moderator_introduction():
    said = [
        ("A", "ladies and gentlemen welcome to the call i now hand over to Mr. Ravi Shah"),
        ("B", " ".join(["our business grew well this quarter"] * 7)),
        ("A", "the first question is from the line of Neha Jain from Alpha Capital please go ahead"),
        ("C", "thank you sir what is the margin guidance for next year please"),
        ("B", "we expect margins to hold near the present level for the year"),
        ("A", "the next question is from the line of Amit Rao from Beta please go ahead"),
        ("D", "what is the capital expenditure planned for the coming year sir"),
        ("B", "it will be about the same as last year we think so"),
    ]
    stream, segments, at = [], [], 0.0
    for voice, text in said:
        length = len(text.split()) * 0.5
        stream += words(text, at, at + length)
        segments.append([at, at + length, voice])
        at += length
    raw = {"id": "x", "duration_s": at, "sent_s": at, "sha256": "a" * 64,
           "engines": {"a": stream, "b": stream, "d": segments}}
    doc = merge(raw | {"seal": seal(raw)}, "a", ["b"], "d", 1, 2)
    kinds = [(t["speaker"], t["kind"]) for t in doc["turns"]]
    assert [k for _, k in kinds] == ["operator", "management", "operator", "analyst", "management",
                                     "operator", "analyst", "management"]
    assert kinds[1][0] == "Ravi Shah" and kinds[3][0] == "Neha Jain" and kinds[6][0] == "Amit Rao"


def test_reference_turns_join_wrapped_lines():
    turns = reference_turns(["Company Limited cover", "Moderator: Good day and welcome.", "Over to you.",
                             "Ravi Shah: Thank you everyone."])
    assert [t["speaker"] for t in turns] == ["Moderator", "Ravi Shah"]
    assert turns[0]["text"].endswith("Over to you.")
