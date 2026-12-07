from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import aiosqlite


class OrderStatus:
    PENDING = "pending"
    FULFILLING = "fulfilling"
    COMPLETED = "completed"
    PAID_FAILED = "paid_failed"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class ProductType:
    STARS = "stars"
    PREMIUM = "premium"


@dataclass(slots=True)
class Order:
    id: int
    order_uid: str
    user_id: int
    recipient_username: str
    stars_amount: int
    pay_currency: str
    pay_amount: Decimal
    cost_ton: Decimal
    markup_percent: Decimal
    memo: str
    status: str
    incoming_tx_hash: str | None
    fragment_tx_id: str | None
    fragment_confirmed: bool
    error_message: str | None
    created_at: int
    expires_at: int
    paid_at: int | None
    completed_at: int | None
    is_admin_order: bool
    product_type: str = ProductType.STARS
    premium_months: int = 0
    invoice_chat_id: int | None = None
    invoice_message_id: int | None = None


@dataclass(slots=True)
class ShopSettings:
    markup_percent: Decimal
    shop_enabled: bool
    min_stars: int
    max_stars: int
    fragment_payment_method: str


@dataclass(slots=True)
class SalesStats:
    completed_orders: int
    pending_orders: int
    failed_orders: int
    total_stars_sold: int
    revenue_ton: Decimal
    revenue_usdt: Decimal
    cost_ton: Decimal
    total_premium_sold: int = 0


def _row_to_order(row: aiosqlite.Row) -> Order:
    keys = row.keys()
    return Order(
        id=int(row["id"]),
        order_uid=str(row["order_uid"]),
        user_id=int(row["user_id"]),
        recipient_username=str(row["recipient_username"]),
        stars_amount=int(row["stars_amount"]),
        pay_currency=str(row["pay_currency"]),
        pay_amount=Decimal(str(row["pay_amount"])),
        cost_ton=Decimal(str(row["cost_ton"])),
        markup_percent=Decimal(str(row["markup_percent"])),
        memo=str(row["memo"]),
        status=str(row["status"]),
        incoming_tx_hash=row["incoming_tx_hash"],
        fragment_tx_id=row["fragment_tx_id"],
        fragment_confirmed=bool(row["fragment_confirmed"]),
        error_message=row["error_message"],
        created_at=int(row["created_at"]),
        expires_at=int(row["expires_at"]),
        paid_at=int(row["paid_at"]) if row["paid_at"] is not None else None,
        completed_at=int(row["completed_at"]) if row["completed_at"] is not None else None,
        is_admin_order=bool(row["is_admin_order"]),
        product_type=str(row["product_type"]) if "product_type" in keys and row["product_type"] else ProductType.STARS,
        premium_months=int(row["premium_months"]) if "premium_months" in keys and row["premium_months"] is not None else 0,
        invoice_chat_id=int(row["invoice_chat_id"]) if "invoice_chat_id" in keys and row["invoice_chat_id"] is not None else None,
        invoice_message_id=int(row["invoice_message_id"]) if "invoice_message_id" in keys and row["invoice_message_id"] is not None else None,
    )


