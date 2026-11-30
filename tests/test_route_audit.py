"""The route audit: a plan account reached by a key not marked for its harness is counted; a real Router, the upstream mocked."""
import asyncio
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "config"))

try:  # in the image, not on a workstation
    from litellm import Router
    import route_audit as ra
    from prometheus_client import REGISTRY
except ImportError:  # pragma: no cover
    Router = None

MESSAGES = [{"role": "user", "content": "a prompt that must never reach a label"}]


def count(**want):
    total = 0.0
    for metric in REGISTRY.collect():
        for sample in metric.samples:
            if sample.name == ra.METRIC + "_total" and all(sample.labels.get(k) == v for k, v in want.items()):
                total += sample.value
    return total


def series():
    return [dict(s.labels) for m in REGISTRY.collect() for s in m.samples if s.name == ra.METRIC + "_total"]


@unittest.skipIf(Router is None, "litellm is only in the image")
class Violations(unittest.TestCase):

    def ask(self, group, account, alias=None, team=None, mock="ok", model_id=None):
        import litellm
        saved = litellm.callbacks
        litellm.callbacks = [ra.route_audit]
        self.addCleanup(setattr, litellm, "callbacks", saved)
        router = Router(model_list=[{"model_name": group, "model_info": {"id": model_id or f"{group}:{account}", "account": account},
                                     "litellm_params": {"model": "openai/mock", "api_key": "k", "mock_response": mock}}], num_retries=0)
        meta = {k: v for k, v in (("user_api_key_alias", alias), ("user_api_key_team_alias", team)) if v}

        async def run():
            reply = await router.acompletion(model=group, messages=MESSAGES, metadata=meta)
            await asyncio.sleep(0.3)  # the success callbacks run as tasks after the reply
            return reply
        return asyncio.run(run())

    def test_the_vibe_cli_reaches_both_plans_without_a_count(self):
        before = count()
        for account in ("vibe", "vibe-study"):
            self.ask("vibe/m", account, alias="vibe-cli@host", team="vibe-cli")
        self.ask("vibe/m", "vibe", alias="vibe-cli@host")   # the alias alone marks it
        self.ask("vibe/m", "vibe", team="vibe-cli")         # so does the team alone
        self.assertEqual(count(), before)

    def test_the_retired_vibe_keys_are_no_longer_allowed(self):
        # Only `vibe-cli` marks the Vibe CLI: the keys minted as vibe and vibe-study before it are retired, so they count.
        for alias in ("vibe@host", "vibe-study@host"):
            before = count(group_prefix="vibe", account="vibe", key_alias_class="other")
            self.ask("vibe/m", "vibe", alias=alias)
            self.assertEqual(count(group_prefix="vibe", account="vibe", key_alias_class="other"), before + 1, alias)
        self.assertEqual(ra.VIBE_CLI, frozenset({"vibe-cli"}))

    def test_another_harness_on_a_plan_account_is_counted(self):
        before = count(group_prefix="vibe", account="vibe-study", key_alias_class="opencode")
        self.ask("vibe/m", "vibe-study", alias="opencode@host", team="opencode")
        self.assertEqual(count(group_prefix="vibe", account="vibe-study", key_alias_class="opencode"), before + 1)

    def test_a_plan_reached_through_a_neutral_name_is_counted_by_its_group_prefix(self):
        b = count(group_prefix="canonical", account="vibe", key_alias_class="local")
        self.ask("mistral-small", "vibe", alias="local@host")
        self.assertEqual(count(group_prefix="canonical", account="vibe", key_alias_class="local"), b + 1)
        b = count(group_prefix="canonical", account="vibe", key_alias_class="none")
        self.ask("tier-vibe", "vibe")  # a key with neither alias nor team (the master key); the tier names are no prefix now
        self.assertEqual(count(group_prefix="canonical", account="vibe", key_alias_class="none"), b + 1)

    def test_opencode_go_is_for_opencode(self):
        before = count(account="opencode-go")
        for alias in ("opencode@host", "auto@host"):
            self.ask("opencode-go/m", "opencode-go", alias=alias)
        self.assertEqual(count(account="opencode-go"), before)
        # The keys minted before the cutover (opencode-go, paid) are retired: only `opencode` and `auto` are allowed.
        for alias in ("opencode-go@host", "paid@host"):
            b = count(group_prefix="opencode-go", account="opencode-go", key_alias_class="other")
            self.ask("opencode-go/m", "opencode-go", alias=alias)
            self.assertEqual(count(group_prefix="opencode-go", account="opencode-go", key_alias_class="other"), b + 1, alias)
        self.assertEqual(ra.OPENCODE, frozenset({"opencode", "auto"}))
        b = count(group_prefix="opencode-go", account="opencode-go", key_alias_class="vibe-cli")
        self.ask("opencode-go/m", "opencode-go", alias="vibe-cli@host", team="vibe-cli")
        self.assertEqual(count(group_prefix="opencode-go", account="opencode-go", key_alias_class="vibe-cli"), b + 1)

    def test_other_accounts_are_not_audited(self):
        before = count()
        self.ask("vibe-api/m", "vibe-api", alias="hermes@host")
        self.ask("free/m", "openrouter", alias="free@host")
        self.assertEqual(count(), before)

    def test_an_unknown_key_and_group_collapse_to_bounded_labels(self):
        self.ask("surprise-123/m", "vibe", alias="someone-else@host", team="a-team")
        self.assertEqual(count(group_prefix="other", account="vibe", key_alias_class="other"), 1)
        for labels in series():
            self.assertEqual(set(labels), set(ra.LABELS))
            self.assertNotIn("someone-else", "".join(labels.values()))
            self.assertNotIn("host", "".join(labels.values()))

    def test_a_failed_request_is_not_a_served_one(self):
        before = count()
        with self.assertRaises(Exception):
            self.ask("vibe/m", "vibe", alias="opencode@host", mock="litellm.RateLimitError")
        self.assertEqual(count(), before)

    def test_a_broken_counter_never_fails_the_request(self):
        class Boom:
            def labels(self, **_):
                raise RuntimeError("registry gone")
        saved, ra.VIOLATIONS = ra.VIOLATIONS, Boom()
        self.addCleanup(setattr, ra, "VIOLATIONS", saved)
        reply = self.ask("vibe/m", "vibe", alias="opencode@host")
        self.assertEqual(reply.choices[0].message.content, "ok")

    def test_malformed_logging_payloads_never_raise(self):
        for kwargs in ({}, {"litellm_params": None}, {"litellm_params": {"metadata": None, "model_info": None}},
                       {"litellm_params": {"model_info": {"account": ["vibe"]}}},
                       {"litellm_params": {"model_info": {"account": "vibe"}, "metadata": {"user_api_key_alias": 5, "user_api_key_team_alias": []}}}):
            asyncio.run(ra.route_audit.async_log_success_event(kwargs, None, 0, 0))
        self.assertEqual(ra.key_alias_class([]), "none")

    def test_the_prompt_is_in_no_label(self):
        self.ask("vibe/m", "vibe", alias="opencode@host")
        self.assertFalse(any("prompt" in value for labels in series() for value in labels.values()))


class Rules(unittest.TestCase):
    @unittest.skipIf(Router is None, "litellm is only in the image")
    def test_the_audited_accounts_are_the_plan_and_go_accounts_of_the_catalogue(self):
        import json
        accounts = json.loads((ROOT / "catalog" / "routing.json").read_text())["accounts"]
        self.assertTrue(set(ra.SCOPES) <= set(accounts))
        self.assertEqual(set(ra.SCOPES), {"vibe", "vibe-study", "opencode-go"})
        groups = json.loads((ROOT / "catalog" / "routing.json").read_text())["route_groups"]
        self.assertTrue({k for k in groups if not k.startswith("_")} <= ra.PREFIXES)


if __name__ == "__main__":
    unittest.main()
