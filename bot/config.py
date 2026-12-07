from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from pyfragment.enums import ApiProvider, MnemonicType, PaymentMethod, WalletVersion
from ton_core import multichain_mnemonic_is_valid, ton_mnemonic_is_valid


def parse_cookies_raw(raw: str) -> dict[str, str]:
    """Parse Fragment cookies from a flat JSON object, Cookie-Editor JSON array, or ``k=v; ...`` string."""
    text = raw.strip()
    if not text:
        return {}
    if text.startswith("{") or text.startswith("["):
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return {
                str(k).strip(): str(v).strip()
                for k, v in parsed.items()
                if v is not None and str(v).strip()
            }
        if isinstance(parsed, list):
            cookies: dict[str, str] = {}
            for item in parsed:
                if not isinstance(item, dict) or "name" not in item or "value" not in item:
                    raise ValueError(
                        'JSON-массив cookies должен содержать объекты вида {"name": "stel_token", "value": "..."}'
                    )
                name = str(item.get("name", "")).strip()
                val = str(item.get("value", "")).strip()
                if name and val:
                    cookies[name] = val
            return cookies
        raise ValueError('JSON cookies должен быть объектом {"stel_token": "..."} или массивом Cookie-Editor')

    cookies = {}
    for chunk in text.replace("\n", ";").split(";"):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        k, v = chunk.split("=", 1)
        k, v = k.strip(), v.strip()
        if k and v:
            cookies[k] = v
    return cookies


class Settings(BaseSettings):
    """Application settings loaded from environment variables / ``.env``."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Telegram Bot
    bot_token: str = Field(..., min_length=10)
    admin_ids: Annotated[list[int], NoDecode] = Field(default_factory=list)
    support_contact: str = ""

    # Fragment / Wallet
    fragment_seed: str = ""
    fragment_wallet_version: str = WalletVersion.TG.value
    fragment_mnemonic_type: str | None = None
    fragment_api_provider: str = ApiProvider.TONAPI.value
    fragment_api_key: str = ""
    fragment_payment_method: str = PaymentMethod.GRAM.value
    fragment_cookies_json: str = ""
    stel_token: str = ""
    stel_ton_token: str = ""
    stel_ssid: str = ""
    stel_dt: str = ""
    show_sender: bool = False

    # Payments & Store
    receiver_wallet_address: str = ""
    default_markup_percent: Decimal = Decimal("10")
    min_stars: int = Field(default=50, ge=50)
    max_stars: int = Field(default=100_000, le=10_000_000)
    order_ttl_minutes: int = Field(default=20, ge=5, le=180)
    poll_interval_seconds: int = Field(default=8, ge=3, le=60)
    ton_usd_fallback: Decimal = Decimal("3.5")
    db_path: Path = Path("data/stars_shop.db")

    @field_validator("admin_ids", mode="before")
    @classmethod
    def _parse_admin_ids(cls, value: Any) -> list[int]:
        if value is None or value == "":
            return []
        if isinstance(value, int):
            return [value]
        if isinstance(value, list):
            return [int(item) for item in value]
        if isinstance(value, str):
            raw = value.strip()
            if raw.startswith("["):
                return [int(item) for item in json.loads(raw)]
            parts = [part.strip() for part in raw.replace(";", ",").split(",") if part.strip()]
            return [int(part) for part in parts]
        raise ValueError("ADMIN_IDS must be a comma-separated list of integer Telegram IDs")

    @field_validator("fragment_mnemonic_type", mode="before")
    @classmethod
    def _empty_to_none(cls, value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, str):
            cleaned = value.strip()
            if not cleaned:
                return None
            allowed = {m.value.lower(): m.value for m in MnemonicType}
            key = cleaned.lower()
            if key not in allowed:
                raise ValueError(
                    f"Unsupported FRAGMENT_MNEMONIC_TYPE '{value}'. Allowed: {', '.join(allowed.values())}"
                )
            return allowed[key]
        return value

    @field_validator("fragment_wallet_version")
    @classmethod
    def _validate_wallet_version(cls, value: str) -> str:
        allowed = {v.value.lower(): v.value for v in WalletVersion}
        key = value.strip().lower()
        if key not in allowed:
            raise ValueError(f"Unsupported FRAGMENT_WALLET_VERSION '{value}'. Allowed: {', '.join(allowed.values())}")
        return allowed[key]

    @field_validator("fragment_api_provider")
    @classmethod
    def _validate_provider(cls, value: str) -> str:
        allowed = {p.value.lower(): p.value for p in ApiProvider}
        key = value.strip().lower()
        if key not in allowed:
            raise ValueError(f"Unsupported FRAGMENT_API_PROVIDER '{value}'. Allowed: {', '.join(allowed.values())}")
        return allowed[key]

    @field_validator("fragment_payment_method")
    @classmethod
    def _validate_payment_method(cls, value: str) -> str:
        allowed = {m.value.lower(): m.value for m in PaymentMethod}
        key = value.strip().lower()
        if key not in allowed:
            raise ValueError(
                f"Unsupported FRAGMENT_PAYMENT_METHOD '{value}'. Allowed: {', '.join(allowed.values())}"
            )
        return allowed[key]

    def build_fragment_cookies(self) -> dict[str, str]:
        """Build Fragment cookies dict from JSON string/list and/or individual STEL_* env vars."""
        cookies: dict[str, str] = {}
        raw_json = self.fragment_cookies_json.strip()
        if raw_json:
            cookies.update(parse_cookies_raw(raw_json))

        individual = {
            "stel_token": self.stel_token.strip(),
            "stel_ton_token": self.stel_ton_token.strip(),
            "stel_ssid": self.stel_ssid.strip(),
            "stel_dt": self.stel_dt.strip(),
        }
        for key, val in individual.items():
            if val:
                cookies[key] = val

        missing = [k for k in ("stel_token", "stel_ton_token") if not cookies.get(k)]
        if missing:
            raise ValueError(
                "Missing Fragment session cookies: "
                + ", ".join(missing)
                + ". Fill FRAGMENT_COOKIES_JSON or STEL_TOKEN + STEL_TON_TOKEN in .env."
            )
        return cookies

    def resolve_mnemonic_type(self) -> str | None:
        """Return explicit mnemonic type or auto-detect multichain seeds on V4/V5/Highload wallets."""
        if self.fragment_mnemonic_type:
            return self.fragment_mnemonic_type
        if self.fragment_wallet_version == WalletVersion.TG.value:
            return None
        words = self.fragment_seed.strip().lower().split()
        if not words:
            return None
        if multichain_mnemonic_is_valid(words) and not ton_mnemonic_is_valid(words):
            return MnemonicType.MULTICHAIN.value
        return None

    def missing_fragment_fields(self) -> list[str]:
        """Return list of missing or unparseable Fragment / TON wallet env keys."""
        missing: list[str] = []
        if not self.fragment_seed.strip():
            missing.append("FRAGMENT_SEED")
        if not self.fragment_api_key.strip():
            missing.append("FRAGMENT_API_KEY")
        try:
            self.build_fragment_cookies()
        except json.JSONDecodeError:
            missing.append("FRAGMENT_COOKIES_JSON (ошибка формата JSON)")
        except ValueError:
            missing.append("STEL_TOKEN + STEL_TON_TOKEN (или FRAGMENT_COOKIES_JSON)")
        return missing
