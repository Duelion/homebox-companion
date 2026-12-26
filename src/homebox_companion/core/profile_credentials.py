"""Profile credentials are scoped to a provider and a canonical API root."""

import os
import re
from urllib.parse import urlsplit

from . import config
from .persistent_settings import UNVERIFIED_ORIGIN, ModelProfile

KEYLESS = "hbc-no-api-key"


def literal(value: str | None) -> None:
    if value and (
        value != value.strip()
        or re.search(r"(?i)(os\.environ[./\[]|os\.getenv|oidc/|secret://|env://|\$\{|[\x00-\x1f])", value)
    ):
        raise ValueError("Use literal profile values only")


class QueryInApiBase(ValueError):
    """A query is not part of the API root and may contain private data."""


def endpoint(base: str) -> str:
    if "?" in base:
        raise QueryInApiBase("Use the API root without a query string. Request paths are appended to this URL.")
    literal(base)
    if any(c in base for c in "\\#%") or any(c.isspace() for c in base):
        raise ValueError("Invalid API base")
    url = urlsplit(base)
    if (
        url.scheme not in {"http", "https"}
        or not url.hostname
        or url.username is not None
        or url.port == 0
        or url.netloc.endswith(":")
        or any(part in {".", ".."} for part in url.path.split("/"))
    ):
        raise ValueError("Invalid API base")
    host = url.hostname
    if ":" in host:
        host = f"[{host}]"
    port = url.port or (443 if url.scheme == "https" else 80)
    return f"{url.scheme}://{host}:{port}{url.path.removesuffix('/')}"


def destination(model: str, base: str | None) -> str:
    literal(model)
    if not model or "://" in model or "\\" in model or ".." in model.split("/") or any(c in model for c in "?#%"):
        raise ValueError("Invalid provider model")
    import litellm

    try:
        provider = litellm.get_llm_provider(model=model)[1]
    except Exception:
        provider = "unknown:" + model
    return provider + "|" + (endpoint(base) if base else "default")


def same_destination(origin: str, target: str) -> bool:
    if origin == target:
        return True
    if {origin, target} != {"openai|default", "openai|https://api.openai.com:443/v1"}:
        return False
    import litellm

    # Only the built-in OpenAI default is known to be equivalent. Never
    # assume a runtime override or secret manager routes to the public API.
    return not (
        litellm.api_base
        or os.getenv("OPENAI_BASE_URL")
        or os.getenv("OPENAI_API_BASE")
        or litellm.secret_manager_client is not None
    )


def allowed(origin: str, target: str) -> bool:
    if same_destination(origin, target):
        return True
    provider, _, url = target.partition("|")
    return provider == origin.partition("|")[0] and any(
        endpoint(base.strip()) == url for base in config.settings.llm_trusted_endpoints.split(",") if base.strip()
    )


def credentials(
    profile: ModelProfile, inherited_key: str | None = None, inherited_origin: str | None = None
) -> tuple[str, str]:
    target = destination(profile.model, profile.api_base)
    # A recognized URL can change LiteLLM's provider and replace even an
    # explicit key with an environment secret. Require unambiguous routing.
    if profile.api_base:
        import litellm

        try:
            _, provider, selected, _ = litellm.get_llm_provider(
                model=profile.model, api_base=profile.api_base, api_key=KEYLESS
            )
        except Exception:
            if not target.startswith("unknown:"):
                raise ValueError("Cannot validate provider routing") from None
        else:
            if provider != target.partition("|")[0] or selected not in (None, KEYLESS):
                raise ValueError("Use an explicit provider prefix for this API root")
    if profile.api_key:
        if profile.key_origin == UNVERIFIED_ORIGIN:
            raise ValueError("Review the upgraded profile endpoint and replace or clear the API key")
        key = profile.api_key.get_secret_value()
        literal(key)
        origin = profile.key_origin if isinstance(profile.key_origin, str) and profile.key_origin else target
    elif (
        not profile.key_cleared
        and not inherited_key
        and target in {"openai|default", "openai|https://api.openai.com:443/v1"}
    ):
        # Missing configuration is distinct from an explicitly keyless deployment.
        return "", target
    elif profile.key_cleared is True or not inherited_key or inherited_key == KEYLESS:
        return KEYLESS, target
    else:
        key = inherited_key
        origin = inherited_origin
    if not origin or not allowed(origin, target):
        raise ValueError("Enter a new API key or clear the key for this destination")
    return key, origin


def environment() -> tuple[str, str]:
    env = config.settings
    return env.effective_llm_api_key, destination(env.effective_llm_model, env.llm_api_base)


def primary_credentials(profile: ModelProfile) -> tuple[str, str]:
    """Only consult the environment when this profile inherits a key."""
    if profile.api_key or profile.key_cleared:
        return credentials(profile)
    return credentials(profile, *environment())
