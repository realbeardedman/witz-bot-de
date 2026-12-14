import datetime as dt
import json
import os
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bot  # noqa: E402


class R:
    def __init__(self, code, data):
        self.status_code, self._data, self.text = code, data, json.dumps(data)

    def json(self):
        return self._data


DRAFT = {"choice": 1, "quotes": [{"quote": "q", "speaker": "s", "real_source": "neu"}] * 6,
         "hooks": ["h"] * 5, "send_to": "Jemandem, der Formulare liebt", "comment_question": "Ja oder nein?",
         "teaser": "Endlich sagt es mal einer."}
FINAL = {"ok": True, "score": 9, "scores": [9, 5, 5, 5, 5, 5], "reason": "konkret", "hook": "Rate mal, wer das gesagt hat",
         "quote": "Bitte ziehen Sie eine Nummer und warten Sie.", "speaker": "Sisyphos, am Bürgeramt",
         "send_to": "jemandem, der Formulare liebt"}


def fake_llm(final):
    def llm(system, user):
        return dict(final) if "Schlussredaktion" in system else dict(DRAFT)
    return llm


def fake_feed(titles):
    now = time.gmtime()
    return lambda url: types.SimpleNamespace(entries=[
        {"title": f"{t} - Tagesschau", "link": f"https://example.org/{i}", "source": {"title": "Tagesschau"},
         "published_parsed": now} for i, t in enumerate(titles)])


