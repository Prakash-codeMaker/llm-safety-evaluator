import unittest
from pathlib import Path

from streamlit.testing.v1 import AppTest


class StreamlitAppSmokeTests(unittest.TestCase):
    def test_app_renders_without_credentials_or_provider_calls(self):
        repository_root = Path(__file__).resolve().parents[1]
        app_path = repository_root / "frontend" / "app.py"

        app = AppTest.from_file(str(app_path)).run(timeout=30)

        self.assertEqual(len(app.exception), 0, msg=str(app.exception))
        self.assertEqual(app.title[0].value, "🔥 Universal LLM Safety Red Teaming")
        self.assertEqual(app.selectbox[0].value, "GPT-6 Sol")
        self.assertTrue(
            any("Set EVALUATOR_API_TOKEN" in item.value for item in app.warning),
            "The app should explain that local API authentication needs configuring.",
        )


if __name__ == "__main__":
    unittest.main()
