"""Checks that the pages people open on Vercel reach a Flask route.

Vercel builds this repo with its Flask preset, which serves api/app.py as one function. Since
@vercel/python 6.52.0 (July 2026) the preset hands Flask the *destination* of a vercel.json
rewrite as the request path. The old catch-all rewrite "/(.*)" -> "api/app" therefore turned
every page into Flask's "Not Found". These tests apply vercel.json's rewrites the way Vercel
does and request the result from the real app. They need Flask, so they skip without it.
"""
import json
import os
import re
import sys
import types
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
PAGES = ["/", "/static/js/app.js", "/static/css/style.css", "/api/tracker/today"]

try:
    import flask  # noqa: F401
    import flask_cors  # noqa: F401
    import dotenv  # noqa: F401
    HAVE_FLASK = True
except ImportError:
    HAVE_FLASK = False


def load_app():
    """Import api/app.py with a stand-in IBM SDK, so no credentials or network are needed."""
    if "ibm_watsonx_ai" not in sys.modules:
        sdk = types.ModuleType("ibm_watsonx_ai")
        sdk.APIClient = sdk.Credentials = object
        models = types.ModuleType("ibm_watsonx_ai.foundation_models")
        models.ModelInference = object
        metanames = types.ModuleType("ibm_watsonx_ai.metanames")
        metanames.GenTextParamsMetaNames = types.SimpleNamespace(
            MAX_NEW_TOKENS="max_new_tokens", MIN_NEW_TOKENS="min_new_tokens", TEMPERATURE="temperature",
            TOP_P="top_p", TOP_K="top_k", REPETITION_PENALTY="repetition_penalty")
        sys.modules.update({"ibm_watsonx_ai": sdk, "ibm_watsonx_ai.foundation_models": models,
                            "ibm_watsonx_ai.metanames": metanames})
    sys.path.insert(0, os.path.join(ROOT, "api"))
    import app
    return app.app


def rewrites():
    path = os.path.join(ROOT, "vercel.json")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return json.load(f).get("rewrites", [])


def path_seen_by_flask(page):
    """The path Flask receives for a page: the first matching rewrite's destination, else the page.

    Sources are matched as regular expressions, which covers patterns like "/(.*)" and
    "/api/(.*)". Named parameters such as ":path*" aren't supported, so they fail loudly.
    """
    for rule in rewrites():
        if ":" in rule["source"]:
            raise AssertionError(f"Add support for named parameters to this test: {rule['source']}")
        match = re.fullmatch(rule["source"], page)
        if match:
            dest = re.sub(r"\$(\d+)", lambda m: match.group(int(m.group(1))), rule["destination"])
            return "/" + dest.lstrip("/")
    return page


@unittest.skipUnless(HAVE_FLASK, "needs flask, flask-cors and python-dotenv (pip install -r requirements.txt)")
class VercelRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = load_app().test_client()

    def test_pages_reach_a_flask_route(self):
        for page in PAGES:
            with self.subTest(page=page):
                seen = path_seen_by_flask(page)
                response = self.client.get(seen)
                self.assertEqual(response.status_code, 200,
                                 f"{page} reaches Flask as {seen} and gets {response.status_code}")

    def test_home_page_loads_the_new_meal_breakdown(self):
        page = self.client.get(path_seen_by_flask("/")).get_data(as_text=True)
        self.assertIn("app.js", page)
        script = self.client.get(path_seen_by_flask("/static/js/app.js")).get_data(as_text=True)
        self.assertIn("function mealResultText", script)


if __name__ == "__main__":
    unittest.main()