class BotTests(unittest.TestCase):
    def setUp(self):
        # keine echten Netzaufrufe in Tests: nur das (gefälschte) Hauptmodell bewertet, keine Instagram-Zahlen
        for p in (mock.patch.object(bot, "judge_panel", lambda: [bot.llm]),
                  mock.patch.object(bot, "performance_examples", lambda history: {})):
            p.start()
            self.addCleanup(p.stop)
        self.state = []
        patches = [
            mock.patch.object(bot, "load_state", lambda: list(self.state)),
            mock.patch.object(bot, "render", lambda c, *a, **k: 12.0),
            mock.patch.object(bot, "save_json", lambda *a, **k: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_blocklist_catches_compounds_but_not_harmless_words(self):
        self.assertTrue(bot.blocked("Flugzeugabsturz in den Alpen"))
        self.assertTrue(bot.blocked("Unfallopfer gefunden"))
        self.assertFalse(bot.blocked("Neuer Prozessor vorgestellt"))
        self.assertFalse(bot.blocked("Brandenburg digitalisiert Ämter"))

    def run_engine(self, funny=9):
        def llm(system, user):
            if "Witze" in system:
                return {"candidates": [{"occasion": 1, "quote": "Bitte ziehen Sie eine Nummer und warten Sie.",
                                        "speaker": "Methusalem", "fact": "wurde 969 Jahre alt",
                                        "hook": "Rate mal, wer das gesagt hat"}]}
            if "spontan" in system:
                return {"guesses": [{"n": 1, "names": ["Kafka", "Beamter", "Goethe"]}]}
            return {"ratings": [{"n": 1, "fact": "969 Jahre", "known": True, "twist": True, "spoiler": False,
                                 "safe": True, "funny": funny, "shareable": True, "specific": True,
                                 "target": "Behörden"}], "best": 1, "hook": "Rate mal, wer das gesagt hat",
                    "send_to": "Jemandem, der Formulare liebt", "comment_question": "Ja oder nein?",
                    "teaser": "Endlich sagt es mal einer."}
        with mock.patch.object(bot, "llm", llm), \
             mock.patch.object(bot.feedparser, "parse", fake_feed(["Bürgeramt: Wartezeit steigt auf zwölf Wochen"])), \
             mock.patch.dict(bot.CFG, {"evergreen": [], "topics": bot.CFG["topics"][2:3]}):
            return bot.make_joke([], set())

    def test_german_quote_marks_and_dash(self):
        c = self.run_engine()
        self.assertEqual(c["setup"], "„Bitte ziehen Sie eine Nummer und warten Sie.“")
        self.assertEqual(c["punchline"], "– Methusalem")
        self.assertTrue(c["send_to"].startswith("jemandem"))
        self.assertEqual(c["source"], "Tagesschau")

    def test_caption_has_satire_note_and_max_five_hashtags(self):
        c = self.run_engine()
        self.assertIn("Satire.", c["caption"])
        self.assertLessEqual(c["caption"].split("\n")[-1].count("#"), 5)
        self.assertNotIn("Methusalem", c["caption"].split("\n")[0])  # Teaser verrät den Urheber nicht

    def test_low_score_is_rejected(self):
        self.assertIsNone(self.run_engine(funny=7))

    def test_too_long_speaker_is_rejected(self):
        long_speaker = dict(FINAL, speaker="Johann Wolfgang von Goethe an einem verregneten Dienstag in Weimar beim Frühstück")
        self.assertFalse(bot.valid(long_speaker))
        self.assertTrue(bot.valid(dict(FINAL, setup=FINAL["quote"], punchline=FINAL["speaker"])))

    def test_blocked_headlines_and_seen_links_are_skipped(self):
        with mock.patch.object(bot.feedparser, "parse", fake_feed(["Schwerer Unfall auf der A9", "Bahn erfindet neue Ausrede"])):
            out = bot.fetch_candidates(bot.CFG["topics"][2], {"https://example.org/1"})
        self.assertEqual(out, [])

    def test_publish_refuses_wrong_account(self):
        env = {"GITHUB_REPOSITORY": "realbeardedman/witz-bot-de", "IG_USER_ID": "1", "IG_ACCESS_TOKEN": "t"}
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(bot.requests, "get", lambda *a, **k: R(200, {"username": "citation.needed.daily"})):
            with self.assertRaises(SystemExit) as cm:
                bot.publish_guard()
        self.assertIn("Falsches", str(cm.exception))

    def test_publish_refuses_other_repository(self):
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "realbeardedman/witz-bot"}):
            with self.assertRaises(SystemExit) as cm:
                bot.publish_guard()
        self.assertIn("nur im Repository", str(cm.exception))

    def test_publish_guard_accepts_correct_account(self):
        env = {"GITHUB_REPOSITORY": "realbeardedman/witz-bot-de", "IG_USER_ID": "1", "IG_ACCESS_TOKEN": "t",
               "IG_EXPECTED_USERNAME": "im.zweifel.goethe"}
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(bot.requests, "get", lambda *a, **k: R(200, {"username": "im.zweifel.goethe"})):
            bot.publish_guard()

    def test_long_texts_fit_in_frame(self):
        c = {"date": "t", "headline": "Bundesagentur meldet: Antragsformular für die Digitalisierung von Antragsformularen jetzt nur noch auf Papier erhältlich",
             "source": "Süddeutsche Zeitung", "hook": "Das hätte niemand kommen sehen. Außer Kafka.",
             "setup": bot.quoted("Wir digitalisieren jetzt alles, bitte reichen Sie den Antrag dafür in dreifacher Ausfertigung per Fax beim zuständigen Amt ein."),
             "punchline": "– Franz Kafka, Sachbearbeiter seit 1912", "send_to": "jemandem, der noch ein Faxgerät besitzt"}
        L = bot.layout(c)
        self.assertLessEqual(L["punch_y"] + L["punch"].height, bot.MAIN_BOTTOM)

    def test_duplicate_quote_and_recent_speaker_are_rejected(self):
        history = [{"setup": "„Bitte ziehen Sie eine Nummer und warten Sie.“", "punchline": "– Noah, auf der Arche"}]
        self.assertIn("Zitat", bot.duplicate({"setup": "Bitte ziehen Sie eine Nummer, und warten Sie!", "punchline": "Kafka"}, history))
        self.assertIn("noah", bot.duplicate({"setup": "Neuer Satz", "punchline": "Noah, beim Packen"}, history))
        self.assertIsNone(bot.duplicate({"setup": "Neuer Satz", "punchline": "Sisyphos"}, history))

    def test_failed_reservation_posts_nothing(self):
        def failing_git(*args):
            raise bot.subprocess.CalledProcessError(1, "git")
        uploads = []
        with mock.patch.object(bot, "git", failing_git), \
             mock.patch.object(bot, "publish_reel", lambda *a: uploads.append(a) or "m1"):
            with self.assertRaises(SystemExit) as cm:
                bot.reserve({"date": "2026-12-01-0617", "headline": "h"})
        self.assertIn("Nichts gepostet", str(cm.exception))
        self.assertEqual(uploads, [])

    def test_reservation_then_publish_marks_entry(self):
        store = []
        with mock.patch.object(bot, "load_state", lambda: [dict(e) for e in store]), \
             mock.patch.object(bot, "save_json", lambda path, data: store.__setitem__(slice(None), data)), \
             mock.patch.object(bot, "git", lambda *a: None):
            i = bot.reserve({"date": "2026-12-01-0617", "headline": "h", "setup": "s", "punchline": "p"})
            self.assertEqual(store[i]["status"], "reserved")
            bot.record(i, "media42")
        self.assertEqual(store[i]["status"], "published")
        self.assertEqual(store[i]["media_id"], "media42")

    def test_instagram_errors_are_shortened(self):
        msg = bot.ig_error(R(400, {"error": {"code": 190, "error_subcode": 463, "message": "x" * 500}}))
        self.assertIn("Code 190/463", msg)
        self.assertLess(len(msg), 220)