class Database:
    """Async SQLite repository for users, orders, and runtime shop settings."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._conn: aiosqlite.Connection | None = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not initialized. Call connect() first.")
        return self._conn

    async def connect(
        self,
        *,
        default_markup_percent: Decimal,
        default_min_stars: int,
        default_max_stars: int,
        default_fragment_payment_method: str,
    ) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA foreign_keys=ON;")
        await self._create_schema()
        await self._migrate_schema()
        await self._seed_defaults(
            default_markup_percent=default_markup_percent,
            default_min_stars=default_min_stars,
            default_max_stars=default_max_stars,
            default_fragment_payment_method=default_fragment_payment_method,
        )

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def _create_schema(self) -> None:
        await self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                last_seen_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_uid TEXT NOT NULL UNIQUE,
                user_id INTEGER NOT NULL,
                recipient_username TEXT NOT NULL,
                stars_amount INTEGER NOT NULL,
                product_type TEXT NOT NULL DEFAULT 'stars',
                premium_months INTEGER NOT NULL DEFAULT 0,
                pay_currency TEXT NOT NULL,
                pay_amount TEXT NOT NULL,
                cost_ton TEXT NOT NULL,
                markup_percent TEXT NOT NULL,
                memo TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL,
                incoming_tx_hash TEXT UNIQUE,
                fragment_tx_id TEXT,
                fragment_confirmed INTEGER NOT NULL DEFAULT 0,
                error_message TEXT,
                invoice_chat_id INTEGER,
                invoice_message_id INTEGER,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                paid_at INTEGER,
                completed_at INTEGER,
                is_admin_order INTEGER NOT NULL DEFAULT 0
            );

            CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
            CREATE INDEX IF NOT EXISTS idx_orders_user_id ON orders(user_id);
            CREATE INDEX IF NOT EXISTS idx_orders_memo ON orders(memo);
            """
        )
        await self.conn.commit()

    async def _migrate_schema(self) -> None:
        async with self.conn.execute("PRAGMA table_info(orders)") as cursor:
            rows = await cursor.fetchall()
        existing = {str(r["name"]) for r in rows}
        migrations = {
            "product_type": "ALTER TABLE orders ADD COLUMN product_type TEXT NOT NULL DEFAULT 'stars'",
            "premium_months": "ALTER TABLE orders ADD COLUMN premium_months INTEGER NOT NULL DEFAULT 0",
            "invoice_chat_id": "ALTER TABLE orders ADD COLUMN invoice_chat_id INTEGER",
            "invoice_message_id": "ALTER TABLE orders ADD COLUMN invoice_message_id INTEGER",
        }
        for col, ddl in migrations.items():
            if col not in existing:
                await self.conn.execute(ddl)
        await self.conn.commit()

    async def _seed_defaults(
        self,
        *,
        default_markup_percent: Decimal,
        default_min_stars: int,
        default_max_stars: int,
        default_fragment_payment_method: str,
    ) -> None:
        defaults = {
            "markup_percent": str(default_markup_percent),
            "shop_enabled": "1",
            "min_stars": str(default_min_stars),
            "max_stars": str(default_max_stars),
            "fragment_payment_method": default_fragment_payment_method,
        }
        for key, value in defaults.items():
            await self.conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                (key, value),
            )
        await self.conn.commit()

    async def upsert_user(self, user_id: int, username: str | None, full_name: str) -> None:
        now = int(time.time())
        await self.conn.execute(
            """
            INSERT INTO users(user_id, username, full_name, created_at, last_seen_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                full_name = excluded.full_name,
                last_seen_at = excluded.last_seen_at
            """,
            (user_id, username, full_name, now, now),
        )
        await self.conn.commit()

    async def get_shop_settings(self) -> ShopSettings:
        async with self.conn.execute("SELECT key, value FROM settings") as cursor:
            rows = await cursor.fetchall()
        raw = {str(r["key"]): str(r["value"]) for r in rows}
        return ShopSettings(
            markup_percent=Decimal(raw.get("markup_percent", "10")),
            shop_enabled=raw.get("shop_enabled", "1") == "1",
            min_stars=int(raw.get("min_stars", "50")),
            max_stars=int(raw.get("max_stars", "100000")),
            fragment_payment_method=raw.get("fragment_payment_method", "ton"),
        )

    async def set_setting(self, key: str, value: str) -> None:
        await self.conn.execute(
            """
            INSERT INTO settings(key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )
        await self.conn.commit()

    async def create_order(
        self,
        *,
        user_id: int,
        recipient_username: str,
        stars_amount: int,
        pay_currency: str,
        pay_amount: Decimal,
        cost_ton: Decimal,
        markup_percent: Decimal,
        ttl_minutes: int,
        is_admin_order: bool = False,
        initial_status: str = OrderStatus.PENDING,
        product_type: str = ProductType.STARS,
        premium_months: int = 0,
    ) -> Order:
        now = int(time.time())
        expires_at = now + ttl_minutes * 60
        last_exc: Exception | None = None
        for _ in range(3):
            token = secrets.token_hex(4).upper()
            order_uid = f"ORD-{token}"
            memo = f"STR{token}"
            try:
                cursor = await self.conn.execute(
                    """
                    INSERT INTO orders(
                        order_uid, user_id, recipient_username, stars_amount,
                        product_type, premium_months,
                        pay_currency, pay_amount, cost_ton, markup_percent,
                        memo, status, created_at, expires_at, is_admin_order
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        order_uid,
                        user_id,
                        recipient_username,
                        stars_amount,
                        product_type,
                        premium_months,
                        pay_currency,
                        str(pay_amount),
                        str(cost_ton),
                        str(markup_percent),
                        memo,
                        initial_status,
                        now,
                        expires_at,
                        int(is_admin_order),
                    ),
                )
                await self.conn.commit()
                created = await self.get_order(int(cursor.lastrowid))
                assert created is not None
                return created
            except aiosqlite.IntegrityError as exc:
                await self.conn.rollback()
                last_exc = exc
        raise RuntimeError(f"Could not generate unique order_uid/memo: {last_exc}")

    async def set_order_invoice_message(self, order_id: int, chat_id: int, message_id: int) -> None:
        await self.conn.execute(
            "UPDATE orders SET invoice_chat_id = ?, invoice_message_id = ? WHERE id = ?",
            (chat_id, message_id, order_id),
        )
        await self.conn.commit()

    async def get_order(self, order_id: int) -> Order | None:
        async with self.conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)) as cursor:
            row = await cursor.fetchone()
        return _row_to_order(row) if row else None

    async def get_order_by_uid(self, order_uid: str) -> Order | None:
        async with self.conn.execute("SELECT * FROM orders WHERE order_uid = ?", (order_uid,)) as cursor:
            row = await cursor.fetchone()
        return _row_to_order(row) if row else None

    async def list_pending_orders(self) -> list[Order]:
        async with self.conn.execute(
            "SELECT * FROM orders WHERE status = ? ORDER BY created_at ASC",
            (OrderStatus.PENDING,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [_row_to_order(r) for r in rows]

    async def list_user_orders(self, user_id: int, limit: int = 10) -> list[Order]:
        async with self.conn.execute(
            "SELECT * FROM orders WHERE user_id = ? AND is_admin_order = 0 ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        ) as cursor:
            rows = await cursor.fetchall()
        return [_row_to_order(r) for r in rows]

    async def list_orders_by_status(self, statuses: tuple[str, ...], limit: int = 20) -> list[Order]:
        placeholders = ", ".join("?" for _ in statuses)
        async with self.conn.execute(
            f"SELECT * FROM orders WHERE status IN ({placeholders}) ORDER BY created_at DESC LIMIT ?",
            (*statuses, limit),
        ) as cursor:
            rows = await cursor.fetchall()
        return [_row_to_order(r) for r in rows]

    async def list_recent_orders(self, limit: int = 15) -> list[Order]:
        async with self.conn.execute(
            "SELECT * FROM orders ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [_row_to_order(r) for r in rows]

    async def is_tx_hash_processed(self, tx_hash: str) -> bool:
        async with self.conn.execute(
            "SELECT 1 FROM orders WHERE incoming_tx_hash = ? LIMIT 1",
            (tx_hash,),
        ) as cursor:
            return (await cursor.fetchone()) is not None

    async def claim_order_for_fulfillment(self, order_id: int, incoming_tx_hash: str) -> bool:
        """Atomically transition a pending order to fulfilling, recording unique tx_hash."""
        now = int(time.time())
        try:
            cursor = await self.conn.execute(
                """
                UPDATE orders
                SET status = ?, incoming_tx_hash = ?, paid_at = ?
                WHERE id = ? AND status = ?
                """,
                (OrderStatus.FULFILLING, incoming_tx_hash, now, order_id, OrderStatus.PENDING),
            )
            await self.conn.commit()
            return cursor.rowcount == 1
        except aiosqlite.IntegrityError:
            await self.conn.rollback()
            return False

    async def claim_failed_order_for_retry(self, order_id: int) -> bool:
        """Atomically move a paid_failed order back to fulfilling for retry."""
        cursor = await self.conn.execute(
            """
            UPDATE orders
            SET status = ?, error_message = NULL
            WHERE id = ? AND status = ?
            """,
            (OrderStatus.FULFILLING, order_id, OrderStatus.PAID_FAILED),
        )
        await self.conn.commit()
        return cursor.rowcount == 1

    async def recover_interrupted_fulfilling(self) -> list[Order]:
        """Move orders left in ``fulfilling`` from a previous process run to ``paid_failed``."""
        async with self.conn.execute(
            "SELECT * FROM orders WHERE status = ? ORDER BY created_at ASC",
            (OrderStatus.FULFILLING,),
        ) as cursor:
            rows = await cursor.fetchall()
        if not rows:
            return []

        recovered: list[Order] = []
        for row in rows:
            order = _row_to_order(row)
            if order.fragment_tx_id:
                msg = (
                    f"Процесс бота был перезапущен после подписания транзакции "
                    f"(hash: {order.fragment_tx_id}). Проверьте статус на Fragment перед повтором!"
                )
            else:
                msg = "Процесс бота был перезапущен во время выполнения заказа. Нажмите «Повторить выкуп»."
            await self.conn.execute(
                "UPDATE orders SET status = ?, error_message = ? WHERE id = ? AND status = ?",
                (OrderStatus.PAID_FAILED, msg[:1000], order.id, OrderStatus.FULFILLING),
            )
            order.status = OrderStatus.PAID_FAILED
            order.error_message = msg[:1000]
            recovered.append(order)
        await self.conn.commit()
        return recovered

    async def mark_order_completed(
        self,
        order_id: int,
        *,
        fragment_tx_id: str,
        fragment_confirmed: bool,
        actual_cost_ton: Decimal | None = None,
    ) -> None:
        now = int(time.time())
        if actual_cost_ton is not None:
            await self.conn.execute(
                """
                UPDATE orders
                SET status = ?, fragment_tx_id = ?, fragment_confirmed = ?,
                    cost_ton = ?, completed_at = ?, error_message = NULL
                WHERE id = ?
                """,
                (
                    OrderStatus.COMPLETED,
                    fragment_tx_id,
                    int(fragment_confirmed),
                    str(actual_cost_ton),
                    now,
                    order_id,
                ),
            )
        else:
            await self.conn.execute(
                """
                UPDATE orders
                SET status = ?, fragment_tx_id = ?, fragment_confirmed = ?,
                    completed_at = ?, error_message = NULL
                WHERE id = ?
                """,
                (OrderStatus.COMPLETED, fragment_tx_id, int(fragment_confirmed), now, order_id),
            )
        await self.conn.commit()

    async def mark_order_manual_completed(self, order_id: int) -> bool:
        """Allow an admin to mark a paid_failed order as manually completed."""
        now = int(time.time())
        cursor = await self.conn.execute(
            """
            UPDATE orders
            SET status = ?,
                fragment_tx_id = COALESCE(fragment_tx_id, 'manual_admin'),
                fragment_confirmed = 1,
                completed_at = ?,
                error_message = NULL
            WHERE id = ? AND status = ?
            """,
            (OrderStatus.COMPLETED, now, order_id, OrderStatus.PAID_FAILED),
        )
        await self.conn.commit()
        return cursor.rowcount == 1

    async def mark_order_paid_failed(self, order_id: int, error_message: str) -> None:
        await self.conn.execute(
            """
            UPDATE orders
            SET status = ?, error_message = ?
            WHERE id = ?
            """,
            (OrderStatus.PAID_FAILED, error_message[:1000], order_id),
        )
        await self.conn.commit()

    async def update_order_fragment_tx(self, order_id: int, fragment_tx_id: str) -> None:
        """Persist signed Fragment transfer hash before broadcast in case process restarts."""
        await self.conn.execute(
            "UPDATE orders SET fragment_tx_id = ? WHERE id = ?",
            (fragment_tx_id, order_id),
        )
        await self.conn.commit()

    async def cancel_order(self, order_id: int, user_id: int) -> bool:
        cursor = await self.conn.execute(
            "UPDATE orders SET status = ? WHERE id = ? AND user_id = ? AND status = ?",
            (OrderStatus.CANCELLED, order_id, user_id, OrderStatus.PENDING),
        )
        await self.conn.commit()
        return cursor.rowcount == 1

    async def expire_stale_orders(self, now_ts: int | None = None) -> list[Order]:
        ts = now_ts if now_ts is not None else int(time.time())
        async with self.conn.execute(
            "SELECT * FROM orders WHERE status = ? AND expires_at <= ?",
            (OrderStatus.PENDING, ts),
        ) as cursor:
            rows = await cursor.fetchall()
        if not rows:
            return []
        ids = [int(r["id"]) for r in rows]
        placeholders = ", ".join("?" for _ in ids)
        await self.conn.execute(
            f"UPDATE orders SET status = ? WHERE id IN ({placeholders}) AND status = ?",
            (OrderStatus.EXPIRED, *ids, OrderStatus.PENDING),
        )
        await self.conn.commit()
        return [_row_to_order(r) for r in rows]

    async def get_stats(self) -> SalesStats:
        async with self.conn.execute(
            """
            SELECT status, product_type, pay_currency, pay_amount, cost_ton, stars_amount, is_admin_order
            FROM orders
            """
        ) as cursor:
            rows = await cursor.fetchall()

        completed_orders = 0
        pending_orders = 0
        failed_orders = 0
        total_stars_sold = 0
        total_premium_sold = 0
        revenue_ton = Decimal("0")
        revenue_usdt = Decimal("0")
        cost_ton = Decimal("0")

        for row in rows:
            status = str(row["status"])
            if status == OrderStatus.PENDING:
                pending_orders += 1
            elif status == OrderStatus.PAID_FAILED:
                failed_orders += 1
            elif status == OrderStatus.COMPLETED:
                completed_orders += 1
                if str(row["product_type"] or ProductType.STARS) == ProductType.PREMIUM:
                    total_premium_sold += 1
                else:
                    total_stars_sold += int(row["stars_amount"])
                cost_ton += Decimal(str(row["cost_ton"]))
                if not bool(row["is_admin_order"]):
                    amount = Decimal(str(row["pay_amount"]))
                    if row["pay_currency"] == "TON":
                        revenue_ton += amount
                    elif row["pay_currency"] == "USDT":
                        revenue_usdt += amount

        return SalesStats(
            completed_orders=completed_orders,
            pending_orders=pending_orders,
            failed_orders=failed_orders,
            total_stars_sold=total_stars_sold,
            revenue_ton=revenue_ton,
            revenue_usdt=revenue_usdt,
            cost_ton=cost_ton,
            total_premium_sold=total_premium_sold,
        )

    async def get_user_count(self) -> int:
        async with self.conn.execute("SELECT COUNT(*) AS cnt FROM users") as cursor:
            row = await cursor.fetchone()
        return int(row["cnt"]) if row else 0
