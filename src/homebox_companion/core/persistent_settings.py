"""Unified settings management with YAML persistence.

Persists LLM profiles and custom fields in settings.yaml. Field preferences use JSON.
Bootstraps from environment variables on first run, then uses the file exclusively.

Settings flow:
1. First boot: env vars → create settings.yaml
2. Runtime: load from settings.yaml
3. Settings UI: modify and save to settings.yaml
"""

from __future__ import annotations

import os
import re
import tempfile
import threading
from collections.abc import Callable
from contextlib import suppress
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any, Self

import yaml
from loguru import logger
from pydantic import BaseModel, Field, SecretStr, model_validator

# Data directory for persistent storage (mounted volume in Docker).
# This is relative to the working directory, which should be the project root
# when running via `uv run` or from Docker (where WORKDIR is set appropriately).
DATA_DIR = Path("data")
SETTINGS_FILE = DATA_DIR / "settings.yaml"

# Current schema version for migrations
CURRENT_VERSION = 4
# A v3 saved key without a recorded destination cannot be safely rebound.
UNVERIFIED_ORIGIN = "unverified-v3"

# Serialize reads and writes within the process. An RLock is required because a
# first load or migration persists settings while the load lock is held.
_settings_lock = threading.RLock()


class SettingsLoadError(RuntimeError):
    """Raised when an existing settings file cannot be loaded safely."""


class SettingsStorageError(RuntimeError):
    """Raised when the settings directory cannot support durable writes."""


def check_settings_storage(directory: Path | None = None) -> None:
    """Probe the actual destination directory without touching saved settings."""
    directory = (directory if directory is not None else SETTINGS_FILE.parent).resolve()
    probes: list[Path] = []
    failure = False
    try:
        directory.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            descriptor, name = tempfile.mkstemp(dir=directory, prefix=".settings-storage-", suffix=".tmp")
            probes.append(Path(name))
            os.close(descriptor)
        # Replacing an existing sibling tests the operation used by settings saves.
        os.replace(probes[0], probes[1])
    except OSError:
        failure = True
    finally:
        for probe in probes:
            try:
                probe.unlink(missing_ok=True)
            except OSError:
                failure = True
    if failure:
        identity = (
            f"UID {os.geteuid()} / GID {os.getegid()}"
            if hasattr(os, "geteuid") and hasattr(os, "getegid")
            else "the current runtime user"
        )
        raise SettingsStorageError(
            f"Settings storage is not writable at '{directory}'. "
            f"Grant {identity} create, replace and delete access to this directory. "
            "Check the selected data mount ownership and filesystem permissions; "
            "see README Docker storage repair instructions."
        )


class ProfileStatus(StrEnum):
    """Status of an LLM profile.

    PRIMARY: Currently in use for all AI operations
    FALLBACK: Used when primary profile fails
    OFF: Available but not used
    """

    PRIMARY = "primary"
    FALLBACK = "fallback"
    OFF = "off"


class ModelProfile(BaseModel):
    """Configuration for a single LLM provider/model.

    Attributes:
        name: User-defined identifier for this profile
        model: LiteLLM model string (e.g., 'gpt-4o', 'ollama/mistral')
        api_key: Optional API key (stored securely, never sent to frontend)
        api_base: Optional custom API base URL (for Ollama, Azure, etc.)
        status: Whether this profile is active, fallback, or disabled
    """

    name: str
    model: str
    api_key: SecretStr | None = None
    api_base: str | None = None
    key_cleared: bool = False
    key_origin: str | None = None
    status: ProfileStatus = ProfileStatus.OFF
    disable_workers_ai_gemma_thinking: bool = False
    reasoning_effort: str | None = None
    advanced: dict[str, Any] = Field(default_factory=dict)