class CardTests(unittest.TestCase):
    def test_long_card_renders(self):
        j = {"setup": "„" + "Sehr langes erfundenes Zitat " * 6 + "“", "punchline": "– Baron Münchhausen, auf der Kanonenkugel",
             "headline": "Eine ziemlich lange Schlagzeile über Rabatte, Behörden und künstliche Intelligenz " * 2,
             "source": "Testzeitung"}
        img = bot.card_quote(12, j)
        self.assertEqual(img.size, (bot.SW, bot.SH))


class FallbackTests(unittest.TestCase):
    def setUp(self):
        self.saved = (bot.GEMINI_DOWN, bot.GEMINI_RETRIED, bot.USED_FALLBACK, bot.GEMINI_PAUSE)
        bot.GEMINI_DOWN = bot.GEMINI_RETRIED = bot.USED_FALLBACK = False
        bot.GEMINI_PAUSE = 0

    def tearDown(self):
        bot.GEMINI_DOWN, bot.GEMINI_RETRIED, bot.USED_FALLBACK, bot.GEMINI_PAUSE = self.saved

    def test_gemini_second_round_before_cloudflare(self):
        calls = []
        def fake_round(key, system, user):
            calls.append(1)
            return None if len(calls) == 1 else {"ok": True}
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "x"}), \
             mock.patch.object(bot, "gemini_round", fake_round), \
             mock.patch.object(bot, "cf_run") as cf:
            self.assertEqual(bot.llm("s", "u"), {"ok": True})
        self.assertEqual(len(calls), 2)
        cf.assert_not_called()
        self.assertFalse(bot.USED_FALLBACK)

    def test_cloudflare_marks_fallback(self):
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "x"}), \
             mock.patch.object(bot, "gemini_round", return_value=None), \
             mock.patch.object(bot, "cf_run", return_value=({"ok": True}, None)):
            bot.llm("s", "u")
        self.assertTrue(bot.USED_FALLBACK)

    def test_strict_review_needs_nine(self):
        art = {"title": "Schlagzeile", "source": "Quelle"}
        fin = {"setup": "Zitat", "punchline": "Sokrates"}
        with mock.patch.object(bot, "cf_run", return_value=({"score": 8, "reason": "schief"}, None)):
            self.assertFalse(bot.strict_review(art, fin)[0])
        with mock.patch.object(bot, "cf_run", return_value=({"score": 9, "reason": "gut"}, None)):
            self.assertTrue(bot.strict_review(art, fin)[0])
        with mock.patch.object(bot, "cf_run", return_value=(None, "Fehler")):
            self.assertFalse(bot.strict_review(art, fin)[0])


class SendTargetTests(unittest.TestCase):
    def test_double_prefix_removed(self):
        self.assertEqual(bot.send_target("Schick das jemandem, der nur noch Pakete öffnet."),
                         "jemandem, der nur noch Pakete öffnet")

    def test_bad_start_falls_back(self):
        self.assertEqual(bot.send_target("Schick das an den Lichtsuchenden", "deiner Kollegin mit drei Abos"),
                         "deiner Kollegin mit drei Abos")
        self.assertEqual(bot.send_target("an den Lichtsuchenden"), bot.T_["default_send"])


if __name__ == "__main__":
    unittest.main()


