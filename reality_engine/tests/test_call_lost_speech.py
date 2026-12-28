"""Lost-speech regression rules: non-speech buckets end at dialogue; a second
conference in one file starts its own turns; unlabelled dialogue is refused, not guessed."""
import os, sys
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from reality_engine.scripts import call_turns as ct

LONG = ("Our revenue for the quarter grew strongly and we expect this momentum to continue in the coming year. "
        "We have expanded our distribution network across the country and our new plant is operating at a healthy "
        "utilisation level with stable input costs and improving realisations in our key product categories. "
        "The management team will now take you through the detailed financial performance and the outlook for the "
        "next financial year including our plans for capital expenditure and working capital management. "
        "Our balance sheet remains strong and we continue to generate healthy cash flows from operations which will "
        "fund our growth plans without straining our liquidity position in the near term.")

P1 = ("Acme Industries Limited\nEarnings Conference Call Transcript\nJanuary 10, 2024\n"
      "This letter confirms the transcript of the earnings call held on January 10, 2024 and uploaded on the website "
      "of the company for the information of the shareholders and the stock exchanges. "
      "We request you to take the above information on record and oblige.\n")
P2 = ("Corporate Participants\nMr. Asha Rao\nChief Financial Officer\nMr. Bala Shah\nManaging Director\n\n"
      "Asha Rao: Good morning everyone and welcome to the earnings call of Acme Industries. " + LONG + "\n"
      "Bala Shah: Thank you Asha. Our order book remains healthy and the demand environment continues to be supportive "
      "across all our key markets and product categories. " + LONG + "\n")
P3 = ("Moderator: We will now open the floor for questions from the participants on the call. Please press star and "
      "one if you would like to ask a question.\n"
      "Asha Rao: We expect margins to improve gradually as our new plant ramps up production over the next few "
      "quarters and as our product mix improves with higher value added products. " + LONG + "\n"
      "Bala Shah: Thank you for all your questions. We look forward to speaking with you again in the next quarter "
      "and sharing our progress with all of you. " + LONG + "\n")
P4 = ("participating members from the management team:\nMr. Asha Rao\nMr. Bala Shah\n\n"
      "Moderator: Good afternoon everyone and welcome to the Media Conference of Acme Industries. Our management "
      "will update you on the quarter results and the outlook for the coming year.\n"
      "Mr. Bala Shah: Thank you and good afternoon. Revenue increased twenty percent and our margins improved "
      "during the quarter despite higher input costs and freight charges. " + LONG + "\n")


def _parse(pages):
    p = ct.pages_from_text(pages)
    return ct.parse_document(p, symbol="ACME", raw_pages=p)


def test_bucket_ends_at_dialogue_and_second_conference_starts_own_turns():
    res = _parse([P1, P2, P3, P4])
    assert res["status"] == "ok"
    turns = res["turns"]
    texts = [t["text"] for t in turns]
    # speech after the title/roster and after the attendance table becomes turns
    assert any("Good morning everyone and welcome to the earnings call of Acme" in x for x in texts)
    assert any("Good afternoon everyone and welcome to the Media Conference" in x and t.get("page_start") == 4
               for t, x in zip(turns, texts))
    assert any(t["speaker"] in ("Mr. Bala Shah", "Bala Shah") and "Revenue increased twenty percent" in t["text"]
               for t in turns)
    # speech sentences never remain in a non-speech bucket
    for lf in res["leftovers"]:
        if lf["bucket"] in ("title", "participants", "front_matter"):
            assert "expect this momentum to continue" not in lf["text"]
            assert "Media Conference of Acme" not in lf["text"]
    # the attendee/table lines themselves remain out of turns
    all_text = " ".join(texts)
    assert "participating members from the management team" not in all_text


def test_unlabelled_refusal_not_guessed():
    para = ("This document contains a general description of the business and the industry in which the company "
            "operates along with various factors that may affect the performance of the company in future periods. "
            "The company continues to focus on execution and customer service across its markets while managing "
            "costs and investing in its operations for the long term benefit of all stakeholders. ")
    res = _parse(["Acme Industries Limited\nEarnings Conference Call Transcript\nJanuary 10, 2024\n" + para * 6,
                  para * 18])
    assert res["status"] == "unsplittable"
    assert res["turns"] == []
    assert "no speaker label" in (res.get("status_reason") or "")


def test_sure_turns_keep_speaker_when_text_unchanged():
    res = _parse([P1, P2, P3])
    assert res["status"] == "ok"
    by_speaker = {t["speaker"]: t for t in res["turns"]}
    assert by_speaker["Asha Rao"]["speaker_sure"] == 1
    assert by_speaker["Moderator"]["speaker_sure"] == 1
    assert all(t["speaker"] not in ("Unknown Speaker", "") for t in res["turns"])
