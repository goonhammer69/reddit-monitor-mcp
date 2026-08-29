"""Account configuration loaded from environment variables.

Two Reddit accounts, each with its own OAuth "script" app. The .env file
(or the hosting environment) supplies four credentials per account; this
module turns them into typed AccountConfig objects and answers "which
account does 'account_1' mean?"
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PACKAGE_ROOT = Path(__file__).resolve().parent.parent

# Load .env sitting next to pyproject.toml; real env vars win over the file,
# so the Cowork room (env vars) and the desktop room (.env file) both work.
load_dotenv(PACKAGE_ROOT / ".env")

ACCOUNT_ALIASES = ("account_1", "account_2")


@dataclass(frozen=True)
class AccountConfig:
    alias: str
    client_id: str
    client_secret: str
    username: str
    password: str

    @property
    def user_agent(self) -> str:
        # Reddit requires: platform:app_id:version (by /u/username)
        return f"python:iris-reddit-mcp:0.1.0 (by /u/{self.username})"


class ConfigError(Exception):
    """Raised when credentials are missing or an unknown account is requested."""


def _load_account(alias: str) -> AccountConfig | None:
    number = alias.split("_")[1]
    prefix = f"REDDIT_ACCOUNT{number}_"
    values = {
        key: os.environ.get(prefix + key.upper(), "").strip()
        for key in ("client_id", "client_secret", "username", "password")
    }
    if not any(values.values()):
        return None  # account simply not configured
    missing = [k for k, v in values.items() if not v]
    if missing:
        raise ConfigError(
            f"{alias} is partially configured — missing {', '.join(missing)}. "
            f"Fill in all four {prefix}* variables in .env (see .env.example)."
        )
    return AccountConfig(alias=alias, **values)


def load_accounts() -> dict[str, AccountConfig]:
    accounts = {}
    for alias in ACCOUNT_ALIASES:
        account = _load_account(alias)
        if account is not None:
            accounts[alias] = account
    if not accounts:
        raise ConfigError(
            "No Reddit accounts configured. Copy .env.example to .env inside "
            "reddit-mcp/ and fill in the REDDIT_ACCOUNT1_* values."
        )
    return accounts


def default_account_alias() -> str:
    return os.environ.get("REDDIT_DEFAULT_ACCOUNT", "account_1").strip() or "account_1"


def resolve_alias(account: str | None, accounts: dict[str, AccountConfig]) -> AccountConfig:
    alias = (account or default_account_alias()).strip().lower()
    if alias not in ACCOUNT_ALIASES:
        raise ConfigError(
            f"Unknown account '{account}'. Valid values: {', '.join(ACCOUNT_ALIASES)}."
        )
    if alias not in accounts:
        raise ConfigError(
            f"{alias} has no credentials configured. Configured accounts: "
            f"{', '.join(sorted(accounts))}."
        )
    return accounts[alias]


def snapshot_file() -> Path:
    raw = os.environ.get("REDDIT_SNAPSHOT_FILE", "data/snapshots.jsonl").strip()
    path = Path(raw)
    if not path.is_absolute():
        path = PACKAGE_ROOT / path
    return path
