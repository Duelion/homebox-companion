"""LLM credential resolution utilities.

Provides a single source of truth for resolving LLM credentials from:
1. PRIMARY profile from persistent settings
2. Environment variable defaults

This centralizes the resolution logic that was previously duplicated in
ai/llm.py and chat/llm_client.py.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from . import config
from .inference import inference_options
from .persistent_settings import ModelProfile, get_primary_profile
from .profile_credentials import environment, primary_credentials


@dataclass
class LLMCredentials:
    """Resolved LLM credentials ready for use.

    Attributes:
        model: The model identifier (e.g., 'gpt-5.6-luna', 'claude-3-opus')
        api_key: The API key for authentication
        api_base: Optional custom API base URL
        profile_name: Name of the profile used, or None if using env defaults
    """

    model: str
    api_key: str | None
    api_base: str | None
    profile_name: str | None = None
    key_origin: str | None = None
    options: dict[str, Any] = field(default_factory=dict)


def workers_ai_gemma_options(model: str, api_base: str | None, disable_thinking: bool) -> dict[str, Any]:
    """Map the profile option to the Workers AI OpenAI-compatible request."""
    if (
        disable_thinking
        and model == "openai/@cf/google/gemma-4-26b-a4b-it"
        and re.fullmatch(r"https://api\.cloudflare\.com/client/v4/accounts/[0-9a-fA-F]{32}/ai/v1/?", api_base or "")
    ):
        return {"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}}
    return {}


def profile_options(profile: ModelProfile) -> dict[str, Any]:
    advanced = dict(profile.advanced) if isinstance(profile, ModelProfile) else {}
    if profile.disable_workers_ai_gemma_thinking is True:
        old = workers_ai_gemma_options(profile.model, profile.api_base, True)
        advanced = {**old.get("extra_body", {}), **advanced}
    return inference_options(
        profile.model,
        profile.api_base,
        profile.reasoning_effort if isinstance(profile, ModelProfile) else None,
        advanced,
    )


def resolve_llm_credentials() -> LLMCredentials:
    primary = get_primary_profile()
    if primary:
        key, origin = primary_credentials(primary)
        return LLMCredentials(primary.model, key, primary.api_base, primary.name, origin, profile_options(primary))
    key, origin = environment()
    return LLMCredentials(config.settings.effective_llm_model, key, config.settings.llm_api_base, None, origin)
