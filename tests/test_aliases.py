"""The alias and fallback block of config/config.yaml (rendered from catalog/routing.json), and the cutover's
structural rules: no tier machinery, no bare canonical group but Claude's and the local server's, and the retired bare
names answering as paid/<model> for one release."""
import asyncio
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "catalog"))
sys.path.insert(0, str(ROOT / "tests"))
import sync  # noqa: E402
from test_routing import catalogue  # noqa: E402

try:  # in the image, not on a workstation
    from litellm import Router
except ImportError:  # pragma: no cover
    Router = None

RULES = sync.load_rules()
CONFIG = (ROOT / "config" / "config.yaml").read_text()
GENERATED = (ROOT / "config" / "models.generated.yaml").read_text()


def live_config():
    return "\n".join(line for line in CONFIG.splitlines() if not line.lstrip().startswith("#"))


def configured():
    """The alias map and fallbacks exactly as config/config.yaml's text holds them (JSON per line)."""
    block = CONFIG[CONFIG.index(sync.ROUTER_BEGIN):CONFIG.index(sync.ROUTER_END)].splitlines()[1:]
    alias, fallbacks, target = {}, [], None
    for line in block:
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        if text in ("model_group_alias:", "fallbacks:"):
            target = text
        elif target == "model_group_alias:":
            key, value = text.split(": ", 1)
            alias[json.loads(key)] = json.loads(value)
        else:
            fallbacks.append(json.loads(text[2:]))
    return alias, fallbacks


def generated():
    return json.loads(GENERATED[GENERATED.index("\n{"):])["model_list"]


class NoTiers(unittest.TestCase):
    def test_the_tier_machinery_is_gone(self):
        for name in ("tier_groups", "tier_cost_classes"):
            self.assertNotIn(name, RULES)
        for name in ("tier_chains", "validate_tiers", "tier_copies", "render_tier_block", "splice_tier_block", "TIER_ROUTES"):
            self.assertFalse(hasattr(sync, name), name)
        text = live_config() + GENERATED
        for word in ("tier-free", "tier-vibe", "tier-go-cheap", "tier-strong-open", "tier-review", "vibe-tier", "opencode-go-tier", "strong-open-tier"):
            self.assertNotIn(word, text, word)

    def test_the_wildcards_of_the_retired_account_groups_are_gone(self):
        names = re.findall(r"model_name: (\S+)", live_config())
        self.assertNotIn("vibe-study/*", names)
        self.assertNotIn("vibe-study-api/*", names)
        self.assertEqual(sorted(set(names)), ["local/*", "opencode-go/*", "vibe-api/*", "vibe/*"])
        self.assertEqual(names.count("vibe/*"), 2)
        self.assertEqual(names.count("vibe-api/*"), 2)


class Rendering(unittest.TestCase):
    def test_config_yaml_holds_exactly_what_routing_json_renders(self):
        self.assertIn(sync.render_router_block(RULES), CONFIG)
        self.assertEqual(sync.splice_router_block(CONFIG, RULES), CONFIG)

    def test_no_default_fallbacks_and_nothing_keyed_on_a_free_or_paid_group(self):
        self.assertNotIn("default_fallbacks", live_config())
        self.assertNotIn("default_fallbacks", GENERATED)
        _, fallbacks = configured()
        keyed = {key for entry in fallbacks for key in entry}
        # auto/<model> falls to paid/<model>; a Vibe plan group to the general API group of the same model.
        self.assertTrue(all(key.startswith(("auto/", "vibe/")) for key in keyed), keyed)
        for entry in fallbacks:
            for key, steps in entry.items():
                want = "paid/" if key.startswith("auto/") else "vibe-api/"
                self.assertTrue(all(step.startswith(want) for step in steps), (key, steps))

    def test_the_block_is_spliced_and_a_missing_marker_is_an_error(self):
        start, end = CONFIG.index(sync.ROUTER_BEGIN), CONFIG.index(sync.ROUTER_END) + len(sync.ROUTER_END)
        before, after = CONFIG[:start], CONFIG[end:]
        stale = before + sync.ROUTER_BEGIN + "\n  model_group_alias: {stale: stale}\n" + sync.ROUTER_END + after
        fresh = sync.splice_router_block(stale, RULES)
        self.assertNotIn("stale", fresh)
        self.assertTrue(fresh.startswith(before))
        self.assertTrue(fresh.endswith(after))
        self.assertEqual(fresh[len(before):len(fresh) - len(after)], sync.render_router_block(RULES))
        with self.assertRaises(RuntimeError):
            sync.splice_router_block("router_settings: {}", RULES)

    def test_render_aliases_rewrites_only_the_block(self):
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            found = re.search(r'^\s+("[^"]+"): ("[^"]+")$', CONFIG[CONFIG.index(sync.ROUTER_BEGIN):], re.M)  # whichever alias the block holds
            if found is None:
                self.skipTest("the block holds no alias")
            alias, target = found.groups()
            path.write_text(CONFIG.replace(f"{alias}: {target}", f'{alias}: "stale"'))
            (Path(tmp) / "models.generated.yaml").write_text(GENERATED)
            with mock.patch.object(sync, "CONFIG_PATH", str(path)):
                self.assertEqual(sync.main(["--render-aliases"]), 0)
            self.assertEqual(path.read_text(), CONFIG)


