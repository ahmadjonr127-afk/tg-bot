from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from pyfragment import WalletAlreadyLinkedError, WalletInfo

from bot.config import Settings
from bot.database import ProductType
from bot.env_manager import update_env_file
from bot.services.fragment_service import FragmentService, preview_wallet_address
from bot.services.pricing import build_premium_quote, build_stars_quote, format_decimal, round_up
from bot.utils import build_payment_urls, format_product_label, make_qr_png, normalize_tg_username


def test_build_stars_and_premium_quote_with_markup() -> None:
    quote = build_stars_quote(
        stars_amount=100,
        cost_ton=Decimal("0.50"),
        ton_usd_rate=Decimal("3.0"),
        markup_percent=Decimal("10"),
    )
    assert quote.cost_ton == Decimal("0.50")
    assert quote.cost_usd == Decimal("1.50")
    assert quote.sell_ton == Decimal("0.5500")
    assert quote.sell_usdt == Decimal("1.65")

    p_quote = build_premium_quote(
        months=6,
        cost_ton=Decimal("5.00"),
        ton_usd_rate=Decimal("3.0"),
        markup_percent=Decimal("10"),
        cost_usd=Decimal("15.99"),
    )
    assert p_quote.months == 6
    assert p_quote.cost_usd == Decimal("15.99")
    assert p_quote.sell_ton == Decimal("5.5000")
    assert p_quote.sell_usdt == Decimal("17.59")


def test_round_up_and_format_decimal_and_product_label() -> None:
    assert round_up(Decimal("0.12341"), 4) == Decimal("0.1235")
    assert format_decimal(Decimal("1.5000"), 4) == "1.5"
    assert format_decimal(Decimal("2.0000"), 4) == "2"
    assert format_product_label(product_type=ProductType.STARS, stars_amount=1000, premium_months=0) == "1,000 ⭐"
    assert format_product_label(product_type=ProductType.PREMIUM, stars_amount=0, premium_months=6) == "👑 Premium (6 мес.)"


def test_normalize_tg_username() -> None:
    assert normalize_tg_username("durov") == "@durov"
    assert normalize_tg_username("@Pavel_Durov") == "@Pavel_Durov"
    assert normalize_tg_username("https://t.me/telegram") == "@telegram"
    assert normalize_tg_username("t.me/some_user") == "@some_user"
    assert normalize_tg_username("@ab") is None
    assert normalize_tg_username("https://t.me/user/123") is None
    assert normalize_tg_username("12345") is None


def test_build_payment_urls_and_qr() -> None:
    addr = "UQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAJKZ"
    ton_uri, tonkeeper_url = build_payment_urls(
        receiver_address=addr,
        currency="TON",
        amount=Decimal("1.25"),
        memo="STR12345678",
    )
    assert ton_uri.startswith(f"ton://transfer/{addr}?")
    assert "amount=1250000000" in ton_uri
    assert "text=STR12345678" in ton_uri
    assert tonkeeper_url.startswith(f"https://app.tonkeeper.com/transfer/{addr}?")

    usdt_uri, usdt_tk = build_payment_urls(
        receiver_address=addr,
        currency="USDT",
        amount=Decimal("2.50"),
        memo="STRABCDEF01",
    )
    assert "amount=2500000" in usdt_uri
    assert "jetton=EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs" in usdt_uri
    assert "text=STRABCDEF01" in usdt_uri
    assert usdt_tk.startswith("https://app.tonkeeper.com/transfer/")

    qr = make_qr_png(ton_uri)
    assert qr.data[:4] == b"\x89PNG"


def test_settings_cookies_and_mnemonic_auto_detection() -> None:
    s = Settings(
        _env_file=None,
        bot_token="123456:ABCDEF_valid_token",
        admin_ids="101, 202",
        fragment_seed=" ".join(["abandon"] * 12),
        fragment_api_key="test_key",
        stel_token="tok1",
        stel_ton_token="tok2",
    )
    assert s.admin_ids == [101, 202]
    assert s.build_fragment_cookies() == {"stel_token": "tok1", "stel_ton_token": "tok2"}
    assert s.resolve_mnemonic_type() is None  # TG defaults to multichain inside pyfragment

    # 12-word BIP-39 seed with V5R1 auto-resolves to multichain instead of failing as TON
    s_v5_bip39 = Settings(
        _env_file=None,
        bot_token="123456:ABCDEF_valid_token",
        fragment_seed=" ".join(["abandon"] * 11 + ["about"]),
        fragment_wallet_version="V5R1",
        fragment_api_key="test_key",
        stel_token="tok1",
        stel_ton_token="tok2",
    )
    assert s_v5_bip39.resolve_mnemonic_type() == "multichain"

    s_json = Settings(
        _env_file=None,
        bot_token="123456:ABCDEF_valid_token",
        fragment_seed=" ".join(["abandon"] * 12),
        fragment_api_key="test_key",
        fragment_cookies_json='{"stel_token": "j1", "stel_ton_token": "j2", "stel_ssid": "j3"}',
    )
    assert s_json.build_fragment_cookies()["stel_ssid"] == "j3"

    s_missing = Settings(
        _env_file=None,
        bot_token="123456:ABCDEF_valid_token",
        fragment_seed=" ".join(["abandon"] * 12),
        fragment_api_key="test_key",
    )
    with pytest.raises(ValueError, match="stel_token"):
        s_missing.build_fragment_cookies()