class CustomFieldDefinition(BaseModel):
    """A user-defined Homebox custom field with AI instruction.

    Attributes:
        name: Field name as it appears in Homebox (e.g., "Storage Location")
        ai_instruction: AI prompt instruction for this field
    """

    name: str
    ai_instruction: str

    @property
    def field_key(self) -> str:
        """Python-safe key derived from the display name.

        Strips non-alphanumeric characters, collapses underscores, and
        ensures the result is a valid Python identifier.

        Examples:
            "Storage Location" → "storage_location"
            "Price ($)"        → "price"
            "A/B Test"         → "a_b_test"
        """
        key = re.sub(r"[^a-z0-9]+", "_", self.name.lower()).strip("_")
        return key if key else "field"

    @property
    def prompt_key(self) -> str:
        """CamelCase key for AI prompts and JSON schema aliases.

        Uses Pydantic's built-in ``to_camel`` to match the casing convention
        of default fields (e.g. modelNumber, serialNumber) so customs and
        defaults are consistent in the prompt.

        Examples:
            "Main Material"                → "mainMaterial"
            "Can it be used to boil water?" → "canItBeUsedToBoilWater"
            "Price ($)"                    → "price"
        """
        from pydantic.alias_generators import to_camel

        return to_camel(self.field_key)


class PersistentSettings(BaseModel):
    """Unified application settings stored in YAML.

    Note: This is distinct from core.config.Settings which handles env vars.
    This class manages user-configurable settings persisted to settings.yaml.

    Contains all persistent configuration:
    - LLM profiles (multi-provider support)
    - Inactive field preference snapshots (preserved for compatibility)
    - Custom fields (user-defined Homebox fields with AI instructions)

    Attributes:
        version: Schema version for migrations
        llm_profiles: List of configured LLM providers
        field_preferences: Inactive historical snapshot, never used at runtime
        custom_fields: User-defined Homebox custom fields
    """

    version: int = CURRENT_VERSION
    llm_profiles: list[ModelProfile] = Field(default_factory=list)
    field_preferences: dict[str, str | None] = Field(default_factory=dict)
    custom_fields: list[CustomFieldDefinition] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_profile_constraints(self) -> Self:
        """Ensure exactly one ACTIVE and at most one FALLBACK profile."""
        if not self.llm_profiles:
            return self

        actives = [p for p in self.llm_profiles if p.status == ProfileStatus.PRIMARY]
        fallbacks = [p for p in self.llm_profiles if p.status == ProfileStatus.FALLBACK]

        if len(actives) != 1:
            raise ValueError(f"Exactly one profile must be PRIMARY, found {len(actives)}")
        if len(fallbacks) > 1:
            raise ValueError(f"At most one profile can be FALLBACK, found {len(fallbacks)}")

        return self


def _settings_to_yaml_dict(settings: PersistentSettings) -> dict:
    """Convert PersistentSettings to a YAML-friendly dict."""
    profiles = []
    for p in settings.llm_profiles:
        profile_dict = {
            "name": p.name,
            "model": p.model,
            "status": p.status.value,
        }
        if p.api_key:
            profile_dict["api_key"] = p.api_key.get_secret_value()
        if p.key_origin:
            profile_dict["key_origin"] = p.key_origin
        if p.key_cleared:
            profile_dict["key_cleared"] = True
        if p.api_base:
            profile_dict["api_base"] = p.api_base
        if p.reasoning_effort:
            profile_dict["reasoning_effort"] = p.reasoning_effort
        if p.advanced:
            profile_dict["advanced"] = p.advanced
        if p.disable_workers_ai_gemma_thinking:
            profile_dict["disable_workers_ai_gemma_thinking"] = True
        profiles.append(profile_dict)

    return {
        "version": settings.version,
        "llm_profiles": profiles,
        "field_preferences": settings.field_preferences,
        "custom_fields": [{"name": cf.name, "ai_instruction": cf.ai_instruction} for cf in settings.custom_fields],
    }


