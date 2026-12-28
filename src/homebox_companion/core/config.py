"""Centralized configuration for Homebox Companion.

All environment variables use the HBC_ prefix to avoid
clashes with other applications on the same system.

Environment Variables:
    HBC_HOMEBOX_URL: Base URL of your Homebox instance (default: http://localhost:7745).
        We automatically append /api/v1 to this URL for API calls.
    HBC_LINK_BASE_URL: Optional public-facing URL for Homebox links shown to users.
        Defaults to HBC_HOMEBOX_URL if not set. Useful when the API is accessed
        internally (e.g., 127.0.0.1) but users access via a public domain.
    HBC_QR_TRUSTED_SHORTENERS: Comma-separated HTTP(S) origins allowed to resolve QR short links.
    HBC_OPENAI_API_KEY: (Legacy) API key for LLM provider (use HBC_LLM_API_KEY instead)
    HBC_OPENAI_MODEL: (Legacy) LLM model to use (use HBC_LLM_MODEL instead, default: gpt-5.6-luna)
    HBC_LLM_API_KEY: API key for the configured LLM provider (preferred)
    HBC_LLM_MODEL: LLM model identifier (preferred)
    HBC_LLM_API_BASE: Optional API base URL for LLM-compatible gateways
    HBC_LLM_ALLOW_UNSAFE_MODELS: If true, allow models not in the curated allowlist (best-effort)
    HBC_LLM_TIMEOUT: LLM request timeout in seconds (default: 120)
    HBC_LLM_STREAM_TIMEOUT: LLM streaming timeout in seconds (default: 300)
    HBC_SERVER_HOST: Host to bind the web server to (default: 0.0.0.0)
    HBC_SERVER_PORT: Port for the web server (default: 8000). In production,
        this single port serves both the API and the static frontend.
    HBC_LOG_LEVEL: Logging level (default: INFO)
    HBC_DISABLE_UPDATE_CHECK: Set to true to disable GitHub update checks (default: false)
    HBC_MAX_UPLOAD_SIZE_MB: Maximum file upload size in MB (default: 20)
    HBC_MAX_REQUEST_SIZE_MB: Maximum total streamed request body in MB (default: 100)
    HBC_CORS_ORIGINS: Allowed CORS origins, comma-separated or "*" for all (default: "*")
    HBC_IMAGE_QUALITY: Image quality for Homebox uploads (default: medium).
        Options: raw (original), high (2560px, 85%), medium (1920px, 75%), low (1280px, 60%)
    HBC_CHAT_ENABLED: Enable the conversational assistant (default: true)
    HBC_CHAT_MAX_HISTORY: Max messages in conversation context (default: 20)
    HBC_CHAT_APPROVAL_TIMEOUT: Seconds before pending approvals expire (default: 300)
    HBC_PRINT_ENABLED: Enable the print label button in the UI (default: false).
        Requires HBOX_LABEL_MAKER_PRINT_COMMAND to be configured on the Homebox server.

AI Output Customization env vars (HBC_AI_*) are handled separately in
field_preferences.py via FieldPreferencesDefaults.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache

import httpx
from pydantic import Field, SecretStr, computed_field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Local Homebox is the default; deployments should set HBC_HOMEBOX_URL explicitly.
DEFAULT_HOMEBOX_URL = "http://localhost:7745"


class ImageQuality(StrEnum):
    """Image quality levels for Homebox uploads.

    Controls compression applied to images before uploading to Homebox.
    Compression happens server-side during AI analysis to avoid slowing down mobile devices.
    """

    RAW = "raw"  # No compression, original file
    HIGH = "high"  # 2560px max, 85% JPEG quality
    MEDIUM = "medium"  # 1920px max, 75% JPEG quality (default)
    LOW = "low"  # 1280px max, 60% JPEG quality


class Settings(BaseSettings):
    """Application settings loaded from environment variables.

    All environment variables use the HBC_ prefix to ensure
    they don't conflict with other applications.

    Uses pydantic-settings for automatic environment variable loading,
    type coercion, and validation.
    """

    model_config = SettingsConfigDict(
        env_prefix="HBC_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Homebox configuration - user provides base URL, we append /api/v1
    homebox_url: str = DEFAULT_HOMEBOX_URL
    homebox_api_key: SecretStr | None = None
    # Optional public-facing URL for links (defaults to homebox_url)
    link_base_url: str = ""
    qr_trusted_shorteners: str = ""

    @field_validator("qr_trusted_shorteners")
    @classmethod
    def validate_shorteners(cls, value: str) -> str:
        origins = []
        for entry in value.split(","):
            origin = entry.strip()
            if not origin:
                continue
            authority = origin.partition("://")[2].removesuffix("/")
            # Ignore the colons inside a bracketed IPv6 address. Check the
            # spelling before HTTPX normalizes explicit default ports.
            _, separator, port = authority.rpartition("]")[2].partition(":")
            if separator and not (port.isascii() and port.isdecimal()):
                raise ValueError("Expected a numeric QR shortener port")
            try:
                url = httpx.URL(origin)
            except httpx.InvalidURL:
                raise ValueError("Expected a QR shortener origin such as https://links.example.org") from None
            if (
                url.scheme not in {"http", "https"}
                or not url.raw_host
                or (url.port is not None and not 1 <= url.port <= 65535)
                or any(c in origin for c in "@?#%*\\")
                or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in origin)
                or "/" in authority
                or not authority
            ):
                raise ValueError("Use exact HTTP(S) QR shortener origins without paths, credentials or wildcards")
            origins.append(str(url.copy_with(path="")))
        return ",".join(origins)

    @property
    def qr_shortener_origins(self) -> frozenset[tuple[str, bytes, int | None]]:
        return frozenset(
            (url.scheme, url.raw_host, url.port)
            for origin in self.qr_trusted_shorteners.split(",")
            if origin
            for url in [httpx.URL(origin)]
        )

    # Backward compatibility: Also accepts HBC_OPENAI_API_KEY and HBC_OPENAI_MODEL
    # These are legacy env vars from before the LiteLLM migration
    openai_api_key: str = ""
    openai_model: str = "gpt-5.6-luna"

    # LLM configuration (preferred)
    llm_api_key: str = ""
    llm_model: str = ""
    llm_api_base: str | None = None
    llm_trusted_endpoints: str = ""
    llm_allow_unsafe_models: bool = False

    # Web server configuration
    server_host: str = "0.0.0.0"
    server_port: int = 8000

    # Logging configuration
    log_level: str = "INFO"
    log_llm_content: bool = False

    @property
    def vision_log_content_enabled(self) -> bool:
        return self.log_llm_content and self.log_level.upper() in {"DEBUG", "TRACE"}

    # Update check configuration
    disable_update_check: bool = False
    github_repo: str = "Duelion/homebox-companion"

    # Security configuration
    max_upload_size_mb: int = Field(default=20, gt=0)  # Maximum individual file size in MB
    max_request_size_mb: int = Field(default=100, gt=0)  # Aggregate body, including multipart overhead
    cors_origins: str = "*"  # Comma-separated origins or "*" for all

    # Image processing configuration
    image_quality: ImageQuality = ImageQuality.MEDIUM

    # LLM request timeout (in seconds)
    llm_timeout: int = 120
    # Browser deadline for each AI HTTP operation, including queues and retries.
    ai_request_timeout: int | None = Field(default=None, gt=0, le=86400)
    # LLM streaming timeout (in seconds) - longer for large responses
    llm_stream_timeout: int = 300

    # Demo mode - enables pre-filled credentials for demo deployments
    demo_mode: bool = False

    # Capture limits (frontend-enforced, configurable for users who want to risk larger sessions)
    capture_max_images: int = 30  # Max images per capture session
    capture_max_file_size_mb: int = 10  # Max file size per image in MB

    # Rate limiting configuration (prevents hitting OpenAI API limits)
    # Default values are 80% of Tier 1 limits for safety margin
    rate_limit_enabled: bool = True  # Set to false to disable rate limiting
    rate_limit_rpm: int = 400  # Requests per minute (Tier 1 limit: 500)
    rate_limit_tpm: int = 400_000  # Tokens per minute (Tier 1 limit: 500k for gpt-5.6-luna)
    rate_limit_burst_multiplier: float = 1.5  # Burst capacity multiplier

    # External Streamable HTTP reader, independent of the chat interface
    mcp_read_only_enabled: bool = False
    mcp_read_only_token: SecretStr | None = None
    mcp_read_write_enabled: bool = False
    mcp_read_write_token: SecretStr | None = None
    mcp_read_write_allow_delete: bool = False

    # Chat/MCP configuration
    chat_enabled: bool = True  # Enable the conversational assistant
    chat_max_history: int = 20  # Max messages in conversation context
    chat_approval_timeout: int = 300  # Seconds before pending approvals expire
    chat_max_response_tokens: int = 0  # 0 = no limit (LLM decides naturally)

    # Auth rate limiting (brute-force protection)
    auth_rate_limit_rpm: int = 10  # Login attempts per minute per IP

    # Chat rate limiting (LLM cost / abuse protection)
    chat_rate_limit_rpm: int = 20  # Chat messages per minute per IP (0 = disabled)

    # Label printing configuration
    print_enabled: bool = False  # Enable server-side label printing via Homebox labelmaker

    @field_validator("ai_request_timeout", mode="before")
    @classmethod
    def normalize_ai_request_timeout(cls, value: object) -> object:
        """Treat empty optional environment values as an unset override."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("homebox_api_key", "mcp_read_only_token", "mcp_read_write_token", mode="before")
    @classmethod
    def normalize_homebox_api_key(cls, value: object) -> object:
        """Trim configured keys and treat blank legacy values as absent."""
        if value is None:
            return None
        raw = value.get_secret_value() if isinstance(value, SecretStr) else str(value)
        raw = raw.strip()
        if not raw:
            return None
        return raw

    @computed_field
    @property
    def auth_mode(self) -> str:
        """Authentication mode selected once from resolved settings."""
        return "api_key" if self.homebox_api_key is not None else "legacy"

    @computed_field
    @property
    def ai_request_timeout_seconds(self) -> int:
        """Resolved browser AI deadline, separate from provider per-call timeouts."""
        if self.ai_request_timeout is not None:
            return self.ai_request_timeout
        return min(86400, max(60, self.llm_timeout + 60))

    @computed_field
    @property
    def api_url(self) -> str:
        """Full Homebox API URL with /api/v1 path appended."""
        base = self.homebox_url.rstrip("/")
        return f"{base}/api/v1"

    @computed_field
    @property
    def effective_link_base_url(self) -> str:
        """Public-facing URL for user links (HBC_LINK_BASE_URL or fallback to HBC_HOMEBOX_URL)."""
        return (self.link_base_url or self.homebox_url).rstrip("/")

    @computed_field
    @property
    def effective_llm_api_key(self) -> str:
        """Effective LLM API key (HBC_LLM_API_KEY preferred, fallback to HBC_OPENAI_API_KEY)."""
        return (self.llm_api_key or self.openai_api_key or "").strip()

    @computed_field
    @property
    def effective_llm_model(self) -> str:
        """Effective LLM model (HBC_LLM_MODEL preferred, fallback to HBC_OPENAI_MODEL)."""
        return (self.llm_model or self.openai_model or "gpt-5.6-luna").strip()

    @computed_field
    @property
    def using_legacy_openai_env(self) -> bool:
        """True when the app is configured via legacy HBC_OPENAI_* variables."""
        return not bool(self.llm_api_key or self.llm_model)

    @computed_field
    @property
    def is_demo_mode(self) -> bool:
        """Check if explicit demo mode is enabled."""
        return self.demo_mode

    @computed_field
    @property
    def max_upload_size_bytes(self) -> int:
        """Maximum upload size in bytes."""
        return self.max_upload_size_mb * 1024 * 1024

    @computed_field
    @property
    def cors_origins_list(self) -> list[str]:
        """Parse CORS origins into a list."""
        if self.cors_origins == "*":
            return ["*"]
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @computed_field
    @property
    def browser_origins_list(self) -> list[str]:
        """Effective cross-origin browser policy for the selected auth mode."""
        origins = self.cors_origins_list
        if self.auth_mode == "api_key":
            return [origin for origin in origins if origin != "*"]
        return origins

    @computed_field
    @property
    def image_quality_params(self) -> tuple[int | None, int]:
        """Get image compression parameters based on quality setting.

        Returns:
            Tuple of (max_dimension, jpeg_quality).
            max_dimension is None for 'raw' quality (no resizing).
        """
        quality_map = {
            ImageQuality.RAW: (None, 100),
            ImageQuality.HIGH: (2560, 85),
            ImageQuality.MEDIUM: (1920, 75),
            ImageQuality.LOW: (1280, 60),
        }
        return quality_map[self.image_quality]

    def validate_config(self) -> list[str]:
        """Validate settings and return list of issues."""
        issues = []
        if not self.effective_llm_api_key:
            issues.append(
                "HBC_LLM_API_KEY is not set (and no legacy HBC_OPENAI_API_KEY fallback). "
                "Vision detection will not work without an API key."
            )
        return issues


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance.

    Using lru_cache ensures the settings are only loaded once,
    making this effectively a singleton while allowing for
    easier testing (cache can be cleared).
    """
    return Settings()


# Module-level singleton instance for easy import
# Settings are read from environment variables when this module is first imported
settings = get_settings()
