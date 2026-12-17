"""Owner-selected cc-haha trial route. Never persist an API key or a private endpoint."""

import hashlib
import json
import os
import re
from pathlib import Path
import sys


def provider_failure(text):
    """A hard spending limit takes precedence over an HTTP overload status."""
    if re.search(r'(?i)insufficient_quota|quota exceeded|usage limit|balance is too low|'
                 r'用量上限|额度(?:已)?(?:耗尽|用尽)|余额不足', text):
        return 'quota'
    if re.search(r'(?i)unsupported model|model (?:is )?not (?:found|supported)|model_not_found', text):
        return 'unsupported'
    if re.search(r'(?i)\b(?:429|503|529)\b|temporarily overloaded|rate_limit_error', text):
        return 'transient'
    return 'unknown'


def native_failure(events):
    # A terminal output limit calls for a narrower work item, never an
    # automatic replay, quota wait or change of provider.
    errors = [e for e in events if e.get('type') == 'error']
    failure = provider_failure(' '.join(str(e.get(field, '')) for e in errors
                                        for field in ('code', 'message', 'errorStatus', 'errorMessage')))
    if failure == 'unknown' and errors and errors[-1].get('code') == 'max_output_tokens':
        return 'output-limit'
    return failure


def settings():
    """Optional local test preferences. An explicit environment takes precedence as a unit."""
    path = Path.home() / ".config/goal-loop/trials.json"
    if any(os.environ.get("GOAL_TRIAL_" + key) for key in ("MODEL", "PROVIDER", "REPORTED_MODEL", "PROFILE")):
        return {}
    if not path.exists():
        return {}
    data = json.loads(path.read_bytes())
    if (
        not isinstance(data, dict)
        or not {"model", "provider"} <= set(data) <= {"model", "provider", "reported", "fallback_429"}
        or any(not isinstance(v, str) or not v.strip() for v in data.values())
        or data.get("fallback_429") == data["model"]
    ):
        raise ValueError("invalid trial settings, use provider and model names only")
    return data


def model(default="MiniMax-M3.1-Flash"):
    return os.environ.get("GOAL_TRIAL_MODEL") or settings().get("model", default)


def worker(*, default="MiniMax-M3.1-Flash"):
    """Resolve a test worker at commission time, retaining legacy defaults without preferences."""
    selected = model(default)
    route = binding(selected)
    return dict(host="cc-haha", provider=route["provider"] if route else "minimax", model=selected)


def profile():
    return Path(os.environ.get("GOAL_TRIAL_PROFILE", Path.home() / ".claude")).resolve()


def selected_provider(registry, model, reference=None):
    matches = [p for p in registry["providers"] if model in p.get("models", {}).values()]
    if reference is not None:
        matches = [
            p for p in matches
            if any(isinstance(p.get(k), str) and reference.casefold() == p[k].casefold()
                   for k in ("id", "name", "presetId"))
        ]
    if len(matches) != 1:
        raise ValueError(f"expected one configured cc-haha provider for {model}, found {len(matches)}")
    return matches[0]


def binding(requested, root=None):
    """An optional, named profile binds the native selection and the exact wire response ID."""
    name = os.environ.get("GOAL_TRIAL_PROVIDER")
    reported = os.environ.get("GOAL_TRIAL_REPORTED_MODEL", requested)
    config = settings()
    if config and requested in (config["model"], config.get("fallback_429")):
        name = config["provider"]
        if requested == config["model"]:
            reported = config.get("reported", requested)
    if not name:
        if reported != requested:
            raise ValueError("a response alias needs a named trial provider")
        return None
    if not reported or (reported != requested and requested.partition("/")[2] != reported):
        raise ValueError("only the exact unprefixed model name may differ")
    registry = (root or profile()) / "cc-haha/providers.json"
    providers = json.loads(registry.read_bytes())["providers"]
    matches = [
        p for p in providers
        if name in (p.get("id"), p.get("name")) and requested in p.get("models", {}).values()
    ]
    if len(matches) != 1:
        raise ValueError("expected one configured trial provider for the requested model")
    provider = matches[0]
    return dict(
        provider=provider["id"],
        endpoint_sha256=hashlib.sha256(provider["baseUrl"].encode()).hexdigest(),
        model=requested,
        reported=reported,
    )


def canonical(reports, route):
    """Only map a single predeclared ID. Keep original response names in the receipt."""
    if not route or not reports:
        return reports
    if reports != [route["reported"]]:
        raise ValueError("unexpected model report on pinned route")
    return [route["model"]]


def desktop_defaults(requested=None, provider=None):
    """Resolve missing turn fields against the actual desktop profile, returning names only."""
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or profile())
    requested = model() if requested is None else requested
    route = binding(requested, root)
    if route:
        if provider is not None and provider != route["provider"]:
            raise ValueError("explicit provider conflicts with the default test model")
        provider = route["provider"]
    if provider is None:
        registry = json.loads((root / "cc-haha/providers.json").read_bytes())
        provider = selected_provider(registry, requested).get("id")
    if not all(isinstance(value, str) and value.strip() for value in (provider, requested)):
        raise ValueError("expected a provider and model for this turn")
    return dict(provider=provider, model=requested)


if __name__ == "__main__":
    request = json.load(sys.stdin)
    print(json.dumps(desktop_defaults(request.get("model"), request.get("provider"))))