def _yaml_dict_to_settings(data: dict) -> PersistentSettings:
    """Convert YAML dict to PersistentSettings, handling SecretStr conversion."""
    profiles = []
    for p in data.get("llm_profiles", []):
        profiles.append(
            ModelProfile(
                name=p["name"],
                model=p["model"],
                api_key=SecretStr(p["api_key"]) if p.get("api_key") else None,
                api_base=p.get("api_base"),
                key_cleared=p.get("key_cleared", False),
                key_origin=p.get("key_origin"),
                status=ProfileStatus(p.get("status", "off")),
                reasoning_effort=p.get("reasoning_effort"),
                advanced=p.get("advanced", {}),
                disable_workers_ai_gemma_thinking=p.get("disable_workers_ai_gemma_thinking", False),
            )
        )

    field_prefs = data.get("field_preferences", {})

    custom_fields = [
        CustomFieldDefinition(name=cf["name"], ai_instruction=cf["ai_instruction"])
        for cf in data.get("custom_fields", [])
    ]

    from .redaction import register_secrets

    register_secrets(*(profile.api_key for profile in profiles))

    return PersistentSettings(
        version=data.get("version", CURRENT_VERSION),
        llm_profiles=profiles,
        field_preferences=field_prefs,
        custom_fields=custom_fields,
    )


def bootstrap_from_env() -> PersistentSettings:
    """Create initial settings from environment variables.

    Called on first boot when no settings.yaml exists.
    Reads HBC_LLM_MODEL and HBC_LLM_API_KEY to create a default profile.
    """
    from .config import settings as env_settings

    profiles = []

    # Create default profile from env vars if configured
    model = env_settings.effective_llm_model
    api_key = env_settings.effective_llm_api_key
    api_base = env_settings.llm_api_base

    if model:
        profiles.append(
            ModelProfile(
                name="default",
                model=model,
                api_key=SecretStr(api_key) if api_key else None,
                api_base=api_base,
                status=ProfileStatus.PRIMARY,
            )
        )
        logger.info(f"Bootstrapped default LLM profile from env: {model}")

    return PersistentSettings(
        version=CURRENT_VERSION,
        llm_profiles=profiles,
    )


def migrate_settings(data: dict) -> dict:
    """Apply migrations to bring settings to current version.

    Args:
        data: Raw YAML data dict

    Returns:
        Migrated data dict at CURRENT_VERSION
    """
    version = data.get("version", 1)

    if version < CURRENT_VERSION:
        logger.info(f"Migrating settings from v{version} to v{CURRENT_VERSION}")

    # v1 → v2: Add custom_fields list
    if version < 2:
        data.setdefault("custom_fields", [])
        version = 2

    if version < 4:
        from .config import settings
        from .profile_credentials import destination

        # Preserve v3.2.2 routing on first upgrade. Only the active profile
        # inherited the environment API base, even when it had its own key.
        for profile in data.get("llm_profiles", []):
            if profile.get("key_origin") or profile.get("key_cleared"):
                continue
            if (
                profile.get("status") == ProfileStatus.PRIMARY
                and profile.get("api_base") is None
                and settings.llm_api_base
            ):
                profile["api_base"] = settings.llm_api_base
            if profile.get("api_key"):
                try:
                    profile["key_origin"] = destination(profile["model"], profile.get("api_base"))
                except ValueError:
                    # Leave an invalid legacy route editable without trusting its key.
                    profile["key_origin"] = UNVERIFIED_ORIGIN

    data["version"] = CURRENT_VERSION
    return data


def load_settings() -> PersistentSettings:
    """Load settings from YAML file, bootstrapping if needed.

    Returns:
        PersistentSettings instance with all configuration
    """
    with _settings_lock:
        if not SETTINGS_FILE.exists():
            logger.info("No settings.yaml found, bootstrapping from environment")
            settings = bootstrap_from_env()
            save_settings(settings)
            return settings

        try:
            raw_data = yaml.safe_load(SETTINGS_FILE.read_text(encoding="utf-8"))
            if raw_data is None:
                raise SettingsLoadError("settings file is empty")
            if not isinstance(raw_data, dict):
                raise ValueError("settings root must be a mapping")

            original_version = raw_data.get("version", 1)
            migrated_data = migrate_settings(raw_data)
            settings = _yaml_dict_to_settings(migrated_data)

            if original_version < CURRENT_VERSION:
                save_settings(settings)

            return settings
        except SettingsLoadError:
            raise
        except Exception:
            # YAML parser diagnostics can include the complete source line,
            # including saved API keys. Leave the exception handler before
            # raising so no raw exception remains in the exception context.
            pass

        logger.error("Failed to load existing settings file")
        raise SettingsLoadError("Failed to load existing settings file")


