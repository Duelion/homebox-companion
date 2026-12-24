"""Local LiteLLM model metadata and validated per-deployment inference options."""

from typing import Any

import litellm
from litellm.litellm_core_utils.reasoning_effort_capability import resolve_supported_reasoning_efforts

from .profile_credentials import destination


def capabilities(model: str, base: str | None) -> dict[str, Any]:
    """Use the same metadata resolver as Router without creating a deployment or contacting the provider."""
    provider = destination(model, base).partition("|")[0]
    name = model.removeprefix("openai/")
    info = litellm.model_cost.get(model) or litellm.model_cost.get(name)
    levels = resolve_supported_reasoning_efforts(info or {}, deployment_is_mapped=bool(info))
    standard = {"verbosity", "temperature", "top_p", "seed", "frequency_penalty", "presence_penalty"}
    try:
        supported = set(litellm.get_supported_openai_params(model=model) or [])
    except Exception:
        supported = set()
    keys = standard.intersection(supported)
    if levels or "reasoning_effort" in supported:
        keys.add("reasoning_effort")
    if name.startswith("gpt-5"):
        keys.difference_update({"frequency_penalty", "presence_penalty"})
        if "nano" in name:
            keys.difference_update({"temperature", "top_p"})
    if provider == "openai" and base and not info:
        keys.update({"chat_template_kwargs", "top_k", "min_p", "repeat_penalty"})
    if provider == "anthropic" and "thinking" in supported:
        keys.add("thinking")
    return {"levels": list(levels or []), "parameters": sorted(keys), "known": bool(info)}