class BareNames(unittest.TestCase):
    def test_only_claude_and_the_local_server_keep_a_bare_group(self):
        bare = {(entry["model_name"], entry["model_info"]["route"]) for entry in generated() if "/" not in entry["model_name"]}
        for name, route in bare:
            self.assertTrue(route == "local" or (route == "anthropic" and name.startswith("claude")), (name, route))

    def test_the_plan_leaves_no_bare_group_for_the_other_routes(self):
        specs = sync.plan_groups(catalogue(
            ("vibe", "mistral-small-2603", "usable", {}), ("vibe-api", "mistral-small-2603", "usable", {}),
            ("opencode-go", "glm-5.3-flash", "usable", {}), ("vibe", "glm-5.3-flash", "usable", {}),
            ("anthropic", "claude-sonnet-5", "usable", {}), ("local", "qwen3:32b", "usable", {})), RULES)
        self.assertEqual({spec["name"] for spec in specs if "/" not in spec["name"]}, {"claude-sonnet-5", "qwen3:32b"})
        self.assertIn("paid/glm-5.3-flash", {spec["name"] for spec in specs})
        self.assertIn("vibe/glm-5.3-flash", {spec["name"] for spec in specs})

    def test_every_retired_bare_name_is_an_alias_of_its_paid_group_and_nothing_else_is_aliased_bare(self):
        alias, _ = configured()
        names = {entry["model_name"] for entry in generated()}
        bare = {key: value for key, value in alias.items() if "/" not in key}
        for key, value in bare.items():
            self.assertEqual(value, f"paid/{key}")
            self.assertIn(value, names)
            self.assertNotIn(key, names)
            self.assertFalse(key.startswith("claude"))
        self.assertEqual(bare, sync.bare_aliases(sorted(names)))
        # Every paid group has its retired bare name; the block says when it goes.
        self.assertEqual(set(bare), {name.split("/", 1)[1] for name in names if name.startswith("paid/")} - names)
        self.assertIn("DEPRECATED, delete this block one release after", CONFIG)

    def test_a_name_that_is_a_group_is_never_aliased(self):
        names = ["paid/qwen3:32b", "qwen3:32b", "paid/claude-x", "paid/glm-5", "free/glm-5"]
        self.assertEqual(sync.bare_aliases(names), {"glm-5": "paid/glm-5"})

    def test_a_retired_bare_name_reaches_the_paid_group_through_the_router(self):
        if Router is None:
            self.skipTest("LiteLLM is in the image only")
        alias, fallbacks = configured()
        bare = {key: value for key, value in alias.items() if "/" not in key}
        if not bare:
            self.skipTest("no retired bare name is left in the block")
        key, value = sorted(bare.items())[0]
        router = Router(model_list=[{"model_name": value, "litellm_params": {
            "model": "openai/mock", "api_key": "k", "mock_response": "paid"}}], model_group_alias=alias, fallbacks=fallbacks)
        reply = asyncio.run(router.acompletion(model=key, messages=[{"role": "user", "content": "hi"}]))
        self.assertEqual(reply.choices[0].message.content, "paid")


if __name__ == "__main__":
    unittest.main()
