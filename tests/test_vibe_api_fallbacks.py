"""The Vibe plan groups fall back to the general Mistral API groups, last (catalog/sync.py vibe_api_fallbacks)."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "catalog"))
import sync  # noqa: E402

CONFIG = (pathlib.Path(__file__).resolve().parent.parent / "config" / "config.yaml").read_text()


class VibeApiFallbacks(unittest.TestCase):
    def test_a_plan_model_the_api_serves_falls_back_to_it(self):
        names = ["vibe/glm-5.3", "vibe-api/glm-5.3", "vibe/mistral-vibe-cli-with-tools", "vibe-api/codestral"]
        self.assertEqual(sync.vibe_api_fallbacks(names, {}), [{"vibe/glm-5.3": ["vibe-api/glm-5.3"]}])

    def test_a_family_alias_falls_back_to_the_api_copy_of_its_target(self):
        names = ["vibe/glm-5.3-flash", "vibe-api/glm-5.3-flash"]
        aliases = {"vibe/glm-flash": "vibe/glm-5.3-flash", "free/glm-flash": "free/glm-5.3-flash"}
        self.assertEqual(sync.vibe_api_fallbacks(names, aliases)[-1], {"vibe/glm-flash": ["vibe-api/glm-5.3-flash"]})

    def test_no_free_or_api_group_gains_a_step(self):
        names = ["free/glm-5.3", "vibe-api/glm-5.3", "paid/glm-5.3"]
        self.assertEqual(sync.vibe_api_fallbacks(names, {}), [])

    def test_the_config_holds_them(self):
        self.assertIn('{"vibe/glm-5.3": ["vibe-api/glm-5.3"]}', CONFIG)


if __name__ == "__main__":
    unittest.main()
