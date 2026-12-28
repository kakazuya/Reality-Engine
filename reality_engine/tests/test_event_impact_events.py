import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from reality_engine.research.event_impact import events
from reality_engine.research.event_impact.__main__ import check


class TestEvents(unittest.TestCase):
    day = "2024-04-05"
    text = (
        "date : apr 05, 2024 resolution of the monetary policy committee "
        "decided to keep the policy repo rate unchanged at 6. 50 per cent. "
        "objective of achieving the inflation target."
    )
    body = "Posted On:\n 05 APR 2024 1:02PM by PIB Delhi\nThe Union Cabinet has approved a scheme."
    title = "Cabinet approves scheme for cotton"

    def test_resolution(self):
        row = events.repo(self.day, self.text)
        self.assertEqual((row["change_bp"], row["level_bp"]), (0, 650))
        self.assertTrue(row["known_at"].endswith("23:59:59.999999+05:30"))
        self.assertIn(row["aim"], self.text)
        self.assertIn(row["quote"], self.text)
        self.assertIsNone(events.repo("2024-04-06", self.text))
        self.assertIsNone(events.repo(self.day, "minutes of " + self.text))

    def test_unknown_change(self):
        row = events.repo(
            self.day, self.text.replace("keep", "reduce").replace("unchanged at", "to")
        )
        self.assertIsNone(row["change_bp"])

    def test_post(self):
        args = self.day, self.day + "T13:02", self.title
        row = events.cabinet(*args, self.body)
        self.assertEqual(row["product"], "cotton")
        self.assertIsNone(row["direction"])
        self.assertIsNone(row["aim"])
        self.assertIsNone(events.cabinet(*args, self.body + " in a written reply"))
        self.assertIsNone(events.cabinet(*args, self.body.replace("PM", "AM")))

    def test_first_copy_and_check(self):
        def fixture(_, census):
            yield "doc/1", None, "", None, self.text, events.repo(self.day, self.text)
            for i in range(100):
                for minute in ("03", "02"):
                    title = self.title + str(i)
                    body = self.body.replace("02PM", minute + "PM")
                    row = events.cabinet(
                        self.day, self.day + "T13:" + minute, title, body
                    )
                    yield f"pib/{i}{minute}", None, "", None, title + "\n" + body, row

        with (
            TemporaryDirectory() as tmp,
            patch.object(events, "sources", fixture),
            patch.object(
                events, "connect_ro", return_value=events.sqlite3.connect(":memory:")
            ),
        ):
            folder = Path(tmp) / "new"
            events.build(folder)
            check(folder / "events.db")
            with events.sqlite3.connect(folder / "events.db") as db:
                self.assertEqual(
                    db.execute("select count(*) from event").fetchone()[0], 101
                )
                db.execute("update release set level_bp=0")
            db.close()
            with self.assertRaises(ValueError):
                check(folder / "events.db")

    def test_broader_approval_and_objective(self):
        body = self.body.replace("Union Cabinet", "Cabinet Committee on Security")
        for start in (
            "Union Cabinet approves ",
            "Cabinet approved ",
            "Cabinet approves",
            "CCEA approves ",
        ):
            row = events.cabinet(
                self.day,
                self.day + "T13:02",
                start + "increase in sugar subsidy",
                body + " The decision seeks to protect small farmers.",
            )
            self.assertEqual(row["actor"], "CCS")
            self.assertEqual(row["direction"], "up")
            self.assertEqual(row["product"], "sugar")
            self.assertEqual(row["aim"], "seeks to protect small farmers.")

    def test_no_background_aim(self):
        for background in [
            "The company was established with the objective of promoting exports.",
            "One component aims to supply free seeds.",
        ]:
            row = events.cabinet(
                self.day,
                self.day + "T13:02",
                "Cabinet clears a project",
                self.body + "\n\n" + background,
            )
            self.assertIsNone(row["aim"])
        row = events.cabinet(
            self.day,
            self.day + "T13:02",
            "New programme",
            self.body.replace(
                "Union Cabinet",
                "Cabinet Committee of Economic Affairs chaired by the Prime Minister",
            )
            + " With a view to explore the ocean.",
            "Cabinet",
        )
        self.assertEqual(row["actor"], "CCEA")
        self.assertEqual(row["aim"], "With a view to explore the ocean.")

    def test_missing_census(self):
        from unittest.mock import Mock

        from reality_engine.research.event_impact.__main__ import audit_coverage

        live = Mock()
        live.execute.return_value = [
            (23, "Cabinet", "Opening of a new mission", ""),
            (24, "Ministry", "Free grain", self.body),
        ]
        db = Mock()
        db.execute.return_value = []
        with self.assertRaisesRegex(ValueError, "23.*24"):
            audit_coverage(live, db)

    def test_non_approval_title(self):
        row = events.cabinet(
            self.day, self.day + "T13:02", "Cabinet increases prices", self.body
        )
        self.assertEqual(row["decision"], "The Union Cabinet has approved a scheme.")
        self.assertIsNone(
            events.cabinet(
                self.day,
                self.day + "T13:02",
                "Cabinet note",
                self.body.replace("approved", "considered"),
            )
        )

    def test_prior_level(self):
        row = {"change_bp": None, "level_bp": 525, "known_at": "2025-12-05"}
        prior = {"level_bp": 550, "known_at": "2025-10-01", "source": "doc/123"}
        events.derive(row, prior)
        self.assertEqual(row["change_bp"], -25)
        self.assertIn("doc/123", row["method"])

    def test_ministry_repeat_requires_unique_prior(self):
        prior = {}
        original = {
            "known_at": "2024-04-05T12:00",
            "issuer": "Cabinet",
            "source": "pib/a",
            "decision": "Establishment of venture capital fund dedicated to space startups and technology",
            "package": "first",
        }
        events.link_post(original, prior)
        follow = {
            **original,
            "issuer": "Space ministry",
            "package": "second",
            "source": "pib/b",
            "known_at": "2024-04-06T12:00",
        }
        events.link_post(follow, prior)
        self.assertEqual(follow["package"], "first")
        self.assertIn("pib/a", follow["method"])
        later = {**follow, "known_at": "2024-05-06T12:00", "package": "later"}
        events.link_post(later, prior)
        self.assertEqual(later["package"], "later")

    def test_empowered_bid_approval(self):
        line = "The Alternative Mechanism empowered by the CCEA approved the highest price bid for sale of shares."
        args = self.day, self.day + "T13:02", "Strategic buyer selected"
        body = self.body.split("Delhi")[0] + "Delhi\n" + line
        row = events.cabinet(*args, body, "Ministry of Finance")
        self.assertEqual(row["instrument"], "strategic disinvestment")
        self.assertEqual(row["actor"], "CCEA-empowered Alternative Mechanism")
        self.assertIsNone(row["direction"])
        for token in ("empowered", "approved", "highest"):
            self.assertFalse(
                events.panel_bid("Ministry of Finance", line.replace(token, ""))
            )
        self.assertFalse(events.panel_bid("Ministry of Tourism", line))

    def test_retrospective_approval(self):
        args = (
            self.day,
            self.day + "T13:02",
            "Cabinet approves Memorandum on Cooperation",
        )
        for phrase in (
            "gives ex-post facto approvalfor",
            "granted ex post facto approval for",
            "ex-post facto approved",
        ):
            row = events.cabinet(
                *args, self.body.replace("has approved", phrase), "Cabinet"
            )
            self.assertEqual(row["instrument"], "agreement")
            self.assertEqual(row["stage"], "ex_post_facto")
        row = events.cabinet(
            *args,
            self.body + " Ex-post facto approval is given for prior spending.",
            "Cabinet",
        )
        self.assertEqual(row["stage"], "approved")

    def test_reaction_pib_2062116_keeps_only_the_original_decision(self):
        title = (
            "Union Cabinet's approval of status of classical language status to inter-alia "
            "Pali and Prakrit Languages fulfills the dreams and aspirations of Minority Communities- NCM"
        )
        body = (
            "Posted On:\n 04 OCT 2024 6:25PM by PIB Delhi\n\n"
            " The Union Cabinet has approved grant of status of Classical Language to, "
            "inter-alia, Pali and Prakrit Languages."
        )
        for headline in (
            title,
            "Commission welcomes Cabinet decision on languages",
            "Cabinet's decision on languages benefits communities",
        ):
            self.assertIsNone(
                events.cabinet(
                    "2024-10-04",
                    "2024-10-04T18:25",
                    headline,
                    body,
                    "Ministry of Minority Affairs",
                )
            )
        original = events.cabinet(
            "2024-10-03",
            "2024-10-03T20:30",
            "Cabinet approves conferring status of Classical Language to Marathi, Pali, Prakrit, Assamese and Bengali languages",
            "Posted On:\n 03 OCT 2024 8:30PM by PIB Delhi\n\n The Union Cabinet chaired by the Prime Minister has approved to confer the status of Classical Language to Marathi, Pali, Prakrit, Assamese and Bengali languages.",
            "Cabinet",
        )
        self.assertEqual(original["known_at"], "2024-10-03T20:30:59.999999+05:30")
