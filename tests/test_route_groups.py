"""The shared route groups: vibe/<model>, vibe-api/<model> and opencode-go/<model> (routing.json route_groups).

agent-kit docs/model-gateway/routes.md, sections 3 and 8: the Vibe plan accounts are reachable only as `vibe/<model>`
(vibe-study first, then vibe), the general Mistral API keys as `vibe-api/<model>` (vibe-study-api first, then vibe-api),
Go as `opencode-go/<model>`. A copy is the route's own budgeted deployment, so each account's cap is counted once.
"""
import asyncio
import copy
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "catalog"))
sys.path.insert(0, str(ROOT / "tests"))
import sync  # noqa: E402
from test_paid_groups import PAID_RULES, usable  # noqa: E402
from test_routing import catalogue  # noqa: E402

try:  # in the image, not on a workstation
    import litellm
    from litellm import Router
except ImportError:  # pragma: no cover
    litellm = Router = None

REAL = sync.load_rules()
RULES = dict(PAID_RULES, route_groups=REAL["route_groups"], families=REAL["families"])
PLAN_ACCOUNTS = ("vibe", "vibe-study")
API_ACCOUNTS = ("vibe-api", "vibe-study-api")

GENERATED_TEXT = (ROOT / "config" / "models.generated.yaml").read_text()
GENERATED = json.loads(GENERATED_TEXT[GENERATED_TEXT.index("\n{"):])["model_list"]
CONFIG = re.sub(r"(?m)^\s*#.*$", "", (ROOT / "config" / "config.yaml").read_text())


def plan(*models, rules=RULES):
    return sync.plan_groups(catalogue(*models), rules)


def group(specs, name):
    return sorted((spec["litellm_params"]["order"], spec["route"]) for spec in specs if spec["name"] == name)


FLASH = [("vibe-study", "deepseek-v4.1-flash-1017"), ("vibe", "deepseek-v4.1-flash-1017"), ("opencode-go", "deepseek-v4.1-flash"),
         ("vibe-study-api", "deepseek-v4.1-flash"), ("vibe-api", "deepseek-v4.1-flash")]


