import os
import sys
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "news_bot"))
try:
    from google import genai  # noqa: F401
except ImportError:  # offline: the SDK is never called by these tests
    google, sdk, sdk_types = (types.ModuleType(n) for n in ("google", "google.genai", "google.genai.types"))
    google.genai, sdk.types = sdk, sdk_types
    sys.modules.update({"google": google, "google.genai": sdk, "google.genai.types": sdk_types})

import gemini_client as gc

GOOD = {
    "identity": {"decision": "new_event", "matched_event_id": "none", "event_date": "bad", "event_status": "x"},
    "classification": {"domain": "cybersecurity", "event_type": "attack", "affected_assets": [],
                       "attack_vectors": [], "article_role": "initial_report", "reliability": "verified"},
    "entities": {"organizations": [], "products": []},
    "facts": {"facts": [{"text": "x"}]},
    "editorial": {"title": "ع", "summary": "م", "details": [], "importance_score": 999,
                  "channel_context_summary": "", "why_it_matters": "", "why_evidence": ""},
}


class StagedTests(unittest.TestCase):
    def setUp(self):
        self.saved = {name: os.environ.get(name) for name in ("GEMINI_API_KEY", "GEMINI2")}
        os.environ.update({"GEMINI_API_KEY": "one", "GEMINI2": "two"})

    def tearDown(self):
        for name, value in self.saved.items():
            os.environ.pop(name, None) if value is None else os.environ.update({name: value})

    def test_second_key_only_on_quota_errors(self):
        from api_keys import with_backup_key

        def call(error):
            used = []

            def run(key):
                used.append(key)
                if key == "one":
                    raise RuntimeError(error)
                return "ok"

            try:
                with_backup_key(run)
            except RuntimeError:
                pass
            return used

        self.assertEqual(call("429 RESOURCE_EXHAUSTED"), ["one", "two"])
        self.assertEqual(call("500 server error"), ["one"])

    def run_with(self, is_leak=False, **replies):
        calls, table = [], {**GOOD, **replies}
        original = gc._request_json

        def fake(prompt, stage, model, api_key=None):
            calls.append(stage)
            if table[stage] is None:
                raise gc.GeminiUnavailable("down")
            return table[stage]

        gc._request_json = fake
        try:
            return gc.analyze_candidate(1, {"title": "t"}, [], "none", is_leak), calls
        finally:
            gc._request_json = original

    def test_five_stages_merge_with_safe_defaults(self):
        result, calls = self.run_with()
        self.assertEqual(calls, list(GOOD))
        self.assertEqual(result[0]["event_date"], "unknown")
        self.assertEqual(result[0]["importance_score"], 50)

    def test_leak_path_uses_three_requests(self):
        both = {**GOOD["classification"], **GOOD["entities"], **GOOD["facts"]}
        result, calls = self.run_with(is_leak=True, extraction=both)
        self.assertEqual(calls, ["identity", "extraction", "editorial"])
        self.assertTrue(result)

    def test_full_text_extraction_rejects_unrelated_pages(self):
        from article_text import cut_at_sentence, extract
        page = "<nav><p>" + "menu " * 30 + "</p></nav>" + "<p>Acme database breach confirmed today by officials.</p>" * 1
        page += "".join(f"<p>Acme database breach detail number {i} from the investigators report.</p>" for i in range(12))
        self.assertIn("detail number 11", extract(page, "Acme database breach"))
        self.assertNotIn("menu", extract(page, "Acme database breach"))
        self.assertEqual(extract(page, "Rocket launch delayed again"), "")
        self.assertEqual(cut_at_sentence("First one. Second sentence here.", 16), "First one.")

    def test_why_line_needs_evidence_from_the_article(self):
        article = {"summary": "Admins should update SharePoint immediately."}
        reply = {"summary": "م", "why_it_matters": "حدّث الآن", "why_evidence": "should update SharePoint immediately"}
        self.assertIn("لماذا يهمك: حدّث الآن", gc._with_why(reply, article))
        self.assertEqual(gc._with_why({**reply, "why_evidence": "all users lost their data"}, article), "م")

    def test_repeat_stops_after_one_request(self):
        result, calls = self.run_with(identity={**GOOD["identity"], "decision": "duplicate"})
        self.assertEqual((result, calls), ([], ["identity"]))

    def test_contradiction_is_doubt(self):
        result, _ = self.run_with(identity={**GOOD["identity"], "decision": "new_development"})
        self.assertEqual(result, [])

    def test_missing_key_retries_once_then_stops(self):
        with self.assertRaises(gc.GeminiUnavailable):
            self.run_with(facts={})

    def test_entities_are_optional_but_classification_is_not(self):
        self.assertTrue(self.run_with(entities=None)[0])
        with self.assertRaises(gc.GeminiUnavailable):
            self.run_with(classification=None)


if __name__ == "__main__":
    unittest.main()
