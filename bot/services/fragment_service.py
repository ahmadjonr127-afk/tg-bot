from __future__ import annotations

import contextvars
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import aiohttp
from pyfragment import (
    AboveMaximumError,
    AlreadySubscribedError,
    BelowMinimumError,
    ConfigurationError,
    CookieError,
    FragmentClient,
    FragmentError,
    InvoiceExpiredError,
    NetworkError,
    PaymentMethod,
    PremiumPackage,
    PremiumResult,
    ProviderError,
    Recipient,
    SessionExpiredError,
    StarsResult,
    TransactionError,
    TransferIntent,
    UserNotFoundError,
    VerificationError,
    WalletAlreadyLinkedError,
    WalletInfo,
)
from pyfragment.constants.chain import GRAM_DECIMALS
from pyfragment.constants.fragment import STARS_PAGE
from pyfragment.domains.wallet.transfers.request import TransferRequest
from pyfragment.domains.wallet.wallet import WALLET_CLASSES
from pyfragment.enums import MnemonicType, WalletVersion
from pyfragment.utils.validation import normalize_mnemonic_type, parse_enum, validate_seed
from ton_core import (
    Address,
    NetworkGlobalID,
    TextCommentBody,
    multichain_mnemonic_is_valid,
    to_nano,
    ton_mnemonic_is_valid,
)
from tonutils.clients import TonapiClient
from tonutils.contracts.wallet import TONTransferBuilder

from bot.config import Settings
from bot.env_manager import update_env_file
from bot.services.pricing import PremiumQuote, StarsQuote, build_premium_quote, build_stars_quote

logger = logging.getLogger(__name__)

_transfer_hook_var: contextvars.ContextVar[Callable[[TransferIntent], Awaitable[None]] | None] = (
    contextvars.ContextVar("transfer_hook", default=None)
)

TON_MIN_GAS_RESERVE = Decimal("0.08")
USDT_MIN_TON_GAS_RESERVE = Decimal("0.12")
TON_MANUAL_TRANSFER_GAS_RESERVE = Decimal("0.02")


@dataclass(frozen=True, slots=True)
class FragmentHealth:
    wallet_address: str
    wallet_state: str
    gram_balance: Decimal
    usdt_balance: Decimal | None
    fragment_session_ok: bool
    fragment_status_text: str


def describe_fragment_error(exc: Exception) -> str:
    """Return a readable Russian error summary for admins/users."""
    if isinstance(exc, UserNotFoundError):
        return "Пользователь с таким @username не найден в Telegram или это канал/бот."
    if isinstance(exc, BelowMinimumError):
        return f"Количество звёзд меньше допустимого минимума Fragment: {exc}"
    if isinstance(exc, AboveMaximumError):
        return f"Количество звёзд превышает допустимый максимум Fragment: {exc}"
    if isinstance(exc, SessionExpiredError):
        return "Сессия Fragment (cookies stel_token / stel_ton_token) истекла или кошелёк не подключён на Fragment."
    if isinstance(exc, CookieError):
        return f"Ошибка cookies Fragment: {exc}"
    if isinstance(exc, VerificationError):
        return (
            "Fragment требует привязку кошелька или верификацию (KYC). "
            "Нажмите «Привязать кошелёк к Fragment» в админ-панели или проверьте профиль на fragment.com."
        )
    if isinstance(exc, WalletAlreadyLinkedError):
        return "Этот кошелёк уже привязан к аккаунту Fragment."
    if isinstance(exc, AlreadySubscribedError):
        return "У этого пользователя уже активирована подписка Telegram Premium."
    if isinstance(exc, InvoiceExpiredError):
        return "Инвойс Fragment истёк до оплаты — попробуйте повторить выкуп."
    if isinstance(exc, ConfigurationError):
        return f"Ошибка настройки кошелька: {exc}"
    if isinstance(exc, ProviderError):
        return f"Ошибка блокчейн-провайдера TON ({exc}). Проверьте FRAGMENT_API_KEY."
    if isinstance(exc, TransactionError):
        return f"Ошибка формирования транзакции TON: {exc}"
    if isinstance(exc, NetworkError):
        return f"Нет связи с Fragment.com: {exc}"
    if isinstance(exc, FragmentError):
        return str(exc)
    return f"{type(exc).__name__}: {exc}"