class PlannedGroups(unittest.TestCase):
    def test_each_group_lists_its_accounts_in_order_with_its_own_access_group(self):
        specs = plan(*[usable(route, model_id) for route, model_id in FLASH])
        self.assertEqual(group(specs, "vibe/deepseek-v4.1-flash"), [(1, "vibe-study"), (2, "vibe")])
        self.assertEqual(group(specs, "vibe-api/deepseek-v4.1-flash"), [(1, "vibe-study-api"), (2, "vibe-api")])
        self.assertEqual(group(specs, "opencode-go/deepseek-v4.1-flash"), [(1, "opencode-go")])
        for spec in specs:
            prefix = spec["name"].split("/", 1)[0]
            if prefix in REAL["route_groups"]:
                self.assertEqual(spec["model_info"]["access_groups"], [REAL["route_groups"][prefix]["access_group"]], spec["name"])
        self.assertEqual({tuple(s["model_info"]["access_groups"]) for s in specs if s["name"].startswith("vibe/")}, {("vibe-cli",)})
        self.assertEqual({tuple(s["model_info"]["access_groups"]) for s in specs if s["name"].startswith("vibe-api/")}, {("vibe-api",)})

    def test_a_copy_is_the_accounts_own_deployment_so_its_cap_is_counted_once(self):
        specs = plan(*[usable(route, model_id) for route, model_id in FLASH])
        by_id = {}
        for spec in specs:
            by_id.setdefault(spec["model_info"]["id"], []).append(spec)
        for spec in specs:
            if spec["name"].split("/", 1)[0] not in REAL["route_groups"]:
                continue
            self.assertTrue(spec["model_info"].get("account"), spec["name"])
            self.assertEqual(spec["model_info"]["account"], spec["route"])
            self.assertEqual(spec["litellm_params"]["max_budget"], 10)
            self.assertEqual(spec["litellm_params"]["cooldown_time"], 3600)
            self.assertEqual(spec["litellm_params"]["stream_timeout"], sync.PAID_STREAM_TIMEOUT)
            # the id is the deployment's own (shared with its paid/ copy), never "<prefix>/<id>"
            self.assertEqual(spec["model_info"]["id"], f"{spec['route']}:{spec['upstream_id']}")
            # this copy and, for Go and the API keys, its paid/ copy: one id (a plan account is in vibe/ alone)
            self.assertEqual(len(by_id[spec["model_info"]["id"]]), 1 if spec["route"] in ("vibe", "vibe-study") else 2)

    def test_backup_only_does_not_hide_an_api_key_from_vibe_api(self):
        # The shared group lists what its routes serve, whatever backup_only says.
        specs = plan(*[usable(route, model_id) for route, model_id in FLASH])
        self.assertNotIn("vibe-api", {s["route"] for s in specs if s["name"] == "deepseek-v4.1-flash"})
        self.assertIn((2, "vibe-api"), group(specs, "vibe-api/deepseek-v4.1-flash"))

    def test_the_mistral_non_chat_models_are_in_vibe_api_only(self):
        specs = plan(usable("vibe-api", "mistral-small-2603"), usable("vibe-study-api", "mistral-small-2603"),
                     ("vibe-api", "mistral-embed", "not-chat", {"modality": "embedding"}),
                     ("vibe-study-api", "mistral-embed", "not-chat", {"modality": "embedding"}),
                     ("vibe-api", "mistral-ocr-4", "not-chat", {"modality": "ocr"}))
        self.assertEqual(group(specs, "vibe-api/mistral-embed"), [(1, "vibe-study-api"), (2, "vibe-api")])
        self.assertEqual(group(specs, "vibe-api/mistral-ocr-4"), [(2, "vibe-api")])
        self.assertFalse([s for s in specs if s["name"].startswith(("vibe/", "paid/")) and "embed" in s["name"]])

    def test_an_opencode_go_free_id_is_in_no_group_at_all(self):
        specs = plan(("opencode-go", "beam-free", "usable", {"free": True}), usable("opencode-go", "glm-5.3-flash"),
                     ("openrouter", "beam-free", "usable", {"free": True}))
        self.assertEqual({s["route"] for s in specs if s["name"] == "free/beam"}, {"openrouter"})
        self.assertFalse([s for s in specs if s["model_info"]["id"].endswith("beam-free") and s["route"] == "opencode-go"])
        self.assertEqual(group(specs, "opencode-go/glm-5.3-flash"), [(1, "opencode-go")])

    def test_claude_is_in_no_route_group(self):
        specs = plan(usable("anthropic", "claude-sonnet-4-5-20250929"), usable("vibe", "mistral-large-2411"))
        self.assertFalse([s for s in specs if s["model_info"]["canonical"].startswith("claude") and s["name"].split("/", 1)[0] in REAL["route_groups"]])

    def test_family_aliases_exist_for_each_group(self):
        specs = plan(*[usable(route, model_id) for route, model_id in FLASH])
        names = [spec["name"] for spec in specs]
        aliases = sync.family_aliases(names, RULES)
        self.assertEqual(aliases["vibe/deepseek-flash"], "vibe/deepseek-v4.1-flash")
        self.assertEqual(aliases["vibe-api/deepseek-flash"], "vibe-api/deepseek-v4.1-flash")
        self.assertEqual(aliases["opencode-go/deepseek-flash"], "opencode-go/deepseek-v4.1-flash")
        self.assertEqual(aliases["paid/deepseek-flash"], "paid/deepseek-v4.1-flash")

    def test_the_rules_are_checked(self):
        for bad, message in (
            ({"vibe": {"routes": ["vibe-study", "vibe"]}}, "access_group"),
            ({"paid": {"routes": ["vibe"], "access_group": "x"}}, "reserved"),
            ({"vibe": {"routes": ["openrouter"], "access_group": "x"}}, "not a paid route"),
            ({"vibe": {"routes": ["vibe"], "access_group": "x"}, "other": {"routes": ["vibe"], "access_group": "y"}}, "two route groups"),
        ):
            with self.assertRaisesRegex(RuntimeError, message):
                sync.route_groups(dict(RULES, route_groups=bad))

    def test_the_sync_refuses_a_bad_copy_in_a_route_group(self):
        specs = plan(*[usable(route, model_id) for route, model_id in FLASH])
        good = next(s for s in specs if s["name"] == "vibe/deepseek-v4.1-flash")
        for mutate, message in (
            (lambda s: s.update(route="opencode-go"), "not one of the group's routes"),
            (lambda s: s["litellm_params"].pop("max_budget"), "not budgeted"),
            (lambda s: s["model_info"].update(access_groups=["canonical"]), "access groups"),
        ):
            bad = copy.deepcopy(good)
            mutate(bad)
            with self.assertRaisesRegex(RuntimeError, message):
                sync.assert_route_groups(specs + [bad], RULES)


