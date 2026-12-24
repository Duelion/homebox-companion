"""Local LiteLLM model metadata and validated per-deployment inference options."""

import json
from typing import Any

import litellm
from litellm.litellm_core_utils.reasoning_effort_capability import resolve_supported_reasoning_efforts

from .profile_credentials import destination


def capabilities(model: str, base: str | None) -> dict[str, Any]:
    """Use the same metadata resolver as Router without creating a deployment or contacting the provider."""
    provider = destination(model, base).partition("|")[0]
    name = model.removeprefix("openai/").removeprefix("azure/")
    info = litellm.model_cost.get(model) or litellm.model_cost.get(name)
    # get_model_info merges provider aliases with their base catalog entry.
    # Avoid discovery for unmapped local models.
    if info and provider in {"azure", "openai"}:
        try:
            info = litellm.get_model_info(model)
        except Exception:
            pass
    levels = resolve_supported_reasoning_efforts(info or {}, deployment_is_mapped=bool(info))
    standard = {"verbosity", "temperature", "top_p", "seed", "frequency_penalty", "presence_penalty"}
    try:
        supported = set(litellm.get_supported_openai_params(model=model) or [])
    except Exception:
        supported = set()
    keys = standard.intersection(supported)
    if levels or (levels is None and "reasoning_effort" in supported):
        keys.add("reasoning_effort")
    if name.startswith("gpt-5"):
        keys.difference_update({"frequency_penalty", "presence_penalty"})
        if "nano" in name:
            keys.difference_update({"temperature", "top_p"})
    if provider == "openai" and base and (not info or model.startswith("openai/@cf/")):
        keys.update({"chat_template_kwargs", "top_k", "min_p", "repeat_penalty"})
    if provider == "anthropic" and "thinking" in supported:
        keys.add("thinking")
    return {
        "effort_known": levels is not None,
        "levels": list(levels or []),
        "parameters": sorted(keys),
        "known": bool(info),
    }


class OptionError(ValueError):
    """A safe validation error containing no user-supplied values."""


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise OptionError("Duplicate JSON key")
    return result


def parse_options(raw: str) -> dict[str, Any]:
    if len(raw) > 4096:
        raise OptionError("Advanced options exceed 4096 characters")
    try:
        result = json.loads(raw, object_pairs_hook=_unique)
    except json.JSONDecodeError, RecursionError:
        raise OptionError("Enter a valid JSON object") from None
    if not isinstance(result, dict):
        raise OptionError("Advanced options must be a JSON object")
    return result


RANGES = {
    "temperature": (0, 2),
    "top_p": (0, 1),
    "top_k": (1, 10000),
    "min_p": (0, 1),
    "seed": (0, 2147483647),
    "frequency_penalty": (-2, 2),
    "presence_penalty": (-2, 2),
    "repeat_penalty": (0.01, 10),
}
EXTRAS = {"top_k", "min_p", "repeat_penalty", "chat_template_kwargs"}


def inference_options(model: str, base: str | None, reasoning: str | None, advanced: dict[str, Any]) -> dict[str, Any]:
    if not reasoning and not advanced:
        return {}
    caps = capabilities(model, base)
    if reasoning and "reasoning_effort" not in advanced and reasoning not in caps["levels"]:
        raise OptionError("Choose an available reasoning effort")
    options: dict[str, Any] = {"reasoning_effort": reasoning} if reasoning else {}
    options.update(advanced)
    output: dict[str, Any] = {}
    for key, value in options.items():
        if key not in caps["parameters"]:
            raise OptionError("Unsupported or reserved parameter. Use Add parameter for supported options.")
        if key in RANGES:
            lo, hi = RANGES[key]
            if (
                type(value) not in (int, float)
                or not lo <= value <= hi
                or (key in ("top_k", "seed") and type(value) is not int)
            ):
                raise OptionError(f"{key} must be between {lo} and {hi}")
            if (
                key in {"temperature", "top_p"}
                and model.removeprefix("openai/").removeprefix("azure/").startswith("gpt-5")
                and options.get("reasoning_effort") != "none"
            ):
                raise OptionError(f"{key} requires reasoning effort none for this model")
        elif key == "verbosity":
            if value not in ("low", "medium", "high"):
                raise OptionError("Invalid verbosity")
        elif key == "reasoning_effort":
            if value not in (caps["levels"] or ["none", "minimal", "low", "medium", "high", "xhigh"]):
                raise OptionError("Unsupported reasoning_effort value")
        elif key == "chat_template_kwargs":
            if (
                not isinstance(value, dict)
                or set(value) != {"enable_thinking"}
                or type(value["enable_thinking"]) is not bool
            ):
                raise OptionError("chat_template_kwargs requires only a boolean enable_thinking")
            if "reasoning_effort" in options:
                raise OptionError("Choose either reasoning_effort or chat_template_kwargs")
        elif key == "thinking":
            if value != {"type": "disabled"} or "reasoning_effort" in options:
                raise OptionError("Only disabled thinking without reasoning_effort is supported")
        else:
            raise OptionError("Reserved parameter")
        if key in EXTRAS:
            output.setdefault("extra_body", {})[key] = value
        else:
            output[key] = value
    return output