def resolve_wallet_mnemonic_type(
    seed: str,
    wallet_version: str,
    explicit_mnemonic_type: str | None,
) -> tuple[WalletVersion, MnemonicType, str | None]:
    """Validate seed and return ``(WalletVersion, MnemonicType, explicit_or_auto_str)``."""
    version = parse_enum(WalletVersion, wallet_version, ConfigurationError.UNSUPPORTED_VERSION)
    effective_raw = explicit_mnemonic_type
    if effective_raw is None and version != WalletVersion.TG:
        words = seed.strip().lower().split()
        if words and multichain_mnemonic_is_valid(words) and not ton_mnemonic_is_valid(words):
            effective_raw = MnemonicType.MULTICHAIN.value

    phrase_type = normalize_mnemonic_type(effective_raw, version)
    validate_seed(seed, version, phrase_type)
    return version, phrase_type, effective_raw


def preview_wallet_address(
    *,
    seed: str,
    wallet_version: str,
    mnemonic_type: str | None = None,
) -> tuple[str, str]:
    """Derive the non-bounceable ``UQ...`` address offline and return ``(address, mnemonic_type_value)``."""
    version, phrase_type, _ = resolve_wallet_mnemonic_type(seed, wallet_version, mnemonic_type)
    offline_ton = TonapiClient(network=NetworkGlobalID.MAINNET)
    wallet, _, _, _ = WALLET_CLASSES[version].from_mnemonic(
        client=offline_ton,
        mnemonic=seed,
        mnemonic_type=phrase_type,
    )
    address = str(wallet.address.to_str(is_user_friendly=True, is_bounceable=False))
    return address, phrase_type.value


def normalize_ton_address(raw_address: str) -> str:
    """Parse and return a user-friendly non-bounceable TON address (``UQ...``)."""
    return str(Address(raw_address.strip()).to_str(is_user_friendly=True, is_bounceable=False))