def test_env_file_round_trip(tmp_path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# Header comment\nBOT_TOKEN=123456:ABCDEF_valid_token\nFRAGMENT_SEED=\nSTEL_TOKEN=old\n",
        encoding="utf-8",
    )
    seed_val = " ".join(["abandon"] * 11 + ["about"])
    update_env_file(
        env_file,
        {
            "FRAGMENT_SEED": seed_val,
            "STEL_TOKEN": "new;tok=1",
            "STEL_TON_TOKEN": "ton_tok_2",
            "FRAGMENT_API_KEY": "api_key_123",
        },
    )
    raw = env_file.read_text(encoding="utf-8")
    assert "# Header comment" in raw
    loaded = Settings(_env_file=env_file)
    assert loaded.fragment_seed == seed_val
    assert loaded.stel_token == "new;tok=1"
    assert loaded.stel_ton_token == "ton_tok_2"
    assert loaded.fragment_api_key == "api_key_123"


def test_preview_wallet_address_supports_tg_and_v5r1_multichain() -> None:
    seed = " ".join(["abandon"] * 11 + ["about"])
    tg_addr, tg_mn = preview_wallet_address(seed=seed, wallet_version="TG")
    v5_addr, v5_mn = preview_wallet_address(seed=seed, wallet_version="V5R1")
    assert tg_addr.startswith("UQ")
    assert v5_addr.startswith("UQ")
    assert tg_addr != v5_addr
    assert tg_mn == "multichain"
    assert v5_mn == "multichain"


@pytest.mark.asyncio
async def test_fragment_service_tg_wallet_init_and_reconfigure(tmp_path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("BOT_TOKEN=123456:ABCDEF_valid_token\n", encoding="utf-8")

    s = Settings(
        _env_file=None,
        bot_token="123456:ABCDEF_valid_token",
        admin_ids=[1],
        fragment_seed=" ".join(["abandon"] * 11 + ["about"]),
        fragment_wallet_version="TG",
        fragment_api_key="test_key",
        stel_token="t1",
        stel_ton_token="t2",
    )
    fs = FragmentService(s, env_path=env_file)
    await fs.start()
    try:
        assert fs.is_ready is True
        assert fs.wallet_address.startswith("UQ")
        assert fs.receiver_address == fs.wallet_address

        await fs.reload_cookies({"stel_token": "fresh1", "stel_ton_token": "fresh2"})
        reloaded = Settings(_env_file=env_file)
        assert reloaded.stel_token == "fresh1"
        assert reloaded.stel_ton_token == "fresh2"

        new_addr = await fs.reconfigure_wallet(wallet_version="V5R1")
        assert new_addr is not None
        assert fs.wallet_address == new_addr
        assert Settings(_env_file=env_file).fragment_wallet_version == "V5R1"
    finally:
        await fs.close()


@pytest.mark.asyncio
async def test_fragment_service_standby_on_missing_or_invalid_seed(tmp_path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "BOT_TOKEN=123456:ABCDEF_valid_token\nADMIN_IDS=111, 222\nFRAGMENT_SEED=\n",
        encoding="utf-8",
    )
    s_with_admins = Settings(_env_file=env_file)
    assert s_with_admins.admin_ids == [111, 222]

    # Invalid seed must put FragmentService into standby mode with init_error rather than crashing
    s_bad_seed = Settings(
        _env_file=None,
        bot_token="123456:ABCDEF_valid_token",
        fragment_seed="not a valid seed phrase",
        fragment_api_key="test_key",
        stel_token="t1",
        stel_ton_token="t2",
    )
    fs_bad = FragmentService(s_bad_seed)
    await fs_bad.start()
    try:
        assert fs_bad.is_ready is False
        assert fs_bad.init_error is not None
    finally:
        await fs_bad.close()

    env_empty = tmp_path / ".env.empty"
    env_empty.write_text("BOT_TOKEN=123456:ABCDEF_valid_token\nADMIN_IDS=\n", encoding="utf-8")
    s = Settings(_env_file=env_empty)
    assert s.admin_ids == []

    fs = FragmentService(s)
    await fs.start()
    try:
        assert fs.is_ready is False
        assert fs.wallet_address == ""
        assert len(fs.missing_items()) == 3
    finally:
        await fs.close()


@pytest.mark.asyncio
async def test_fragment_service_link_wallet_and_usdt_none_guard() -> None:
    s = Settings(
        _env_file=None,
        bot_token="123456:ABCDEF_valid_token",
        fragment_seed=" ".join(["abandon"] * 11 + ["about"]),
        fragment_api_key="test_key",
        stel_token="t1",
        stel_ton_token="t2",
    )
    fs = FragmentService(s)
    mock_client = AsyncMock()
    mock_client.get_wallet.return_value = WalletInfo(
        address="UQ...",
        state="active",
        gram_balance=Decimal("1.0"),
        usdt_balance=None,
    )
    fs._client = mock_client

    ok_bal, msg = await fs.ensure_wallet_can_fulfill(Decimal("0.5"), Decimal("2.0"), "usdt_ton")
    assert ok_bal is False
    assert "USDT" in msg

    mock_client.link_wallet.side_effect = WalletAlreadyLinkedError("already linked")
    ok_link, link_msg = await fs.link_wallet()
    assert ok_link is True
    assert "привязан" in link_msg