class GeneratedFile(unittest.TestCase):
    """The checked-in config/models.generated.yaml, as the proxy loads it."""

    def names(self, prefix):
        return {e["model_name"] for e in GENERATED if e["model_name"].startswith(prefix)}

    def test_the_new_groups_hold_the_expected_accounts(self):
        for prefix, routes in (("vibe/", ["vibe-study", "vibe"]), ("vibe-api/", ["vibe-study-api", "vibe-api"]), ("opencode-go/", ["opencode-go"])):
            names = self.names(prefix)
            self.assertTrue(names, prefix)
            for name in names:
                held = [(e["litellm_params"]["order"], e["model_info"]["route"]) for e in GENERATED if e["model_name"] == name]
                self.assertTrue({route for _, route in held} <= set(routes), name)
                self.assertEqual([order for order, _ in sorted(held)], list(range(1, len(held) + 1)), name)
                self.assertEqual([route for _, route in sorted(held)], [r for r in routes if r in {x for _, x in held}], name)
        # the plan accounts are deployed in vibe/ and nowhere else, and every Mistral API model has its vibe-api/ group
        self.assertTrue(self.names("vibe/"))
        self.assertTrue({"vibe-api/mistral-embed", "vibe-api/codestral-embed"} <= self.names("vibe-api/"))

    def test_no_plan_or_go_account_is_in_any_free_group(self):
        accounts = {"vibe", "vibe-study", "opencode-go"}
        for e in GENERATED:
            if e["model_name"].startswith(("free/", "auto/", "free-router/")):
                self.assertNotIn(e["model_info"]["route"], accounts, e["model_info"]["id"])
                self.assertNotIn("account", e["model_info"], e["model_info"]["id"])
                self.assertNotIn("max_budget", e["litellm_params"], e["model_info"]["id"])
        # and no API key, which is a paid account too
        self.assertFalse([e for e in GENERATED if e["model_name"].startswith("free/") and e["model_info"]["route"] in API_ACCOUNTS])
        self.assertFalse([e for e in GENERATED if e["model_info"]["id"].startswith("free/opencode-go/")])

    def test_the_free_groups_keep_their_other_providers_and_never_a_go_copy(self):
        # Which models are free changes with the catalogue, so the rule is checked on every free group.
        groups = {}
        for e in GENERATED:
            if e["model_name"].startswith("free/"):
                groups.setdefault(e["model_name"], set()).add(e["model_info"]["route"])
        self.assertTrue(groups)
        for name, routes in groups.items():
            self.assertNotIn("opencode-go", routes, name)

    # Where a plan, Go or API-key deployment may sit (the standing structural rule of the cutover): a plan account only
    # under vibe/ (the Vibe CLI's access group), Go under opencode-go/ and paid/, the API keys under vibe-api/ and paid/.
    # Never bare, never a tier group, never auto/ or free/ (auto/ and free/ copy free deployments only).
    ALLOWED = {
        "vibe": {"vibe"},
        "vibe-study": {"vibe"},
        "opencode-go": {"opencode-go", "paid"},
        "vibe-api": {"vibe-api", "paid"},
        "vibe-study-api": {"vibe-api", "paid"},
    }

    @staticmethod
    def prefix(name):
        return name.split("/", 1)[0] if "/" in name else ""

    def test_every_deployment_of_an_account_sits_only_in_the_groups_its_route_allows(self):
        for e in GENERATED:
            route = e["model_info"]["route"]
            if route in self.ALLOWED:
                self.assertIn(self.prefix(e["model_name"]), self.ALLOWED[route], f"{route}: {e['model_name']}")

    def test_a_plan_account_is_in_no_group_open_to_other_keys(self):
        # vibe/ is the Vibe CLI's access group alone; no plan deployment carries the groups of auto/, free or the API keys.
        for e in GENERATED:
            if e["model_info"]["route"] in PLAN_ACCOUNTS and self.prefix(e["model_name"]) == "vibe":
                self.assertEqual(e["model_info"]["access_groups"], ["vibe-cli"], e["model_info"]["id"])
            if e["model_info"]["route"] in PLAN_ACCOUNTS:
                self.assertFalse({"free", "public-repo", "vibe-api", "opencode-go"} & set(e["model_info"]["access_groups"]), e["model_info"]["id"])

    def test_the_two_vibe_groups_are_the_only_paths_for_their_accounts_in_the_new_layout(self):
        for e in GENERATED:
            if self.prefix(e["model_name"]) == "vibe-api":
                self.assertEqual(e["model_info"]["access_groups"], ["vibe-api"])
                self.assertIn(e["model_info"]["route"], API_ACCOUNTS)
            if self.prefix(e["model_name"]) == "opencode-go":
                self.assertEqual(e["model_info"]["access_groups"], ["opencode-go"])
                self.assertEqual(e["model_info"]["route"], "opencode-go")

    def test_the_caps_are_unchanged_and_counted_per_account(self):
        caps = {name: (a["max_budget"], sync.window_duration(a["window"])) for name, a in REAL["accounts"].items()}
        for e in GENERATED:
            if self.prefix(e["model_name"]) in REAL["route_groups"]:
                account = e["model_info"]["account"]
                self.assertEqual((e["litellm_params"]["max_budget"], e["litellm_params"]["budget_duration"]), caps[account], e["model_info"]["id"])

    def test_the_family_aliases_of_the_new_groups_are_in_the_config(self):
        """Derived from the generated groups, so a provider adding or dropping a model never breaks it."""
        names = {e["model_name"] for e in GENERATED}
        expected = {alias: target for alias, target in sync.family_aliases(names, REAL).items()
                    if alias.split("/", 1)[0] in REAL["route_groups"]}
        self.assertTrue(expected, "no route-group family alias derived from the generated file")
        for alias, target in expected.items():
            self.assertRegex(CONFIG, rf'"{re.escape(alias)}": "{re.escape(target)}"')
        rendered = re.findall(r'^\s+"((?:vibe|vibe-api|opencode-go)/[^"]+)": "([^"]+)"$', CONFIG, re.M)
        self.assertEqual(dict(rendered), expected)
        for target in expected.values():
            self.assertIn(target, names, target)
        for prefix in REAL["route_groups"]:
            for family in (f for f in REAL["families"] if not f.startswith("_")):
                name = f"{prefix}/{family}"
                # a family name is either an alias in the config or a group itself (a versionless name needs no alias)
                if any(re.match(REAL["families"][family], n[len(prefix) + 1:]) for n in names if n.startswith(prefix + "/")):
                    self.assertTrue(name in expected or name in names, name)