class FragmentService:
    """Lifecycle and high-level operations wrapper around ``pyfragment.FragmentClient``."""

    def __init__(self, settings: Settings, *, env_path: Path | None = None) -> None:
        self.settings = settings
        self.env_path = env_path
        self._client: FragmentClient | None = None
        self._init_error: str | None = None
        self._cached_rate: tuple[Decimal, float] | None = None

    async def start(self) -> None:
        if self._client is not None:
            return
        self._init_error = None
        missing = self.settings.missing_fragment_fields()
        if missing:
            logger.warning(
                "FragmentClient started in standby mode. Missing in .env: %s",
                ", ".join(missing),
            )
            return

        try:
            cookies = self.settings.build_fragment_cookies()
            mnemonic_type = self.settings.resolve_mnemonic_type()
            self._client = FragmentClient(
                seed=self.settings.fragment_seed,
                api_key=self.settings.fragment_api_key,
                cookies=cookies,
                wallet_version=self.settings.fragment_wallet_version,
                mnemonic_type=mnemonic_type,
                api_provider=self.settings.fragment_api_provider,
                on_transfer_prepared=self._dispatch_transfer_hook,
            )
            logger.info(
                "FragmentClient initialized: wallet_version=%s, mnemonic_type=%s, address=%s, provider=%s",
                self.settings.fragment_wallet_version,
                self._client.mnemonic_type,
                self.wallet_address,
                self.settings.fragment_api_provider,
            )
        except Exception as exc:
            self._client = None
            self._init_error = describe_fragment_error(exc)
            logger.error("FragmentClient initialization failed (running in standby mode): %s", exc)

    @property
    def is_ready(self) -> bool:
        return self._client is not None

    @property
    def init_error(self) -> str | None:
        return self._init_error

    def missing_items(self) -> list[str]:
        return self.settings.missing_fragment_fields()

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @property
    def client(self) -> FragmentClient:
        if self._client is None:
            raise RuntimeError("FragmentService is not started")
        return self._client

    @property
    def wallet_address(self) -> str:
        """User-friendly non-bounceable TON address (UQ...) of the configured wallet."""
        if self._client is None:
            return ""
        return str(self._client.ton_wallet.wallet().address.to_str(is_user_friendly=True, is_bounceable=False))

    @property
    def receiver_address(self) -> str:
        """Address where customers send payments (defaults to the bot's own wallet)."""
        custom = self.settings.receiver_wallet_address.strip()
        if custom:
            try:
                return normalize_ton_address(custom)
            except Exception:
                return custom
        return self.wallet_address

    def _persist_env(self, updates: dict[str, str]) -> None:
        if self.env_path is None:
            return
        template = self.env_path.with_name(".env.example")
        update_env_file(self.env_path, updates, template_path=template if template.exists() else None)

    async def reload_cookies(self, cookies: dict[str, str] | str) -> None:
        """Recreate FragmentClient with updated session cookies and persist them to ``.env``."""
        if not self.settings.fragment_seed.strip() or not self.settings.fragment_api_key.strip():
            raise ValueError("Сначала заполните FRAGMENT_SEED и FRAGMENT_API_KEY в настройках или .env.")

        mnemonic_type = self.settings.resolve_mnemonic_type()
        new_client = FragmentClient(
            seed=self.settings.fragment_seed,
            api_key=self.settings.fragment_api_key,
            cookies=cookies,
            wallet_version=self.settings.fragment_wallet_version,
            mnemonic_type=mnemonic_type,
            api_provider=self.settings.fragment_api_provider,
            on_transfer_prepared=self._dispatch_transfer_hook,
        )
        old = self._client
        self._client = new_client
        self._init_error = None
        if old is not None:
            await old.aclose()

        parsed = new_client.cookies
        self.settings.fragment_cookies_json = ""
        self.settings.stel_token = str(parsed.get("stel_token", "")).strip()
        self.settings.stel_ton_token = str(parsed.get("stel_ton_token", "")).strip()
        self.settings.stel_ssid = str(parsed.get("stel_ssid", "")).strip()
        self.settings.stel_dt = str(parsed.get("stel_dt", "")).strip()
        self._persist_env(
            {
                "FRAGMENT_COOKIES_JSON": "",
                "STEL_TOKEN": self.settings.stel_token,
                "STEL_TON_TOKEN": self.settings.stel_ton_token,
                "STEL_SSID": self.settings.stel_ssid,
                "STEL_DT": self.settings.stel_dt,
            }
        )

    async def save_cookies_only(self, cookies: dict[str, str]) -> None:
        """Persist cookies into settings and ``.env`` even when wallet seed/API key are not yet configured."""
        required = [k for k in ("stel_token", "stel_ton_token") if not str(cookies.get(k, "")).strip()]
        if required:
            raise ValueError(f"В cookies отсутствуют обязательные ключи: {', '.join(required)}")
        self.settings.fragment_cookies_json = ""
        self.settings.stel_token = str(cookies.get("stel_token", "")).strip()
        self.settings.stel_ton_token = str(cookies.get("stel_ton_token", "")).strip()
        self.settings.stel_ssid = str(cookies.get("stel_ssid", "")).strip()
        self.settings.stel_dt = str(cookies.get("stel_dt", "")).strip()
        self._persist_env(
            {
                "FRAGMENT_COOKIES_JSON": "",
                "STEL_TOKEN": self.settings.stel_token,
                "STEL_TON_TOKEN": self.settings.stel_ton_token,
                "STEL_SSID": self.settings.stel_ssid,
                "STEL_DT": self.settings.stel_dt,
            }
        )
        await self._rebuild_client_if_complete()

    async def reconfigure_wallet(
        self,
        *,
        seed: str | None = None,
        wallet_version: str | None = None,
        mnemonic_type: str | None = ...,  # type: ignore[assignment]
        api_provider: str | None = None,
        api_key: str | None = None,
        receiver_wallet_address: str | None = None,
    ) -> str | None:
        """Update wallet/provider settings, persist to ``.env``, and re-init ``FragmentClient`` if complete.

        Returns the derived wallet address if a seed is available, or ``None``.
        """
        new_seed = self.settings.fragment_seed if seed is None else " ".join(seed.strip().lower().split())
        new_version = self.settings.fragment_wallet_version if wallet_version is None else wallet_version.strip()
        new_mnemonic = self.settings.fragment_mnemonic_type if mnemonic_type is ... else mnemonic_type
        new_provider = self.settings.fragment_api_provider if api_provider is None else api_provider.strip().lower()
        new_api_key = self.settings.fragment_api_key if api_key is None else api_key.strip()
        new_receiver = (
            self.settings.receiver_wallet_address
            if receiver_wallet_address is None
            else receiver_wallet_address.strip()
        )

        # Validate version and provider via Settings validators
        parse_enum(WalletVersion, new_version, ConfigurationError.UNSUPPORTED_VERSION)
        if new_provider not in ("tonapi", "toncenter"):
            raise ValueError(f"Неизвестный провайдер: {new_provider}")
        if new_receiver:
            new_receiver = normalize_ton_address(new_receiver)

        derived_address: str | None = None
        if new_seed:
            derived_address, _ = preview_wallet_address(
                seed=new_seed,
                wallet_version=new_version,
                mnemonic_type=new_mnemonic,
            )

        self.settings.fragment_seed = new_seed
        self.settings.fragment_wallet_version = new_version
        self.settings.fragment_mnemonic_type = new_mnemonic
        self.settings.fragment_api_provider = new_provider
        self.settings.fragment_api_key = new_api_key
        self.settings.receiver_wallet_address = new_receiver

        self._persist_env(
            {
                "FRAGMENT_SEED": new_seed,
                "FRAGMENT_WALLET_VERSION": new_version,
                "FRAGMENT_MNEMONIC_TYPE": new_mnemonic or "",
                "FRAGMENT_API_PROVIDER": new_provider,
                "FRAGMENT_API_KEY": new_api_key,
                "RECEIVER_WALLET_ADDRESS": new_receiver,
            }
        )

        await self._rebuild_client_if_complete()
        return derived_address

    async def _rebuild_client_if_complete(self) -> None:
        old = self._client
        self._client = None
        self._init_error = None
        if old is not None:
            await old.aclose()
        await self.start()

    async def _dispatch_transfer_hook(self, intent: TransferIntent) -> None:
        hook = _transfer_hook_var.get()
        if hook is not None:
            await hook(intent)

    async def get_wallet_info(self) -> WalletInfo:
        return await self.client.get_wallet()

    async def link_wallet(self) -> tuple[bool, str]:
        """Link the configured TON wallet to the Fragment account."""
        try:
            await self.client.link_wallet()
            return True, "✅ Кошелёк успешно привязан к аккаунту Fragment!"
        except WalletAlreadyLinkedError:
            return True, "✅ Этот кошелёк уже привязан к вашему аккаунту Fragment."
        except Exception as exc:
            return False, describe_fragment_error(exc)

    async def send_ton(self, *, destination: str, amount_ton: Decimal, comment: str = "") -> TransferIntent:
        """Send TON from the connected wallet through pyfragment's serialized TransferQueue."""
        if amount_ton <= 0:
            raise ValueError("Сумма перевода должна быть больше 0.")
        dest_addr = Address(destination.strip())
        amount_nano = to_nano(amount_ton)
        wallet = await self.get_wallet_info()
        required = amount_ton + TON_MANUAL_TRANSFER_GAS_RESERVE
        if wallet.gram_balance < required:
            raise ValueError(
                f"Недостаточно TON на кошельке ({wallet.gram_balance:.4f} < {required:.4f} TON с учётом комиссии сети)."
            )

        clean_comment = comment.strip()
        body = TextCommentBody(clean_comment).serialize() if clean_comment else None
        request = TransferRequest(
            builder=TONTransferBuilder(destination=dest_addr, amount=amount_nano, body=body),
            destination=dest_addr.to_str(is_user_friendly=True, is_bounceable=dest_addr.is_bounceable),
            amount_nano=amount_nano,
            comment=clean_comment or None,
            payment_method=PaymentMethod.GRAM,
            req_id=None,
            deadline=None,
            on_prepared=None,
        )
        return await self.client.ton_wallet.transfer(request)

    async def get_ton_usd_rate(self) -> Decimal:
        """Fetch live TON/USD rate from Fragment packages, TonAPI, or fallback."""
        now = time.monotonic()
        if self._cached_rate is not None:
            rate, cached_at = self._cached_rate
            if now - cached_at < 60:
                return rate

        # 1. Derive from the largest valid Fragment package to minimize USD cent rounding error
        try:
            packages = await self.client.get_stars_packages()
            valid = [pkg for pkg in packages if pkg.gram > 0 and pkg.usd > 0]
            if valid:
                best_pkg = max(valid, key=lambda p: p.stars)
                rate = (best_pkg.usd / best_pkg.gram).quantize(Decimal("0.0001"))
                self._cached_rate = (rate, now)
                return rate
        except Exception as exc:
            logger.debug("Could not fetch TON/USD rate via Fragment packages: %s", exc)

        # 2. Fallback to public TonAPI rates endpoint
        try:
            headers = {}
            if self.settings.fragment_api_provider == "tonapi" and self.settings.fragment_api_key:
                headers["Authorization"] = f"Bearer {self.settings.fragment_api_key}"
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
                async with session.get(
                    "https://tonapi.io/v2/rates?tokens=ton&currencies=usd",
                    headers=headers,
                ) as resp:
                    if resp.status == 200:
                        payload = await resp.json()
                        price = payload.get("rates", {}).get("TON", {}).get("prices", {}).get("USD")
                        if price:
                            rate = Decimal(str(price))
                            if rate > 0:
                                self._cached_rate = (rate, now)
                                return rate
        except Exception as exc:
            logger.debug("Could not fetch TON/USD rate via TonAPI: %s", exc)

        return self.settings.ton_usd_fallback

    async def check_recipient(self, username: str) -> Recipient:
        return await self.client.check_stars_recipient(username)

    async def check_premium_recipient(self, username: str, months: int = 3) -> Recipient:
        return await self.client.check_premium_recipient(username, months=months)

    async def get_premium_packages(self) -> list[PremiumPackage]:
        return await self.client.get_premium_packages()

    async def quote_stars(self, amount: int, markup_percent: Decimal) -> StarsQuote:
        cost_ton = await self.client.get_stars_price(amount)
        rate = await self.get_ton_usd_rate()
        return build_stars_quote(
            stars_amount=amount,
            cost_ton=cost_ton,
            ton_usd_rate=rate,
            markup_percent=markup_percent,
        )

    async def quote_premium(self, months: int, markup_percent: Decimal) -> PremiumQuote:
        packages = await self.get_premium_packages()
        pkg = next((p for p in packages if p.months == months), None)
        if pkg is None:
            raise ValueError(f"Тариф Premium на {months} мес. сейчас недоступен на Fragment.")
        rate = (pkg.usd / pkg.gram).quantize(Decimal("0.0001")) if pkg.gram > 0 and pkg.usd > 0 else await self.get_ton_usd_rate()
        return build_premium_quote(
            months=months,
            cost_ton=pkg.gram,
            cost_usd=pkg.usd,
            ton_usd_rate=rate,
            markup_percent=markup_percent,
        )

    async def ensure_wallet_can_fulfill(self, cost_ton: Decimal, cost_usd: Decimal, payment_method: str) -> tuple[bool, str]:
        """Check whether the connected wallet has enough balance + gas for a Fragment purchase."""
        wallet = await self.get_wallet_info()
        if payment_method == PaymentMethod.USDT_GRAM.value:
            if wallet.usdt_balance is None:
                return False, "Не удалось проверить баланс USDT-TON на кошельке магазина (ошибка блокчейн-провайдера)."
            if wallet.usdt_balance < cost_usd:
                return False, f"Недостаточно USDT на кошельке магазина ({wallet.usdt_balance:.2f} < {cost_usd:.2f} USDT)."
            if wallet.gram_balance < USDT_MIN_TON_GAS_RESERVE:
                return False, f"Недостаточно TON на газ ({wallet.gram_balance:.4f} < {USDT_MIN_TON_GAS_RESERVE} TON)."
            return True, ""

        required_ton = cost_ton + TON_MIN_GAS_RESERVE
        if wallet.gram_balance < required_ton:
            return False, (
                f"Недостаточно TON на кошельке магазина "
                f"({wallet.gram_balance:.4f} < {required_ton:.4f} TON с учётом газа)."
            )
        return True, ""

    async def purchase_stars(
        self,
        *,
        username: str,
        amount: int,
        payment_method: str,
        on_prepared: Callable[[TransferIntent], Awaitable[None]] | None = None,
    ) -> StarsResult:
        method = PaymentMethod(payment_method)
        token = _transfer_hook_var.set(on_prepared)
        try:
            return await self.client.purchase_stars(
                username=username,
                amount=amount,
                show_sender=self.settings.show_sender,
                payment_method=method,
            )
        finally:
            _transfer_hook_var.reset(token)

    async def purchase_premium(
        self,
        *,
        username: str,
        months: int,
        payment_method: str,
        on_prepared: Callable[[TransferIntent], Awaitable[None]] | None = None,
    ) -> PremiumResult:
        method = PaymentMethod(payment_method)
        token = _transfer_hook_var.set(on_prepared)
        try:
            return await self.client.purchase_premium(
                username=username,
                months=months,
                show_sender=self.settings.show_sender,
                payment_method=method,
            )
        finally:
            _transfer_hook_var.reset(token)

    async def check_health(self) -> FragmentHealth:
        wallet = await self.get_wallet_info()
        session_ok = True
        status_text = "Активна и готова к выкупу"
        try:
            await self.client.fetch_page(STARS_PAGE)
            await self.client.get_stars_packages()
        except CookieError as exc:
            session_ok = False
            status_text = f"Ошибка cookies: {exc}"
        except Exception as exc:
            session_ok = False
            status_text = describe_fragment_error(exc)

        return FragmentHealth(
            wallet_address=wallet.address,
            wallet_state=wallet.state,
            gram_balance=wallet.gram_balance,
            usdt_balance=wallet.usdt_balance,
            fragment_session_ok=session_ok,
            fragment_status_text=status_text,
        )