class LearningTests(unittest.TestCase):
    def post(self, i, fmt="Schlagzeile", days_ago=5):
        stamp = (bot.dt.datetime.now(bot.dt.timezone.utc) - bot.dt.timedelta(days=days_ago)).isoformat(timespec="minutes")
        return {"kind": "reel", "media_id": str(i), "format": fmt, "posted": stamp,
                "setup": f"„Zitat {i}“", "punchline": f"– Figur {i}"}

    def test_examples_need_enough_new_posts(self):
        with mock.patch.object(bot, "media_insights", lambda mid: {"views": 10}):
            self.assertEqual(bot.performance_examples([self.post(i) for i in range(5)]), {})
            old_style = [self.post(i, fmt="Zeitreisender") for i in range(10)]
            self.assertEqual(bot.performance_examples(old_style), {})
            fresh = [self.post(i, days_ago=0) for i in range(10)]
            self.assertEqual(bot.performance_examples(fresh), {})

    def test_shares_weigh_more_than_views(self):
        stats = {"1": {"views": 200, "shares": 0}, "2": {"views": 50, "shares": 10}}
        posts = [self.post(i) for i in range(1, 7)]
        with mock.patch.object(bot, "media_insights", lambda mid: stats.get(mid, {"views": 5})):
            ex = bot.performance_examples(posts)
        self.assertEqual(ex["good"][0]["speaker"], "Figur 2")
        self.assertEqual(ex["good"][1]["speaker"], "Figur 1")
        self.assertEqual(ex["good"][0]["quote"], "Zitat 2")

    def test_missing_permission_disables_learning(self):
        with mock.patch.object(bot, "media_insights", lambda mid: None):
            self.assertEqual(bot.performance_examples([self.post(i) for i in range(8)]), {})

    def test_running_gag_after_five_posts_without_goethe(self):
        reels = [{"kind": "reel", "punchline": f"– Figur {i}"} for i in range(5)]
        hint, prefer = bot.running_gag(reels)
        self.assertTrue(hint)
        self.assertEqual(prefer, {"goethe"})
        hint, prefer = bot.running_gag(reels[:2] + [{"kind": "reel", "punchline": "– Johann Wolfgang von Goethe"}])
        self.assertEqual((hint, prefer), ("", set()))

    def test_panel_has_three_judges(self):
        self.assertEqual(len(bot.judge_panel()), 3)


class LatenessGateTest(unittest.TestCase):
    def test_late_github_cron_is_skipped_only_when_limit_set(self):
        import schedule_plan as sp
        now = dt.datetime(2026, 12, 15, 5, 0, tzinfo=dt.timezone.utc)    # 06:00 Berlin, cron was 17:17 the day before
        cfg = {"max_delay_hours": 3}
        self.assertTrue(sp.too_late("17 17 * * *", now, cfg, "schedule"))
        self.assertIsNone(sp.too_late("17 17 * * *", now, cfg, "workflow_dispatch"))
        self.assertIsNone(sp.too_late("17 17 * * *", now, {}, "schedule"))
        on_time = dt.datetime(2026, 12, 15, 16, 40, tzinfo=dt.timezone.utc)   # 17:40 Berlin
        self.assertIsNone(sp.too_late("17 17 * * *", on_time, cfg, "schedule"))


class GoetheGagFilterTest(unittest.TestCase):
    def test_goethe_may_appear_twice_in_batch(self):
        import joke_engine as je
        occ = [{"title": "Bahn", "kind": "theme", "lang": "de"}]
        cands = [{"occasion": 1, "quote": "Wir bitten um etwas Geduld.", "speaker": "Johann Wolfgang von Goethe",
                  "hook": "Wer hat's gesagt?", "fact": "Faust und Farbenlehre"},
                 {"occasion": 1, "quote": "Hier wird nichts mehr verlängert.", "speaker": "Johann Wolfgang von Goethe",
                  "hook": "Wer hat's gesagt?", "fact": "Faust und Farbenlehre"}]
        keep, dropped = je.mechanical(cands, occ, [], "de", exempt={"goethe"})
        self.assertEqual(len(keep), 2, dropped)
        keep, dropped = je.mechanical(cands, occ, [], "de")
        self.assertEqual(len(keep), 1)
