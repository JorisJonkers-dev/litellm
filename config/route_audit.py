"""Detects a plan account reached by a key that is not its harness's, as a Prometheus series.

The Vibe plan accounts (`vibe`, `vibe-study`) are for the Vibe CLI alone, and OpenCode Go's account
(`opencode-go`) is for OpenCode. The route groups keep other keys out (`vibe/` is access group
`vibe-cli`, `opencode-go/` is `opencode-go`), but a key held in a secret store any local process can
read cannot be stopped from being used by another harness. So this callback checks every served
request after the fact and counts the ones that should not have got there:

  litellm_scope_violation_total{group_prefix, account, key_alias_class}

  account          the plan account that served the request (`vibe`, `vibe-study`, `opencode-go`)
  group_prefix     the requested group's prefix (`vibe`, `paid`, `tier`, ...), `canonical` for a bare
                   name, `other` for a prefix outside the known set: bounded, so a client cannot mint a series
  key_alias_class  what the calling key is marked as, from how setup mints keys: a team per route
                   (`team_alias` = the agent id) and a key `key_alias` of `<agent>@<host>`. The class is
                   the team alias, else the alias's `<agent>`, when it is a known agent id; `other` for
                   an unknown one and `none` for a key with neither (the master key, a UI key).

A request is fine when the key is marked as the account's harness: Vibe CLI for the plan accounts,
OpenCode for `opencode-go` (agent ids below). Metadata only: never a prompt, a response, a key value
or a host name. A series that exists is a misconfigured team or a key in the wrong hands.
"""

from __future__ import annotations

import json
import os
from typing import Any

from litellm.integrations.custom_logger import CustomLogger
from prometheus_client import Counter

METRIC = "litellm_scope_violation"
LABELS = ("group_prefix", "account", "key_alias_class")

# Agent ids a key can be marked with (agent-kit registry/estate-tooling.yaml routes; `<agent>@<host>`).
VIBE_CLI = frozenset({"vibe-cli", "vibe", "vibe-study"})  # the last two are the keys minted before `vibe-cli`
OPENCODE = frozenset({"opencode", "auto", "opencode-go", "paid"})  # auto and paid end at Go; opencode-go and paid are the older keys
KNOWN_AGENTS = VIBE_CLI | OPENCODE | frozenset({
    "free", "openrouter", "local", "hermes", "anthropic", "public", "vibe-api",
    "tier-vibe", "tier-go-cheap", "tier-review", "tier-strong-open", "tier-free",
})
# The account each audited route is, and the markings that allow it.
SCOPES = {"vibe": VIBE_CLI, "vibe-study": VIBE_CLI, "opencode-go": OPENCODE}

HERE = os.path.dirname(os.path.abspath(__file__))
_EXTRA_PREFIXES = frozenset({"paid", "auto", "free", "vibe-tier", "opencode-go-tier", "vibe-study", "vibe-study-api",
                             "opencode-go-free", "google-free", "openrouter", "local", "anthropic", "public"})


def _route_group_prefixes() -> frozenset:
    for base in (os.path.join(HERE, "catalog"), os.path.join(HERE, "..", "catalog")):
        try:
            with open(os.path.join(base, "routing.json")) as handle:
                return frozenset(k for k in (json.load(handle).get("route_groups") or {}) if not k.startswith("_"))
        except (OSError, ValueError):
            continue
    return frozenset({"vibe", "vibe-api", "opencode-go"})


PREFIXES = _route_group_prefixes() | _EXTRA_PREFIXES


def group_prefix(requested: Any) -> str:
    """A bounded label for the group the caller asked for."""
    if not isinstance(requested, str) or not requested:
        return "other"
    if requested.startswith("tier-"):
        return "tier"
    if "/" not in requested:
        return "canonical"
    prefix = requested.split("/", 1)[0]
    return prefix if prefix in PREFIXES else "other"


def key_marks(metadata: dict) -> list:
    """The agent ids a key is marked with: its team alias, then the `<agent>` of its `<agent>@<host>` alias."""
    marks = []
    team = metadata.get("user_api_key_team_alias")
    if isinstance(team, str) and team:
        marks.append(team)
    alias = metadata.get("user_api_key_alias")
    if isinstance(alias, str) and alias:
        marks.append(alias.split("@", 1)[0])
    return marks


def key_alias_class(marks: list) -> str:
    """A bounded label for the calling key."""
    if not marks:
        return "none"
    return next((mark for mark in marks if mark in KNOWN_AGENTS), "other")


def account_of(kwargs: dict) -> Any:
    params = kwargs.get("litellm_params") or {}
    metadata = params.get("metadata") or {}
    info = params.get("model_info") or metadata.get("model_info") or {}
    account = info.get("account")
    if not account:
        account = ((kwargs.get("standard_logging_object") or {}).get("model_info") or {}).get("account")
    return account


def violation(kwargs: dict) -> dict | None:
    """The labels of a request that reached a plan account through the wrong key, else None."""
    account = account_of(kwargs)
    allowed = SCOPES.get(account) if isinstance(account, str) else None
    if allowed is None:
        return None
    metadata = (kwargs.get("litellm_params") or {}).get("metadata") or {}
    marks = key_marks(metadata)
    if any(mark in allowed for mark in marks):
        return None
    requested = metadata.get("original_model_group") or metadata.get("model_group") or kwargs.get("model")
    return {"group_prefix": group_prefix(requested), "account": account, "key_alias_class": key_alias_class(marks)}


# One series for the process: a second instance of the callback must not register it again.
VIOLATIONS = Counter(METRIC, "Requests that reached a plan account through a key not marked for its harness", LABELS)


class RouteAudit(CustomLogger):

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        try:
            labels = violation(kwargs)
            if labels:
                VIOLATIONS.labels(**labels).inc()
        except Exception:  # noqa: BLE001  # an audit must never fail or slow a request
            pass


route_audit = RouteAudit()
