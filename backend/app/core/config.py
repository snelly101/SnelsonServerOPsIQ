"""Application configuration.

All settings come from environment variables (prefix ``OPSIQ_``) or, for secrets,
from files (``OPSIQ_<NAME>_FILE``) so Docker secrets can be used and key material
never needs to sit in the same place as the database.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

APP_NAME = "SnelsonServer S.A.M."
APP_VERSION = "0.1.0"


def _file_or_env(name: str, default: str = "") -> str:
    path = os.environ.get(f"OPSIQ_{name}_FILE")
    if path and Path(path).is_file():
        return Path(path).read_text().strip()
    return os.environ.get(f"OPSIQ_{name}", default)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OPSIQ_", env_file=".env", extra="ignore")

    environment: str = "production"  # production | development | test
    public_url: str = "https://opsiq.example.internal"
    log_level: str = "INFO"

    database_url: str = "postgresql+psycopg://opsiq:opsiq@localhost:5432/opsiq"
    redis_url: str = "redis://localhost:6379/0"

    # --- secrets (may be supplied via *_FILE) ---
    session_secret: str = ""
    # Comma separated list of urlsafe-base64 32 byte keys. First key encrypts; all decrypt
    # (allows key rotation without downtime).
    credential_keys: str = ""

    # --- Microsoft Entra ID SSO ---
    entra_tenant_id: str = ""
    entra_client_id: str = ""
    entra_client_secret: str = ""
    # JSON object: {"<entra group object id or app role value>": "administrator", ...}
    entra_role_map: dict[str, str] = Field(default_factory=dict)
    # Role granted to tenant users with no mapped app role/group. Empty = deny sign in.
    default_role: str = ""

    # Local username/password accounts. Off by default; an explicit opt-in for running before
    # (or without) Entra ID. Local accounts are refused again as soon as this is switched off.
    local_auth_enabled: bool = False
    local_auth_max_failures: int = 5
    local_auth_lockout_minutes: int = 15
    local_auth_min_password_length: int = 12

    # --- Active Directory sign-in: a domain user name and password, for members of mapped AD groups ---
    # Off by default. The person's own credentials are used for one LDAPS bind and never stored.
    ad_auth_enabled: bool = False
    # Domain controllers, tried in order: comma separated ldaps:// addresses by DNS name (the name must be
    # on the controller's certificate, and the certificate must chain to OPSIQ_CA_BUNDLE).
    ad_servers: str = ""
    ad_domain: str = ""  # DNS name of the domain: completes a bare user name (jsmith -> jsmith@corp.example)
    ad_base_dn: str = ""  # where users and groups are looked up; empty = the domain itself (DC=corp,DC=example)
    # JSON object: {"<AD group name or distinguished name>": "administrator", ...}. Membership counts through
    # nested groups. More can be added under Administration -> Users; nobody outside a mapped group can sign in.
    ad_role_map: dict[str, str] = Field(default_factory=dict)
    # Refused attempts allowed per user name within the window before AD is no longer asked. Keep this below
    # the domain's own lockout threshold: every refused attempt here also counts against the account in AD.
    ad_max_failures: int = Field(3, ge=1, le=50)
    ad_lockout_minutes: int = Field(30, ge=1, le=1440)
    ad_timeout_seconds: int = Field(10, ge=2, le=60)

    # Development-only sign in without Entra. Refused when environment == production.
    dev_auth_enabled: bool = False

    session_ttl_minutes: int = 480
    session_idle_minutes: int = 60

    # --- outbound network policy (SSRF protection) ---
    # Extra hostnames/CIDRs integrations may reach in addition to the host configured on
    # each instance and the vendor cloud hosts a connector declares.
    outbound_allow_cidrs: list[str] = Field(
        default_factory=lambda: ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]
    )
    outbound_allow_public: bool = True  # vendor cloud APIs
    ca_bundle: str = ""  # path to PEM bundle incl. private enterprise CAs
    teams_webhook_host_suffixes: list[str] = Field(
        default_factory=lambda: [".logic.azure.com", ".api.powerplatform.com", ".webhook.office.com"]
    )

    # --- mail ---
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_starttls: bool = True
    smtp_from: str = "opsiq@example.internal"

    # --- operations ---
    timezone: str = "Europe/London"
    api_rate_limit_per_minute: int = 600
    collection_default_interval_minutes: int = 15
    collection_default_timeout_seconds: int = 300
    worker_concurrency: int = 8
    backup_status_file: str = ""  # touched by the backup script; surfaced on Application Health

    @model_validator(mode="after")
    def _load_secret_files(self) -> Settings:
        for name in ("DATABASE_URL", "REDIS_URL", "SESSION_SECRET", "CREDENTIAL_KEYS", "ENTRA_CLIENT_SECRET", "SMTP_PASSWORD"):
            val = _file_or_env(name)
            if val:
                setattr(self, name.lower(), val)
        return self

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def ad_server_list(self) -> list[str]:
        return [s.strip() for s in self.ad_servers.split(",") if s.strip()]

    def validate_for_runtime(self) -> None:
        """Fail closed on insecure configuration."""
        problems: list[str] = []
        if len(self.session_secret) < 32:
            problems.append("OPSIQ_SESSION_SECRET must be at least 32 characters")
        if not self.credential_keys:
            problems.append("OPSIQ_CREDENTIAL_KEYS must contain at least one key")
        if self.is_production:
            if self.dev_auth_enabled:
                problems.append("OPSIQ_DEV_AUTH_ENABLED is not permitted in production")
            entra = self.entra_tenant_id and self.entra_client_id and self.entra_client_secret
            if not entra and not self.local_auth_enabled and not self.ad_auth_enabled:
                problems.append("Configure Entra ID SSO (tenant id, client id, client secret), Active Directory sign-in "
                                "(OPSIQ_AD_AUTH_ENABLED=true) or set OPSIQ_LOCAL_AUTH_ENABLED=true to use local accounts")
            if (self.entra_tenant_id or self.entra_client_id) and not entra:
                problems.append("Entra ID SSO is partially configured: tenant id, client id and client secret are all required")
            if not self.public_url.startswith("https://"):
                problems.append("OPSIQ_PUBLIC_URL must be https in production")
        if self.ad_auth_enabled:
            if not self.ad_server_list:
                problems.append("OPSIQ_AD_SERVERS must name at least one domain controller (ldaps://dc01.corp.example)")
            for s in self.ad_server_list:
                if "://" in s and not s.lower().startswith("ldaps://"):
                    problems.append(f"OPSIQ_AD_SERVERS: '{s}' is not an ldaps:// address - passwords are only sent over LDAPS")
            if "." not in self.ad_domain.strip("."):
                problems.append("OPSIQ_AD_DOMAIN must be the DNS name of the Active Directory domain (corp.example)")
            for group, role in self.ad_role_map.items():
                if role not in ("administrator", "it_manager", "engineer", "auditor", "viewer"):
                    problems.append(f"OPSIQ_AD_ROLE_MAP: '{role}' (for {group}) is not a role")
        if problems:
            raise RuntimeError("Invalid configuration: " + "; ".join(problems))


@lru_cache
def get_settings() -> Settings:
    return Settings()