def _atomic_write_settings(yaml_content: str) -> None:
    """Write settings beside the destination and atomically replace it."""
    file_descriptor, temporary_name = tempfile.mkstemp(
        dir=SETTINGS_FILE.parent,
        prefix=f".{SETTINGS_FILE.name}.",
        suffix=".tmp",
    )
    temporary_path = Path(temporary_name)
    try:
        temporary_file = os.fdopen(file_descriptor, "w", encoding="utf-8")
        file_descriptor = -1  # The file object now owns the descriptor.
        with temporary_file:
            temporary_file.write(yaml_content)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        os.replace(temporary_path, SETTINGS_FILE)
    except BaseException:
        if file_descriptor != -1:
            with suppress(OSError):
                os.close(file_descriptor)
        temporary_path.unlink(missing_ok=True)
        raise


def mutate_settings(mutate: Callable[[PersistentSettings], None]) -> PersistentSettings:
    """Read fresh, mutate, validate and persist under one process-wide lock.

    Mutators must be synchronous and perform no network work. A returned snapshot
    is safe for response rendering; later transactions cannot mutate it.
    """
    with _settings_lock:
        candidate = load_settings()
        mutate(candidate)
        candidate = PersistentSettings.model_validate(candidate.model_dump())
        save_settings(candidate)
        return candidate.model_copy(deep=True)


def save_settings(settings: PersistentSettings) -> None:
    """Save settings to YAML file.

    Thread-safe within this process to prevent concurrent reads and writes.
    Automatically clears the settings cache to ensure fresh data on next access.

    Args:
        settings: PersistentSettings instance to persist
    """
    with _settings_lock:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)

        validated = PersistentSettings.model_validate(settings.model_dump())
        from .redaction import register_secrets

        register_secrets(*(profile.api_key for profile in validated.llm_profiles))
        yaml_dict = _settings_to_yaml_dict(validated)

        # Use default_flow_style=False for readable multi-line output
        yaml_content = yaml.dump(yaml_dict, default_flow_style=False, allow_unicode=True)

        _atomic_write_settings(yaml_content)
        logger.debug("Settings saved to settings.yaml")

        # Clear cache inside lock to prevent race conditions
        _get_settings_cached.cache_clear()

        # Invalidate LLM Router so it rebuilds with new profiles
        from .llm_router import invalidate_router

        invalidate_router()


@lru_cache(maxsize=1)
def _get_settings_cached() -> PersistentSettings:
    """Internal cached settings loader."""
    return load_settings()


def get_settings() -> PersistentSettings:
    """Get persistent settings instance.

    Returns a copy to prevent mutation of cached data.
    Use clear_settings_cache() after modifications to refresh.
    """
    with _settings_lock:
        result = _get_settings_cached().model_copy(deep=True)
    from .redaction import register_secrets

    register_secrets(*(profile.api_key for profile in result.llm_profiles))
    return result


def clear_settings_cache() -> None:
    """Clear the settings cache to force reload on next access."""
    _get_settings_cached.cache_clear()


def get_fallback_profile() -> ModelProfile | None:
    """Get the fallback LLM profile.

    Returns:
        The profile with status=FALLBACK, or None if no fallback configured
    """
    settings = get_settings()
    for profile in settings.llm_profiles:
        if profile.status == ProfileStatus.FALLBACK:
            return profile
    return None


def get_primary_profile() -> ModelProfile | None:
    """Get the primary LLM profile.

    Returns:
        The profile with status=PRIMARY, or None if no profiles configured
    """
    settings = get_settings()
    for profile in settings.llm_profiles:
        if profile.status == ProfileStatus.PRIMARY:
            return profile
    return None