def wildcards(prefix):
    """The deployments config.yaml declares for one wildcard name: (credential, order, account)."""
    out = []
    for match in re.finditer(rf"^ {{2}}- model_name: {re.escape(prefix)}/\*\n {{4}}litellm_params: \{{ model: (\S+), litellm_credential_name: ([^\s,]+), order: (\d+) \}}\n"
                             r" {4}model_info: \{ account: ([^\s,]+),", CONFIG, re.M):
        out.append((match.group(2), int(match.group(3)), match.group(4)))
    return out


@unittest.skipIf(Router is None, "litellm is not importable here; it is in the image (run the suite there)")
class RouterIntegration(unittest.TestCase):
    """A real LiteLLM Router over the generated groups and the config's wildcards, the upstream mocked."""

    def setUp(self):
        for name in ("callbacks", "success_callback", "failure_callback", "_async_success_callback", "_async_failure_callback",
                     "input_callback", "service_callback"):
            setattr(litellm, name, [])

    def deployments(self, model, limited=()):
        """Every generated deployment of the model's route groups and its bare, paid and free groups."""
        model_list = []
        for e in GENERATED:
            if e["model_info"].get("canonical") != model and e["model_name"] != model:
                continue
            route = e["model_info"]["route"]
            fails = route in limited
            model_list.append({"model_name": e["model_name"], "model_info": {"id": f"{e['model_name']}|{e['model_info']['id']}"},
                               "litellm_params": {"model": "openai/mock", "api_key": "k", "order": e["litellm_params"]["order"],
                                                  "mock_response": "litellm.RateLimitError" if fails else route}})
        return model_list

    def ask(self, router, name):
        reply = asyncio.run(router.acompletion(model=name, messages=[{"role": "user", "content": "hi"}]))
        return reply.choices[0].message.content

    def router(self, model, limited=()):
        return Router(model_list=self.deployments(model, limited), num_retries=0, allowed_fails=0)

    MODEL = "mistral-small"

    def test_vibe_serves_vibe_study_first_then_vibe_and_never_an_api_key(self):
        name = f"vibe/{self.MODEL}"
        self.assertEqual(self.ask(self.router(self.MODEL), name), "vibe-study")
        self.assertEqual(self.ask(self.router(self.MODEL, {"vibe-study"}), name), "vibe")
        # both plan accounts spent: the call fails, and no API key, Go, bare or paid copy answers it
        with self.assertRaises(Exception):
            self.ask(self.router(self.MODEL, {"vibe-study", "vibe"}), name)

    def test_vibe_api_serves_only_the_two_api_keys_in_order(self):
        name = f"vibe-api/{self.MODEL}"
        self.assertEqual(self.ask(self.router(self.MODEL), name), "vibe-study-api")
        self.assertEqual(self.ask(self.router(self.MODEL, {"vibe-study-api"}), name), "vibe-api")
        with self.assertRaises(Exception):
            self.ask(self.router(self.MODEL, {"vibe-study-api", "vibe-api"}), name)

    def test_a_vibe_api_embedding_model_is_served_by_the_two_keys_only(self):
        self.assertEqual(sorted(d["litellm_params"]["order"] for d in self.deployments("mistral-embed") if d["model_name"] == "vibe-api/mistral-embed"), [1, 2])
        self.assertEqual({d["model_name"] for d in self.deployments("mistral-embed")}, {"vibe-api/mistral-embed"})

    def test_opencode_go_serves_only_the_go_account(self):
        model = "glm-5.3-flash"
        self.assertEqual(self.ask(self.router(model), f"opencode-go/{model}"), "opencode-go")
        with self.assertRaises(Exception):
            self.ask(self.router(model, {"opencode-go"}), f"opencode-go/{model}")

    def wildcard_router(self, prefix, limited=()):
        model_list = []
        for credential, order, account in wildcards(prefix):
            model_list.append({"model_name": f"{prefix}/*", "model_info": {"id": f"wild:{credential}"},
                               "litellm_params": {"model": "openai/*", "api_key": "k", "api_base": "http://127.0.0.1:9", "order": order,
                                                  "mock_response": "litellm.RateLimitError" if credential in limited else credential}})
        return Router(model_list=model_list, num_retries=0, allowed_fails=0)

    def test_the_pinned_litellm_honours_order_across_two_deployments_of_one_wildcard(self):
        for prefix, first, second in (("vibe", "vibe-study", "vibe"), ("vibe-api", "vibe-study-api", "vibe-api")):
            self.assertEqual([(c, o) for c, o, _ in wildcards(prefix)], [(first, 1), (second, 2)])
            # many calls, so a shuffle across both deployments would show: the first account answers every one
            answers = {self.ask(self.wildcard_router(prefix), f"{prefix}/brand-new-model") for _ in range(6)}
            self.assertEqual(answers, {first})
            self.assertEqual(self.ask(self.wildcard_router(prefix, {first}), f"{prefix}/brand-new-model"), second)
            with self.assertRaises(Exception):
                self.ask(self.wildcard_router(prefix, {first, second}), f"{prefix}/brand-new-model")


if __name__ == "__main__":
    unittest.main()
