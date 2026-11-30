"""Async SQLite WAL database engine for ShopCrib."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import logging
from pathlib import Path
import re
from typing import Any
import uuid

import aiosqlite

from .const import (
    DEFAULT_WO_PATTERN,
    DEFAULT_WO_RESET_PERIOD,
    SCHEMA_VERSION,
    VALID_PART_CONDITIONS,
    VALID_PART_STATUSES,
    VALID_TOOL_STATUSES,
    VALID_USER_ROLES,
    VALID_WO_RESET_PERIODS,
    VALID_WO_STATUSES,
)

_LOGGER = logging.getLogger(__name__)

_SEQ_TOKEN_RE = re.compile(r"\{SEQ(?::(\d+))?\}", re.IGNORECASE)

SCHEMA_V1_SQL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS number_sequences (
    seq_key TEXT PRIMARY KEY,
    pattern TEXT NOT NULL,
    reset_period TEXT NOT NULL DEFAULT 'yearly',
    active_bucket TEXT NOT NULL,
    next_val INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shop_users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'tech',
    ha_user_id TEXT,
    pin_hash TEXT,
    badge_uid TEXT UNIQUE,
    cert_ref TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS locations (
    id TEXT PRIMARY KEY,
    parent_id TEXT REFERENCES locations(id) ON DELETE SET NULL,
    name TEXT NOT NULL,
    code TEXT UNIQUE,
    led_target TEXT,
    notes TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'general',
    uom TEXT NOT NULL DEFAULT 'ea',
    is_serialized INTEGER NOT NULL DEFAULT 0,
    min_qty REAL NOT NULL DEFAULT 0,
    reorder_qty REAL NOT NULL DEFAULT 0,
    unit_cost REAL NOT NULL DEFAULT 0,
    unit_price REAL NOT NULL DEFAULT 0,
    barcode TEXT,
    nfc_uid TEXT,
    supplier TEXT,
    supplier_pn TEXT,
    notes TEXT,
    archived INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_items_barcode ON items(barcode);
CREATE INDEX IF NOT EXISTS idx_items_nfc ON items(nfc_uid);

CREATE TABLE IF NOT EXISTS item_mpns (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    mpn TEXT NOT NULL,
    manufacturer TEXT NOT NULL DEFAULT '',
    min_qty REAL NOT NULL DEFAULT 0,
    supplier TEXT,
    supplier_pn TEXT,
    barcode TEXT,
    is_primary INTEGER NOT NULL DEFAULT 0,
    notes TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE(item_id, mpn, manufacturer)
);

CREATE INDEX IF NOT EXISTS idx_mpns_lookup ON item_mpns(mpn);
CREATE INDEX IF NOT EXISTS idx_mpns_item ON item_mpns(item_id);
CREATE INDEX IF NOT EXISTS idx_mpns_barcode ON item_mpns(barcode);

CREATE TABLE IF NOT EXISTS stock_lots (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    location_id TEXT REFERENCES locations(id) ON DELETE SET NULL,
    qty REAL NOT NULL DEFAULT 0,
    mpn TEXT,
    manufacturer TEXT,
    lot_number TEXT,
    mfg_date TEXT,
    exp_date TEXT,
    cert_ref TEXT,
    attachment_path TEXT,
    project_tag TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_lots_item ON stock_lots(item_id);
CREATE INDEX IF NOT EXISTS idx_lots_exp ON stock_lots(exp_date);

CREATE TABLE IF NOT EXISTS clients (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    company TEXT,
    email TEXT,
    phone TEXT,
    billing_address TEXT,
    tax_exempt INTEGER NOT NULL DEFAULT 0,
    notes TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    client_id TEXT REFERENCES clients(id) ON DELETE SET NULL,
    identifier TEXT NOT NULL,
    make TEXT,
    model TEXT,
    serial_vin TEXT,
    meter_type TEXT DEFAULT 'hours',
    meter_reading REAL,
    metadata_json TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS work_orders (
    id TEXT PRIMARY KEY,
    wo_number TEXT NOT NULL UNIQUE,
    client_id TEXT REFERENCES clients(id) ON DELETE SET NULL,
    asset_id TEXT REFERENCES assets(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    meter_in REAL,
    meter_out REAL,
    due_date TEXT,
    opened_at TEXT NOT NULL,
    closed_at TEXT,
    notes TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS serialized_parts (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    serial_num TEXT NOT NULL,
    mpn TEXT,
    manufacturer TEXT,
    location_id TEXT REFERENCES locations(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'in_stock',
    condition TEXT NOT NULL DEFAULT 'new',
    cert_ref TEXT,
    attachment_path TEXT,
    mfg_date TEXT,
    exp_date TEXT,
    tsn REAL,
    tso REAL,
    unit_cost REAL NOT NULL DEFAULT 0,
    installed_asset_id TEXT REFERENCES assets(id) ON DELETE SET NULL,
    installed_wo_id TEXT REFERENCES work_orders(id) ON DELETE SET NULL,
    installed_at TEXT,
    notes TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE(item_id, serial_num)
);

CREATE INDEX IF NOT EXISTS idx_sp_item ON serialized_parts(item_id);
CREATE INDEX IF NOT EXISTS idx_sp_sn ON serialized_parts(serial_num);
CREATE INDEX IF NOT EXISTS idx_sp_status ON serialized_parts(status);

CREATE TABLE IF NOT EXISTS tools (
    id TEXT PRIMARY KEY,
    tool_num TEXT NOT NULL UNIQUE,
    parent_tool_id TEXT REFERENCES tools(id) ON DELETE SET NULL,
    is_kit INTEGER NOT NULL DEFAULT 0,
    name TEXT NOT NULL,
    manufacturer TEXT,
    mpn TEXT,
    serial_num TEXT,
    consumable_sku TEXT,
    consumable_item_id TEXT REFERENCES items(id) ON DELETE SET NULL,
    barcode TEXT,
    nfc_uid TEXT,
    home_location_id TEXT REFERENCES locations(id) ON DELETE SET NULL,
    current_location_id TEXT REFERENCES locations(id) ON DELETE SET NULL,
    owner TEXT,
    home_base TEXT,
    status TEXT NOT NULL DEFAULT 'available',
    checked_out_by TEXT,
    checked_out_target TEXT,
    checked_out_asset_id TEXT REFERENCES assets(id) ON DELETE SET NULL,
    checked_out_wo_id TEXT REFERENCES work_orders(id) ON DELETE SET NULL,
    checked_out_at TEXT,
    cal_due_date TEXT,
    cal_interval_days INTEGER,
    cert_ref TEXT,
    notes TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tools_parent ON tools(parent_tool_id);
CREATE INDEX IF NOT EXISTS idx_tools_sn ON tools(serial_num);
CREATE INDEX IF NOT EXISTS idx_tools_status ON tools(status);

CREATE TABLE IF NOT EXISTS wo_tasks (
    id TEXT PRIMARY KEY,
    wo_id TEXT NOT NULL REFERENCES work_orders(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL DEFAULT 1,
    title TEXT NOT NULL,
    corrective_action TEXT,
    labor_hours REAL NOT NULL DEFAULT 0,
    labor_rate REAL NOT NULL DEFAULT 0,
    tech_name TEXT,
    signoff_meta TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS transactions (
    op_id TEXT PRIMARY KEY,
    item_id TEXT REFERENCES items(id) ON DELETE SET NULL,
    lot_id TEXT REFERENCES stock_lots(id) ON DELETE SET NULL,
    part_id TEXT REFERENCES serialized_parts(id) ON DELETE SET NULL,
    tool_id TEXT REFERENCES tools(id) ON DELETE SET NULL,
    wo_id TEXT REFERENCES work_orders(id) ON DELETE SET NULL,
    action TEXT NOT NULL,
    delta_qty REAL,
    user_name TEXT,
    notes TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS wo_parts (
    id TEXT PRIMARY KEY,
    wo_id TEXT NOT NULL REFERENCES work_orders(id) ON DELETE CASCADE,
    task_id TEXT REFERENCES wo_tasks(id) ON DELETE SET NULL,
    item_id TEXT NOT NULL REFERENCES items(id),
    lot_id TEXT REFERENCES stock_lots(id) ON DELETE SET NULL,
    part_id TEXT REFERENCES serialized_parts(id) ON DELETE SET NULL,
    qty REAL NOT NULL,
    unit_cost REAL NOT NULL DEFAULT 0,
    unit_price REAL NOT NULL DEFAULT 0,
    tx_op_id TEXT REFERENCES transactions(op_id)
);

CREATE TABLE IF NOT EXISTS invoices (
    id TEXT PRIMARY KEY,
    inv_number TEXT NOT NULL UNIQUE,
    wo_id TEXT REFERENCES work_orders(id) ON DELETE SET NULL,
    client_id TEXT REFERENCES clients(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    subtotal REAL NOT NULL DEFAULT 0,
    tax_rate REAL NOT NULL DEFAULT 0,
    tax_amount REAL NOT NULL DEFAULT 0,
    total REAL NOT NULL DEFAULT 0,
    amount_paid REAL NOT NULL DEFAULT 0,
    issued_date TEXT,
    due_date TEXT,
    pdf_path TEXT,
    notes TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reorder_dismissed (
    item_id TEXT PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
    dismissed_at TEXT NOT NULL
);
"""


def _utc_now() -> str:
    """Return ISO-8601 UTC timestamp."""
    return datetime.now(timezone.utc).isoformat()


def _hash_pin(pin: str) -> str:
    """Return SHA-256 digest for optional kiosk PIN verification."""
    return hashlib.sha256(pin.strip().encode("utf-8")).hexdigest()


def _period_bucket(reset_period: str, ref_date: date) -> str:
    """Compute the active reset bucket string for a sequence."""
    if reset_period == "yearly":
        return f"{ref_date.year:04d}"
    if reset_period == "monthly":
        return f"{ref_date.year:04d}-{ref_date.month:02d}"
    return "ALL"


def _render_number_pattern(pattern: str, seq_val: int, ref_date: date) -> str:
    """Format a sequence number using {YYYY}, {YY}, {MM}, {DD}, and {SEQ:N} tokens."""
    out = pattern.strip()
    replacements = {
        "{YYYY}": f"{ref_date.year:04d}",
        "{yyyy}": f"{ref_date.year:04d}",
        "{YY}": f"{ref_date.year % 100:02d}",
        "{yy}": f"{ref_date.year % 100:02d}",
        "{MM}": f"{ref_date.month:02d}",
        "{mm}": f"{ref_date.month:02d}",
        "{DD}": f"{ref_date.day:02d}",
        "{dd}": f"{ref_date.day:02d}",
    }
    for token, val in replacements.items():
        out = out.replace(token, val)

    def _seq_repl(match: re.Match[str]) -> str:
        width_str = match.group(1)
        width = int(width_str) if width_str else 0
        return f"{seq_val:0{width}d}" if width > 0 else str(seq_val)

    return _SEQ_TOKEN_RE.sub(_seq_repl, out).upper()


class ShopCribDatabase:
    """Async SQLite manager for a single ShopCrib instance."""

    def __init__(self, db_path: Path) -> None:
        """Initialize database path."""
        self._db_path = db_path
        self._conn: aiosqlite.Connection | None = None

    async def async_initialize(
        self,
        default_wo_pattern: str = DEFAULT_WO_PATTERN,
        default_wo_reset: str = DEFAULT_WO_RESET_PERIOD,
    ) -> None:
        """Open connection, enable WAL & foreign keys, and run migrations."""
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self._db_path))
        self._conn.row_factory = aiosqlite.Row

        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA synchronous=NORMAL;")
        await self._conn.execute("PRAGMA foreign_keys=ON;")

        async with self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_version'"
        ) as cur:
            has_ver_table = await cur.fetchone() is not None

        current_ver = 0
        if has_ver_table:
            async with self._conn.execute(
                "SELECT MAX(version) AS ver FROM schema_version"
            ) as cursor:
                row = await cursor.fetchone()
                current_ver = row["ver"] if row and row["ver"] is not None else 0

        if 0 < current_ver < 6:
            await self._async_migrate_tools_to_v6()

        await self._conn.executescript(SCHEMA_V1_SQL)

        if current_ver < 1:
            await self._conn.execute(
                "INSERT INTO schema_version (version, applied_at) VALUES (1, ?)",
                (_utc_now(),),
            )

        if current_ver < 2:
            async with self._conn.execute("PRAGMA table_info(items)") as cur:
                cols = {r["name"] for r in await cur.fetchall()}
            if "archived" not in cols:
                await self._conn.execute(
                    "ALTER TABLE items ADD COLUMN archived INTEGER NOT NULL DEFAULT 0"
                )
            await self._conn.execute(
                "INSERT INTO schema_version (version, applied_at) VALUES (2, ?)",
                (_utc_now(),),
            )

        if current_ver < 3:
            async with self._conn.execute("PRAGMA table_info(items)") as cur:
                item_cols = {r["name"] for r in await cur.fetchall()}
            if "is_serialized" not in item_cols:
                await self._conn.execute(
                    "ALTER TABLE items ADD COLUMN is_serialized INTEGER NOT NULL DEFAULT 0"
                )

            async with self._conn.execute("PRAGMA table_info(transactions)") as cur:
                tx_cols = {r["name"] for r in await cur.fetchall()}
            if "part_id" not in tx_cols:
                await self._conn.execute(
                    "ALTER TABLE transactions ADD COLUMN part_id TEXT REFERENCES serialized_parts(id) ON DELETE SET NULL"
                )

            async with self._conn.execute("PRAGMA table_info(wo_parts)") as cur:
                wop_cols = {r["name"] for r in await cur.fetchall()}
            if "part_id" not in wop_cols:
                await self._conn.execute(
                    "ALTER TABLE wo_parts ADD COLUMN part_id TEXT REFERENCES serialized_parts(id) ON DELETE SET NULL"
                )

            await self._conn.execute(
                "INSERT INTO schema_version (version, applied_at) VALUES (3, ?)",
                (_utc_now(),),
            )

        if current_ver < 4:
            async with self._conn.execute("PRAGMA table_info(stock_lots)") as cur:
                lot_cols = {r["name"] for r in await cur.fetchall()}
            if "mpn" not in lot_cols:
                await self._conn.execute("ALTER TABLE stock_lots ADD COLUMN mpn TEXT")
            if "manufacturer" not in lot_cols:
                await self._conn.execute(
                    "ALTER TABLE stock_lots ADD COLUMN manufacturer TEXT"
                )

            async with self._conn.execute("PRAGMA table_info(serialized_parts)") as cur:
                sp_cols = {r["name"] for r in await cur.fetchall()}
            if "mpn" not in sp_cols:
                await self._conn.execute(
                    "ALTER TABLE serialized_parts ADD COLUMN mpn TEXT"
                )
            if "manufacturer" not in sp_cols:
                await self._conn.execute(
                    "ALTER TABLE serialized_parts ADD COLUMN manufacturer TEXT"
                )

            await self._conn.execute(
                "INSERT INTO schema_version (version, applied_at) VALUES (4, ?)",
                (_utc_now(),),
            )

        if current_ver < 5:
            async with self._conn.execute("PRAGMA table_info(item_mpns)") as cur:
                mpn_cols = {r["name"] for r in await cur.fetchall()}
            if "min_qty" not in mpn_cols:
                await self._conn.execute(
                    "ALTER TABLE item_mpns ADD COLUMN min_qty REAL NOT NULL DEFAULT 0"
                )
            await self._conn.execute(
                "INSERT INTO schema_version (version, applied_at) VALUES (5, ?)",
                (_utc_now(),),
            )

        if current_ver < 6:
            await self._conn.execute(
                "INSERT INTO schema_version (version, applied_at) VALUES (6, ?)",
                (_utc_now(),),
            )

        if current_ver < 7:
            await self._conn.execute(
                "INSERT INTO schema_version (version, applied_at) VALUES (7, ?)",
                (_utc_now(),),
            )

        if current_ver < 8:
            await self._conn.execute(
                "INSERT INTO schema_version (version, applied_at) VALUES (8, ?)",
                (_utc_now(),),
            )

        # Ensure default Work Order number sequence row exists
        today_bucket = _period_bucket(default_wo_reset, date.today())
        await self._conn.execute(
            """
            INSERT OR IGNORE INTO number_sequences (
                seq_key, pattern, reset_period, active_bucket, next_val, updated_at
            ) VALUES ('work_order', ?, ?, ?, 1, ?)
            """,
            (default_wo_pattern, default_wo_reset, today_bucket, _utc_now()),
        )

        await self._conn.commit()
        _LOGGER.debug(
            "ShopCrib SQLite initialized at %s (v%s)", self._db_path, SCHEMA_VERSION
        )

    async def _async_migrate_tools_to_v6(self) -> None:
        """Rebuild legacy tools table so serial_num is optional and tool_num is the primary control number."""
        async with self.conn.execute("PRAGMA table_info(tools)") as cur:
            cols = {r["name"] for r in await cur.fetchall()}
        if not cols or "tool_num" in cols:
            return

        _LOGGER.info(
            "Migrating ShopCrib tools table to Schema v6 (Tool Control Numbers & Kits)"
        )
        await self.conn.execute("PRAGMA foreign_keys=OFF;")
        await self.conn.executescript(
            """
            CREATE TABLE tools_v6 (
                id TEXT PRIMARY KEY,
                tool_num TEXT NOT NULL UNIQUE,
                parent_tool_id TEXT REFERENCES tools_v6(id) ON DELETE SET NULL,
                is_kit INTEGER NOT NULL DEFAULT 0,
                name TEXT NOT NULL,
                manufacturer TEXT,
                mpn TEXT,
                serial_num TEXT,
                consumable_sku TEXT,
                consumable_item_id TEXT REFERENCES items(id) ON DELETE SET NULL,
                barcode TEXT,
                nfc_uid TEXT,
                home_location_id TEXT REFERENCES locations(id) ON DELETE SET NULL,
                current_location_id TEXT REFERENCES locations(id) ON DELETE SET NULL,
                owner TEXT,
                home_base TEXT,
                status TEXT NOT NULL DEFAULT 'available',
                checked_out_by TEXT,
                checked_out_target TEXT,
                checked_out_asset_id TEXT REFERENCES assets(id) ON DELETE SET NULL,
                checked_out_wo_id TEXT REFERENCES work_orders(id) ON DELETE SET NULL,
                checked_out_at TEXT,
                cal_due_date TEXT,
                cal_interval_days INTEGER,
                cert_ref TEXT,
                notes TEXT,
                updated_at TEXT NOT NULL
            );

            INSERT INTO tools_v6 (
                id, tool_num, is_kit, name, serial_num, consumable_item_id,
                barcode, nfc_uid, home_location_id, current_location_id,
                status, checked_out_by, checked_out_at,
                cal_due_date, cal_interval_days, cert_ref, notes, updated_at
            )
            SELECT
                id,
                COALESCE(NULLIF(serial_num, ''), 'TC-' || UPPER(SUBSTR(id, 1, 6))),
                0,
                name,
                serial_num,
                item_id,
                barcode,
                nfc_uid,
                location_id,
                location_id,
                status,
                checked_out_by,
                checked_out_at,
                cal_due_date,
                cal_interval_days,
                cert_ref,
                notes,
                updated_at
            FROM tools;

            DROP TABLE tools;
            ALTER TABLE tools_v6 RENAME TO tools;
            """
        )
        await self.conn.commit()
        await self.conn.execute("PRAGMA foreign_keys=ON;")

    async def async_close(self) -> None:
        """Close the SQLite connection cleanly."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        """Return active connection or raise if uninitialized."""
        if self._conn is None:
            raise RuntimeError("ShopCrib database is not initialized")
        return self._conn

    # ---------------------------------------------------------------------
    # Shop Users, Kiosk PINs & Permissions
    # ---------------------------------------------------------------------

    async def async_upsert_shop_user(
        self,
        *,
        username: str,
        display_name: str,
        role: str = "tech",
        pin: str | None = None,
        badge_uid: str | None = None,
        cert_ref: str | None = None,
        ha_user_id: str | None = None,
        active: bool = True,
    ) -> str:
        """Create or update a ShopCrib user/technician profile for multi-user kiosk & audit control."""
        now = _utc_now()
        uname = username.strip().lower()
        r_clean = role.strip().lower()
        if r_clean not in VALID_USER_ROLES:
            raise ValueError(
                f"Invalid role '{r_clean}'. Expected one of: {', '.join(VALID_USER_ROLES)}"
            )
        pin_digest = _hash_pin(pin) if pin and pin.strip() else None
        badge_clean = (
            badge_uid.strip().upper() if badge_uid and badge_uid.strip() else None
        )

        async with self.conn.execute(
            "SELECT id FROM shop_users WHERE username = ?", (uname,)
        ) as cur:
            row = await cur.fetchone()

        if row:
            uid = row["id"]
            await self.conn.execute(
                """
                UPDATE shop_users
                SET display_name = ?,
                    role = ?,
                    ha_user_id = COALESCE(?, ha_user_id),
                    pin_hash = COALESCE(?, pin_hash),
                    badge_uid = COALESCE(?, badge_uid),
                    cert_ref = COALESCE(?, cert_ref),
                    active = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    display_name.strip(),
                    r_clean,
                    ha_user_id,
                    pin_digest,
                    badge_clean,
                    cert_ref,
                    1 if active else 0,
                    now,
                    uid,
                ),
            )
        else:
            uid = str(uuid.uuid4())
            await self.conn.execute(
                """
                INSERT INTO shop_users (
                    id, username, display_name, role, ha_user_id,
                    pin_hash, badge_uid, cert_ref, active, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uid,
                    uname,
                    display_name.strip(),
                    r_clean,
                    ha_user_id,
                    pin_digest,
                    badge_clean,
                    cert_ref,
                    1 if active else 0,
                    now,
                ),
            )

        await self.conn.commit()
        return uid

    async def async_delete_shop_user(self, *, username: str) -> None:
        """Remove a ShopCrib user profile."""
        uname = username.strip().lower()
        cur = await self.conn.execute(
            "DELETE FROM shop_users WHERE username = ?", (uname,)
        )
        if cur.rowcount == 0:
            raise ValueError(f"Shop user '{uname}' was not found")
        await self.conn.commit()

    async def async_verify_admin_pin(
        self, username_or_name: str | None, pin: str | None
    ) -> bool:
        """Allow shared-kiosk admin elevation when a valid admin ShopCrib PIN is supplied."""
        if not username_or_name or not pin:
            return False
        key = username_or_name.strip().lower()
        digest = _hash_pin(pin)
        async with self.conn.execute(
            """
            SELECT id FROM shop_users
            WHERE active = 1
              AND role = 'admin'
              AND pin_hash = ?
              AND (username = ? OR LOWER(display_name) = ?)
            """,
            (digest, key, key),
        ) as cur:
            return await cur.fetchone() is not None

    async def _async_resolve_or_create_location(
        self, location_code: str | None, now: str
    ) -> str | None:
        """Look up or auto-create a location code and return location_id."""
        if not location_code:
            return None
        code_clean = location_code.strip().upper()
        async with self.conn.execute(
            "SELECT id FROM locations WHERE code = ?", (code_clean,)
        ) as cur:
            loc_row = await cur.fetchone()
            if loc_row:
                return loc_row["id"]
        loc_id = str(uuid.uuid4())
        await self.conn.execute(
            "INSERT INTO locations (id, name, code, updated_at) VALUES (?, ?, ?, ?)",
            (loc_id, code_clean, code_clean, now),
        )
        return loc_id

    async def _async_resolve_item_or_mpn(
        self, sku_or_mpn: str
    ) -> tuple[aiosqlite.Row, str | None, str | None]:
        """Resolve an internal SKU OR an alternate MPN to (item_row, matched_mpn, matched_mfg)."""
        code = sku_or_mpn.strip().upper()
        async with self.conn.execute(
            "SELECT * FROM items WHERE sku = ? AND archived = 0", (code,)
        ) as cur:
            item_row = await cur.fetchone()
            if item_row:
                return item_row, None, None

        async with self.conn.execute(
            """
            SELECT i.*, m.mpn AS matched_mpn, m.manufacturer AS matched_mfg
            FROM item_mpns m
            JOIN items i ON i.id = m.item_id
            WHERE m.mpn = ? AND i.archived = 0
            """,
            (code,),
        ) as cur:
            matches = await cur.fetchall()
            if not matches:
                raise ValueError(
                    f"SKU or Alternate MPN '{code}' does not exist in ShopCrib"
                )
            distinct_items = {r["id"] for r in matches}
            if len(distinct_items) > 1:
                skus = ", ".join(sorted({r["sku"] for r in matches}))
                raise ValueError(
                    f"Alternate MPN '{code}' is linked to multiple internal SKUs ({skus}); specify the exact internal SKU"
                )
            first = matches[0]
            return first, first["matched_mpn"], (first["matched_mfg"] or None)

    async def _async_refresh_reorder_dismissal(
        self, item_id: str, min_qty: float, is_serialized: bool
    ) -> float:
        """Compute current serviceable stock and clear dismissal only when pooled AND per-MPN minimums are satisfied."""
        if is_serialized:
            async with self.conn.execute(
                """
                SELECT COUNT(*) AS total FROM serialized_parts
                WHERE item_id = ?
                  AND status = 'in_stock'
                  AND condition IN ('new', 'overhauled', 'serviceable')
                """,
                (item_id,),
            ) as cur:
                total_qty = float((await cur.fetchone())["total"])
        else:
            async with self.conn.execute(
                "SELECT COALESCE(SUM(qty), 0) AS total FROM stock_lots WHERE item_id = ?",
                (item_id,),
            ) as cur:
                total_qty = float((await cur.fetchone())["total"])

        async with self.conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM item_mpns m
            WHERE m.item_id = ?
              AND m.min_qty > 0
              AND (
                  CASE WHEN ? = 1 THEN (
                      SELECT COUNT(*) FROM serialized_parts sp
                      WHERE sp.item_id = m.item_id
                        AND sp.status = 'in_stock'
                        AND sp.condition IN ('new', 'overhauled', 'serviceable')
                        AND UPPER(COALESCE(sp.mpn, '')) = m.mpn
                  ) ELSE (
                      SELECT COALESCE(SUM(l.qty), 0) FROM stock_lots l
                      WHERE l.item_id = m.item_id AND UPPER(COALESCE(l.mpn, '')) = m.mpn
                  ) END
              ) < m.min_qty
            """,
            (item_id, 1 if is_serialized else 0),
        ) as cur:
            mpn_shortages = (await cur.fetchone())["cnt"]

        if total_qty >= float(min_qty) and mpn_shortages == 0:
            await self.conn.execute(
                "DELETE FROM reorder_dismissed WHERE item_id = ?", (item_id,)
            )
        return total_qty

    # ---------------------------------------------------------------------
    # Catalog, Alternate MPNs, Merge / Un-Merge & Bench-Stock Operations
    # ---------------------------------------------------------------------

    async def async_upsert_item(
        self,
        *,
        sku: str,
        name: str,
        category: str = "general",
        uom: str = "ea",
        is_serialized: bool | None = None,
        min_qty: float = 0.0,
        reorder_qty: float = 0.0,
        unit_cost: float = 0.0,
        unit_price: float = 0.0,
        barcode: str | None = None,
        nfc_uid: str | None = None,
        supplier: str | None = None,
        supplier_pn: str | None = None,
        notes: str | None = None,
    ) -> str:
        """Create or update a master catalog SKU and return its item_id."""
        now = _utc_now()
        sku_clean = sku.strip().upper()

        async with self.conn.execute(
            "SELECT id, is_serialized FROM items WHERE sku = ?", (sku_clean,)
        ) as cur:
            existing = await cur.fetchone()

        if existing:
            item_id = existing["id"]
            ser_flag = (
                int(existing["is_serialized"])
                if is_serialized is None
                else (1 if is_serialized else 0)
            )
            await self.conn.execute(
                """
                UPDATE items
                SET name = ?, category = ?, uom = ?, is_serialized = ?,
                    min_qty = ?, reorder_qty = ?, unit_cost = ?, unit_price = ?,
                    barcode = COALESCE(?, barcode), nfc_uid = COALESCE(?, nfc_uid),
                    supplier = COALESCE(?, supplier), supplier_pn = COALESCE(?, supplier_pn),
                    notes = COALESCE(?, notes), archived = 0, updated_at = ?
                WHERE id = ?
                """,
                (
                    name,
                    category,
                    uom,
                    ser_flag,
                    min_qty,
                    reorder_qty,
                    unit_cost,
                    unit_price,
                    barcode,
                    nfc_uid,
                    supplier,
                    supplier_pn,
                    notes,
                    now,
                    item_id,
                ),
            )
        else:
            item_id = str(uuid.uuid4())
            ser_flag = 1 if is_serialized else 0
            await self.conn.execute(
                """
                INSERT INTO items (
                    id, sku, name, category, uom, is_serialized, min_qty, reorder_qty,
                    unit_cost, unit_price, barcode, nfc_uid, supplier,
                    supplier_pn, notes, archived, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    item_id,
                    sku_clean,
                    name,
                    category,
                    uom,
                    ser_flag,
                    min_qty,
                    reorder_qty,
                    unit_cost,
                    unit_price,
                    barcode,
                    nfc_uid,
                    supplier,
                    supplier_pn,
                    notes,
                    now,
                ),
            )

        await self.conn.execute(
            "UPDATE tools SET consumable_item_id = ? WHERE UPPER(COALESCE(consumable_sku, '')) = ?",
            (item_id, sku_clean),
        )

        await self.conn.commit()
        return item_id

    async def async_upsert_item_mpn(
        self,
        *,
        sku: str,
        mpn: str,
        manufacturer: str = "",
        min_qty: float | None = None,
        supplier: str | None = None,
        supplier_pn: str | None = None,
        barcode: str | None = None,
        is_primary: bool = False,
        notes: str | None = None,
    ) -> str:
        """Add or update an approved manufacturer P/N under an internal catalog SKU."""
        now = _utc_now()
        sku_clean = sku.strip().upper()
        mpn_clean = mpn.strip().upper()
        mfg_clean = manufacturer.strip()

        async with self.conn.execute(
            "SELECT id FROM items WHERE sku = ? AND archived = 0", (sku_clean,)
        ) as cur:
            item_row = await cur.fetchone()
            if not item_row:
                raise ValueError(
                    f"Active internal SKU '{sku_clean}' does not exist in ShopCrib"
                )
            item_id = item_row["id"]

        if is_primary:
            await self.conn.execute(
                "UPDATE item_mpns SET is_primary = 0 WHERE item_id = ?", (item_id,)
            )

        async with self.conn.execute(
            """
            SELECT id, min_qty FROM item_mpns
            WHERE item_id = ? AND mpn = ? AND LOWER(manufacturer) = LOWER(?)
            """,
            (item_id, mpn_clean, mfg_clean),
        ) as cur:
            existing = await cur.fetchone()

        if existing:
            mpn_id = existing["id"]
            eff_min = float(existing["min_qty"]) if min_qty is None else float(min_qty)
            await self.conn.execute(
                """
                UPDATE item_mpns
                SET manufacturer = ?,
                    min_qty = ?,
                    supplier = COALESCE(?, supplier),
                    supplier_pn = COALESCE(?, supplier_pn),
                    barcode = COALESCE(?, barcode),
                    is_primary = ?,
                    notes = COALESCE(?, notes),
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    mfg_clean,
                    eff_min,
                    supplier,
                    supplier_pn,
                    barcode,
                    1 if is_primary else 0,
                    notes,
                    now,
                    mpn_id,
                ),
            )
        else:
            mpn_id = str(uuid.uuid4())
            await self.conn.execute(
                """
                INSERT INTO item_mpns (
                    id, item_id, mpn, manufacturer, min_qty, supplier, supplier_pn,
                    barcode, is_primary, notes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mpn_id,
                    item_id,
                    mpn_clean,
                    mfg_clean,
                    float(min_qty or 0.0),
                    supplier,
                    supplier_pn,
                    barcode,
                    1 if is_primary else 0,
                    notes,
                    now,
                ),
            )

        await self.conn.commit()
        return mpn_id

    async def async_delete_item_mpn(
        self,
        *,
        sku: str,
        mpn: str,
        manufacturer: str | None = None,
    ) -> dict[str, Any]:
        """Remove an alternate MPN mapping from an internal SKU without moving stock."""
        sku_clean = sku.strip().upper()
        mpn_clean = mpn.strip().upper()

        async with self.conn.execute(
            "SELECT id FROM items WHERE sku = ?", (sku_clean,)
        ) as cur:
            item_row = await cur.fetchone()
            if not item_row:
                raise ValueError(f"SKU '{sku_clean}' does not exist")
            item_id = item_row["id"]

        if manufacturer is not None:
            cur = await self.conn.execute(
                "DELETE FROM item_mpns WHERE item_id = ? AND mpn = ? AND LOWER(manufacturer) = LOWER(?)",
                (item_id, mpn_clean, manufacturer.strip()),
            )
        else:
            cur = await self.conn.execute(
                "DELETE FROM item_mpns WHERE item_id = ? AND mpn = ?",
                (item_id, mpn_clean),
            )

        if cur.rowcount == 0:
            raise ValueError(f"MPN '{mpn_clean}' was not linked under SKU '{sku_clean}'")

        await self.conn.commit()
        return {"status": "ok", "sku": sku_clean, "deleted_mpn": mpn_clean}

    async def async_merge_items(
        self,
        *,
        source_sku: str,
        target_sku: str,
        source_manufacturer: str = "",
        keep_source_min_as_mpn_min: bool = False,
        user_name: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Merge source_sku into target_sku, preserving MPN provenance on all lots & serials."""
        now = _utc_now()
        src_clean = source_sku.strip().upper()
        tgt_clean = target_sku.strip().upper()
        mfg_clean = source_manufacturer.strip()

        if src_clean == tgt_clean:
            raise ValueError("Source SKU and Target SKU must be different")

        async with self.conn.execute(
            "SELECT * FROM items WHERE sku = ?", (src_clean,)
        ) as cur:
            src_item = await cur.fetchone()
            if not src_item:
                raise ValueError(f"Source SKU '{src_clean}' does not exist")

        async with self.conn.execute(
            "SELECT * FROM items WHERE sku = ? AND archived = 0", (tgt_clean,)
        ) as cur:
            tgt_item = await cur.fetchone()
            if not tgt_item:
                raise ValueError(f"Active Target SKU '{tgt_clean}' does not exist")

        if int(src_item["is_serialized"]) != int(tgt_item["is_serialized"]):
            raise ValueError(
                f"Cannot merge '{src_clean}' and '{tgt_clean}': one is serialized and the other is bulk bench stock"
            )

        src_id = src_item["id"]
        tgt_id = tgt_item["id"]

        if src_item["is_serialized"]:
            async with self.conn.execute(
                """
                SELECT s.serial_num FROM serialized_parts s
                JOIN serialized_parts t ON t.serial_num = s.serial_num
                WHERE s.item_id = ? AND t.item_id = ?
                """,
                (src_id, tgt_id),
            ) as cur:
                collision = await cur.fetchone()
                if collision:
                    raise ValueError(
                        f"Cannot merge: duplicate S/N '{collision['serial_num']}' exists under both SKUs"
                    )

        await self.conn.execute(
            """
            UPDATE stock_lots
            SET item_id = ?,
                mpn = COALESCE(mpn, ?),
                manufacturer = COALESCE(manufacturer, NULLIF(?, '')),
                updated_at = ?
            WHERE item_id = ?
            """,
            (tgt_id, src_clean, mfg_clean, now, src_id),
        )

        await self.conn.execute(
            """
            UPDATE serialized_parts
            SET item_id = ?,
                mpn = COALESCE(mpn, ?),
                manufacturer = COALESCE(manufacturer, NULLIF(?, '')),
                updated_at = ?
            WHERE item_id = ?
            """,
            (tgt_id, src_clean, mfg_clean, now, src_id),
        )

        await self.conn.execute(
            "UPDATE wo_parts SET item_id = ? WHERE item_id = ?", (tgt_id, src_id)
        )
        await self.conn.execute(
            "UPDATE transactions SET item_id = ? WHERE item_id = ?", (tgt_id, src_id)
        )
        await self.conn.execute(
            "UPDATE tools SET consumable_item_id = ?, consumable_sku = ? WHERE consumable_item_id = ?",
            (tgt_id, tgt_clean, src_id),
        )

        async with self.conn.execute(
            "SELECT * FROM item_mpns WHERE item_id = ?", (src_id,)
        ) as cur:
            src_mpns = await cur.fetchall()

        for m in src_mpns:
            await self.conn.execute(
                """
                INSERT OR IGNORE INTO item_mpns (
                    id, item_id, mpn, manufacturer, min_qty, supplier, supplier_pn,
                    barcode, is_primary, notes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    tgt_id,
                    m["mpn"],
                    m["manufacturer"],
                    m["min_qty"],
                    m["supplier"],
                    m["supplier_pn"],
                    m["barcode"],
                    m["notes"],
                    now,
                ),
            )

        mpn_min = float(src_item["min_qty"]) if keep_source_min_as_mpn_min else 0.0
        await self.conn.execute(
            """
            INSERT OR IGNORE INTO item_mpns (
                id, item_id, mpn, manufacturer, min_qty, supplier, supplier_pn,
                barcode, is_primary, notes, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                tgt_id,
                src_clean,
                mfg_clean,
                mpn_min,
                src_item["supplier"],
                src_item["supplier_pn"],
                src_item["barcode"],
                notes or f"Merged from SKU {src_clean}",
                now,
            ),
        )

        await self.conn.execute("DELETE FROM items WHERE id = ?", (src_id,))

        await self.conn.execute(
            """
            INSERT INTO transactions (op_id, item_id, action, user_name, notes, created_at)
            VALUES (?, ?, 'merge_items', ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                tgt_id,
                user_name,
                notes or f"Merged SKU {src_clean} into {tgt_clean}",
                now,
            ),
        )

        await self._async_refresh_reorder_dismissal(
            tgt_id, float(tgt_item["min_qty"]), bool(tgt_item["is_serialized"])
        )
        await self.conn.commit()
        return {"status": "ok", "merged_source": src_clean, "target_sku": tgt_clean}

    async def async_unmerge_mpn(
        self,
        *,
        parent_sku: str,
        mpn: str,
        new_sku: str | None = None,
        new_name: str | None = None,
        min_qty: float | None = None,
        reorder_qty: float = 0.0,
        move_matching_stock: bool = True,
        user_name: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Split an alternate MPN out of parent_sku into its own standalone SKU and move tagged lots/serials."""
        now = _utc_now()
        parent_clean = parent_sku.strip().upper()
        mpn_clean = mpn.strip().upper()
        split_sku = (new_sku or mpn_clean).strip().upper()

        async with self.conn.execute(
            "SELECT * FROM items WHERE sku = ?", (parent_clean,)
        ) as cur:
            parent_item = await cur.fetchone()
            if not parent_item:
                raise ValueError(f"Parent SKU '{parent_clean}' does not exist")

        async with self.conn.execute(
            "SELECT id FROM items WHERE sku = ?", (split_sku,)
        ) as cur:
            if await cur.fetchone():
                raise ValueError(
                    f"Cannot split into '{split_sku}': a catalog SKU with that code already exists"
                )

        parent_id = parent_item["id"]
        async with self.conn.execute(
            "SELECT * FROM item_mpns WHERE item_id = ? AND mpn = ? LIMIT 1",
            (parent_id, mpn_clean),
        ) as cur:
            mpn_row = await cur.fetchone()

        new_item_id = str(uuid.uuid4())
        mfg_prefix = (
            f" ({mpn_row['manufacturer']})"
            if mpn_row and mpn_row["manufacturer"]
            else ""
        )
        resolved_name = new_name or f"{parent_item['name']}{mfg_prefix}"
        eff_min = (
            float(min_qty)
            if min_qty is not None
            else (float(mpn_row["min_qty"]) if mpn_row else 0.0)
        )

        await self.conn.execute(
            """
            INSERT INTO items (
                id, sku, name, category, uom, is_serialized, min_qty, reorder_qty,
                unit_cost, unit_price, barcode, supplier, supplier_pn, notes, archived, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (
                new_item_id,
                split_sku,
                resolved_name,
                parent_item["category"],
                parent_item["uom"],
                parent_item["is_serialized"],
                eff_min,
                reorder_qty,
                parent_item["unit_cost"],
                parent_item["unit_price"],
                mpn_row["barcode"] if mpn_row else None,
                mpn_row["supplier"] if mpn_row else parent_item["supplier"],
                mpn_row["supplier_pn"] if mpn_row else None,
                notes or f"Split MPN {mpn_clean} from {parent_clean}",
                now,
            ),
        )

        if mpn_row:
            await self.conn.execute(
                """
                INSERT INTO item_mpns (
                    id, item_id, mpn, manufacturer, min_qty, supplier, supplier_pn,
                    barcode, is_primary, notes, updated_at
                ) VALUES (?, ?, ?, ?, 0, ?, ?, ?, 1, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    new_item_id,
                    mpn_clean,
                    mpn_row["manufacturer"],
                    mpn_row["supplier"],
                    mpn_row["supplier_pn"],
                    mpn_row["barcode"],
                    mpn_row["notes"],
                    now,
                ),
            )
            await self.conn.execute(
                "DELETE FROM item_mpns WHERE item_id = ? AND mpn = ?",
                (parent_id, mpn_clean),
            )

        moved_lots = 0
        moved_serials = 0
        if move_matching_stock:
            cur_lots = await self.conn.execute(
                "UPDATE stock_lots SET item_id = ?, updated_at = ? WHERE item_id = ? AND UPPER(mpn) = ?",
                (new_item_id, now, parent_id, mpn_clean),
            )
            moved_lots = cur_lots.rowcount

            cur_sp = await self.conn.execute(
                "UPDATE serialized_parts SET item_id = ?, updated_at = ? WHERE item_id = ? AND UPPER(mpn) = ?",
                (new_item_id, now, parent_id, mpn_clean),
            )
            moved_serials = cur_sp.rowcount

        await self.conn.execute(
            """
            INSERT INTO transactions (op_id, item_id, action, user_name, notes, created_at)
            VALUES (?, ?, 'unmerge_mpn', ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                new_item_id,
                user_name,
                notes
                or f"Split MPN {mpn_clean} from {parent_clean} -> {split_sku} (moved {moved_lots} lots, {moved_serials} serials)",
                now,
            ),
        )

        await self._async_refresh_reorder_dismissal(
            parent_id, float(parent_item["min_qty"]), bool(parent_item["is_serialized"])
        )
        await self._async_refresh_reorder_dismissal(
            new_item_id, eff_min, bool(parent_item["is_serialized"])
        )
        await self.conn.commit()
        return {
            "status": "ok",
            "parent_sku": parent_clean,
            "new_sku": split_sku,
            "moved_lots": moved_lots,
            "moved_serials": moved_serials,
        }

    async def async_adjust_stock(
        self,
        *,
        sku: str,
        delta_qty: float,
        mpn: str | None = None,
        manufacturer: str | None = None,
        op_id: str | None = None,
        lot_number: str | None = None,
        exp_date: str | None = None,
        cert_ref: str | None = None,
        location_code: str | None = None,
        wo_number: str | None = None,
        user_name: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Apply stock change: strict brand lock if MPN given; FEFO pooled cascade if only internal SKU given."""
        tx_id = op_id or str(uuid.uuid4())
        now = _utc_now()
        delta = float(delta_qty)
        if delta == 0:
            raise ValueError("delta_qty must be non-zero")

        async with self.conn.execute(
            "SELECT op_id FROM transactions WHERE op_id = ?", (tx_id,)
        ) as cur:
            if await cur.fetchone():
                return {"status": "duplicate_ignored", "op_id": tx_id}

        item_row, matched_mpn, matched_mfg = await self._async_resolve_item_or_mpn(sku)
        sku_clean = item_row["sku"]
        if item_row["is_serialized"]:
            raise ValueError(
                f"SKU '{sku_clean}' is tracked by serial number; use shopcrib.upsert_serialized_part instead of bulk adjust_stock"
            )
        item_id = item_row["id"]

        eff_mpn = mpn.strip().upper() if mpn else matched_mpn
        eff_mfg = manufacturer.strip() if manufacturer else matched_mfg
        if eff_mpn and not eff_mfg:
            async with self.conn.execute(
                "SELECT manufacturer FROM item_mpns WHERE item_id = ? AND mpn = ? LIMIT 1",
                (item_id, eff_mpn),
            ) as cur:
                m_row = await cur.fetchone()
                if m_row and m_row["manufacturer"]:
                    eff_mfg = m_row["manufacturer"]

        location_id = await self._async_resolve_or_create_location(location_code, now)

        wo_id: str | None = None
        if wo_number:
            async with self.conn.execute(
                "SELECT id FROM work_orders WHERE wo_number = ?",
                (wo_number.strip().upper(),),
            ) as cur:
                wo_row = await cur.fetchone()
                if wo_row:
                    wo_id = wo_row["id"]

        if delta > 0:
            if lot_number:
                async with self.conn.execute(
                    """
                    SELECT id, qty FROM stock_lots
                    WHERE item_id = ? AND lot_number = ?
                      AND UPPER(COALESCE(mpn, '')) = ?
                    """,
                    (item_id, lot_number, eff_mpn or ""),
                ) as cur:
                    lot_row = await cur.fetchone()
            else:
                async with self.conn.execute(
                    """
                    SELECT id, qty FROM stock_lots
                    WHERE item_id = ?
                      AND UPPER(COALESCE(mpn, '')) = ?
                      AND COALESCE(exp_date, '') = ?
                    ORDER BY updated_at DESC
                    LIMIT 1
                    """,
                    (item_id, eff_mpn or "", exp_date or ""),
                ) as cur:
                    lot_row = await cur.fetchone()

            if lot_row:
                lot_id = lot_row["id"]
                new_qty = float(lot_row["qty"]) + delta
                await self.conn.execute(
                    """
                    UPDATE stock_lots
                    SET qty = ?,
                        location_id = COALESCE(?, location_id),
                        mpn = COALESCE(?, mpn),
                        manufacturer = COALESCE(?, manufacturer),
                        exp_date = COALESCE(?, exp_date),
                        cert_ref = COALESCE(?, cert_ref),
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        new_qty,
                        location_id,
                        eff_mpn,
                        eff_mfg,
                        exp_date,
                        cert_ref,
                        now,
                        lot_id,
                    ),
                )
            else:
                lot_id = str(uuid.uuid4())
                await self.conn.execute(
                    """
                    INSERT INTO stock_lots (
                        id, item_id, location_id, qty, mpn, manufacturer,
                        lot_number, exp_date, cert_ref, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        lot_id,
                        item_id,
                        location_id,
                        delta,
                        eff_mpn,
                        eff_mfg,
                        lot_number,
                        exp_date,
                        cert_ref,
                        now,
                    ),
                )

            await self.conn.execute(
                """
                INSERT INTO transactions (
                    op_id, item_id, lot_id, wo_id, action, delta_qty, user_name, notes, created_at
                ) VALUES (?, ?, ?, ?, 'adjust_stock', ?, ?, ?, ?)
                """,
                (
                    tx_id,
                    item_id,
                    lot_id,
                    wo_id,
                    delta,
                    user_name,
                    notes or (f"Received +{delta:g} ({eff_mpn})" if eff_mpn else None),
                    now,
                ),
            )

        else:
            needed = abs(delta)

            if lot_number:
                query = "SELECT * FROM stock_lots WHERE item_id = ? AND lot_number = ? AND qty > 0"
                params: list[Any] = [item_id, lot_number]
                if eff_mpn:
                    query += " AND UPPER(COALESCE(mpn, '')) = ?"
                    params.append(eff_mpn)
                async with self.conn.execute(query, tuple(params)) as cur:
                    candidate_lots = await cur.fetchall()
            elif eff_mpn:
                async with self.conn.execute(
                    """
                    SELECT * FROM stock_lots
                    WHERE item_id = ? AND UPPER(COALESCE(mpn, '')) = ? AND qty > 0
                    ORDER BY CASE WHEN exp_date IS NULL THEN 1 ELSE 0 END, exp_date ASC, updated_at ASC
                    """,
                    (item_id, eff_mpn),
                ) as cur:
                    candidate_lots = await cur.fetchall()
            else:
                async with self.conn.execute(
                    """
                    SELECT * FROM stock_lots
                    WHERE item_id = ? AND qty > 0
                    ORDER BY CASE WHEN exp_date IS NULL THEN 1 ELSE 0 END, exp_date ASC, updated_at ASC
                    """,
                    (item_id,),
                ) as cur:
                    candidate_lots = await cur.fetchall()

            avail = sum(float(r["qty"]) for r in candidate_lots)
            if avail + 1e-9 < needed:
                if eff_mpn:
                    async with self.conn.execute(
                        """
                        SELECT COALESCE(SUM(qty), 0) AS other_qty FROM stock_lots
                        WHERE item_id = ? AND UPPER(COALESCE(mpn, '')) != ?
                        """,
                        (item_id, eff_mpn),
                    ) as cur:
                        other_qty = float((await cur.fetchone())["other_qty"])
                    brand_label = f"{eff_mfg} {eff_mpn}".strip() if eff_mfg else eff_mpn
                    other_hint = (
                        f" ({other_qty:g} additional available under other approved MPNs of {sku_clean})"
                        if other_qty > 0
                        else ""
                    )
                    raise ValueError(
                        f"Insufficient stock for MPN '{brand_label}': requested {needed:g}, have {avail:g} on shelf{other_hint}"
                    )
                if lot_number:
                    raise ValueError(
                        f"Insufficient stock in Lot '{lot_number}' for '{sku_clean}': requested {needed:g}, have {avail:g}"
                    )
                raise ValueError(
                    f"Insufficient pooled stock for '{sku_clean}': requested {needed:g}, have {avail:g} across all MPNs"
                )

            remaining = needed
            for idx, lot in enumerate(candidate_lots):
                if remaining <= 1e-9:
                    break
                lot_qty = float(lot["qty"])
                take = min(lot_qty, remaining)
                new_lot_qty = round(max(0.0, lot_qty - take), 6)
                remaining = round(remaining - take, 6)

                await self.conn.execute(
                    "UPDATE stock_lots SET qty = ?, updated_at = ? WHERE id = ?",
                    (new_lot_qty, now, lot["id"]),
                )

                leg_op_id = tx_id if idx == 0 else f"{tx_id}:{idx + 1}"
                mpn_tag = f"MPN {lot['mpn']}" if lot["mpn"] else "untagged stock"
                leg_note = (
                    f"{notes} ({mpn_tag})" if notes else f"Pulled -{take:g} from {mpn_tag}"
                )

                await self.conn.execute(
                    """
                    INSERT INTO transactions (
                        op_id, item_id, lot_id, wo_id, action, delta_qty, user_name, notes, created_at
                    ) VALUES (?, ?, ?, ?, 'adjust_stock', ?, ?, ?, ?)
                    """,
                    (
                        leg_op_id,
                        item_id,
                        lot["id"],
                        wo_id,
                        -take,
                        user_name,
                        leg_note,
                        now,
                    ),
                )

                if wo_id:
                    await self.conn.execute(
                        """
                        INSERT INTO wo_parts (
                            id, wo_id, item_id, lot_id, qty, unit_cost, unit_price, tx_op_id
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(uuid.uuid4()),
                            wo_id,
                            item_id,
                            lot["id"],
                            take,
                            float(item_row["unit_cost"]),
                            float(item_row["unit_price"]),
                            leg_op_id,
                        ),
                    )

        total_qty = await self._async_refresh_reorder_dismissal(
            item_id, float(item_row["min_qty"]), is_serialized=False
        )
        await self.conn.commit()
        return {
            "status": "ok",
            "op_id": tx_id,
            "sku": sku_clean,
            "mpn": eff_mpn,
            "total_qty": total_qty,
        }

    async def async_delete_item(
        self,
        *,
        sku: str,
        force_purge: bool = False,
        user_name: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Admin delete a SKU (archives if on past WOs or installed on an asset unless force_purge=True)."""
        now = _utc_now()
        sku_clean = sku.strip().upper()

        async with self.conn.execute(
            "SELECT id, name FROM items WHERE sku = ?", (sku_clean,)
        ) as cur:
            item_row = await cur.fetchone()
            if not item_row:
                raise ValueError(f"SKU '{sku_clean}' does not exist in ShopCrib")
            item_id = item_row["id"]
            item_name = item_row["name"]

        async with self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM wo_parts WHERE item_id = ?", (item_id,)
        ) as cur:
            wo_ref_count = (await cur.fetchone())["cnt"]

        async with self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM serialized_parts WHERE item_id = ? AND status = 'installed'",
            (item_id,),
        ) as cur:
            installed_count = (await cur.fetchone())["cnt"]

        if (wo_ref_count > 0 or installed_count > 0) and not force_purge:
            await self.conn.execute(
                "DELETE FROM stock_lots WHERE item_id = ?", (item_id,)
            )
            await self.conn.execute(
                "DELETE FROM serialized_parts WHERE item_id = ? AND status = 'in_stock'",
                (item_id,),
            )
            await self.conn.execute(
                "DELETE FROM reorder_dismissed WHERE item_id = ?", (item_id,)
            )
            await self.conn.execute(
                "UPDATE items SET archived = 1, min_qty = 0, updated_at = ? WHERE id = ?",
                (now, item_id),
            )
            mode = "archived_history_preserved"
        else:
            if force_purge and wo_ref_count > 0:
                await self.conn.execute(
                    "DELETE FROM wo_parts WHERE item_id = ?", (item_id,)
                )
            await self.conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
            mode = "hard_deleted"

        await self.conn.execute(
            """
            INSERT INTO transactions (op_id, item_id, action, user_name, notes, created_at)
            VALUES (?, NULL, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                f"delete_item:{mode}",
                user_name,
                notes or f"Deleted SKU {sku_clean} ({item_name})",
                now,
            ),
        )
        await self.conn.commit()
        return {"status": "ok", "sku": sku_clean, "mode": mode}

    # ---------------------------------------------------------------------
    # Serialized Parts / Rotables Operations
    # ---------------------------------------------------------------------

    async def async_upsert_serialized_part(
        self,
        *,
        sku: str,
        serial_num: str,
        mpn: str | None = None,
        manufacturer: str | None = None,
        condition: str = "new",
        status: str = "in_stock",
        location_code: str | None = None,
        cert_ref: str | None = None,
        mfg_date: str | None = None,
        exp_date: str | None = None,
        tsn: float | None = None,
        tso: float | None = None,
        unit_cost: float = 0.0,
        user_name: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Receive or update an individual serialized part (accepts internal SKU or linked MPN)."""
        now = _utc_now()
        sn_clean = serial_num.strip().upper()
        cond_clean = condition.strip().lower()
        status_clean = status.strip().lower()

        if cond_clean not in VALID_PART_CONDITIONS:
            raise ValueError(
                f"Invalid condition '{cond_clean}'. Expected one of: {', '.join(VALID_PART_CONDITIONS)}"
            )
        if status_clean not in VALID_PART_STATUSES:
            raise ValueError(
                f"Invalid part status '{status_clean}'. Expected one of: {', '.join(VALID_PART_STATUSES)}"
            )
        if status_clean == "installed" and cond_clean == "unserviceable":
            raise ValueError("Cannot mark an unserviceable serialized part as installed")

        item_row, matched_mpn, matched_mfg = await self._async_resolve_item_or_mpn(sku)
        sku_clean = item_row["sku"]
        item_id = item_row["id"]
        eff_mpn = mpn.strip().upper() if mpn else matched_mpn
        eff_mfg = manufacturer.strip() if manufacturer else matched_mfg

        if not item_row["is_serialized"]:
            async with self.conn.execute(
                "SELECT COALESCE(SUM(qty), 0) AS bulk_qty FROM stock_lots WHERE item_id = ?",
                (item_id,),
            ) as cur:
                bulk_qty = float((await cur.fetchone())["bulk_qty"])
            if bulk_qty > 0:
                raise ValueError(
                    f"SKU '{sku_clean}' currently holds {bulk_qty:g} bulk lot stock; cannot mix bulk lots and serialized units under the same SKU"
                )
            await self.conn.execute(
                "UPDATE items SET is_serialized = 1, updated_at = ? WHERE id = ?",
                (now, item_id),
            )

        location_id = await self._async_resolve_or_create_location(location_code, now)
        effective_cost = unit_cost if unit_cost > 0 else float(item_row["unit_cost"])

        async with self.conn.execute(
            "SELECT id FROM serialized_parts WHERE item_id = ? AND serial_num = ?",
            (item_id, sn_clean),
        ) as cur:
            existing = await cur.fetchone()

        if existing:
            part_id = existing["id"]
            await self.conn.execute(
                """
                UPDATE serialized_parts
                SET location_id = COALESCE(?, location_id),
                    mpn = COALESCE(?, mpn),
                    manufacturer = COALESCE(?, manufacturer),
                    status = ?,
                    condition = ?,
                    cert_ref = COALESCE(?, cert_ref),
                    mfg_date = COALESCE(?, mfg_date),
                    exp_date = COALESCE(?, exp_date),
                    tsn = COALESCE(?, tsn),
                    tso = COALESCE(?, tso),
                    unit_cost = CASE WHEN ? > 0 THEN ? ELSE unit_cost END,
                    notes = COALESCE(?, notes),
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    location_id,
                    eff_mpn,
                    eff_mfg,
                    status_clean,
                    cond_clean,
                    cert_ref,
                    mfg_date,
                    exp_date,
                    tsn,
                    tso,
                    unit_cost,
                    unit_cost,
                    notes,
                    now,
                    part_id,
                ),
            )
            action = "update_serialized_part"
        else:
            part_id = str(uuid.uuid4())
            await self.conn.execute(
                """
                INSERT INTO serialized_parts (
                    id, item_id, serial_num, mpn, manufacturer, location_id, status, condition,
                    cert_ref, mfg_date, exp_date, tsn, tso, unit_cost, notes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    part_id,
                    item_id,
                    sn_clean,
                    eff_mpn,
                    eff_mfg,
                    location_id,
                    status_clean,
                    cond_clean,
                    cert_ref,
                    mfg_date,
                    exp_date,
                    tsn,
                    tso,
                    effective_cost,
                    notes,
                    now,
                ),
            )
            action = "receive_serialized_part"

        await self.conn.execute(
            """
            INSERT INTO transactions (
                op_id, item_id, part_id, action, delta_qty, user_name, notes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                item_id,
                part_id,
                action,
                1.0 if action == "receive_serialized_part" else 0.0,
                user_name,
                notes or f"S/N {sn_clean} ({cond_clean} / {status_clean})",
                now,
            ),
        )

        serviceable_qty = await self._async_refresh_reorder_dismissal(
            item_id, float(item_row["min_qty"]), is_serialized=True
        )
        await self.conn.commit()
        return {
            "status": "ok",
            "part_id": part_id,
            "sku": sku_clean,
            "mpn": eff_mpn,
            "serial_num": sn_clean,
            "serviceable_in_stock": serviceable_qty,
        }

    async def async_set_serialized_part_status(
        self,
        *,
        sku: str,
        serial_num: str,
        status: str,
        condition: str | None = None,
        location_code: str | None = None,
        asset_identifier: str | None = None,
        wo_number: str | None = None,
        cert_ref: str | None = None,
        exp_date: str | None = None,
        tsn: float | None = None,
        tso: float | None = None,
        user_name: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Transition a serialized part across stock, installation on an asset/WO, repair, or core return."""
        now = _utc_now()
        sn_clean = serial_num.strip().upper()
        status_clean = status.strip().lower()
        cond_clean = condition.strip().lower() if condition else None

        if status_clean not in VALID_PART_STATUSES:
            raise ValueError(
                f"Invalid part status '{status_clean}'. Expected one of: {', '.join(VALID_PART_STATUSES)}"
            )
        if cond_clean and cond_clean not in VALID_PART_CONDITIONS:
            raise ValueError(
                f"Invalid condition '{cond_clean}'. Expected one of: {', '.join(VALID_PART_CONDITIONS)}"
            )

        item_row, matched_mpn, _ = await self._async_resolve_item_or_mpn(sku)
        sku_clean = item_row["sku"]
        item_id = item_row["id"]

        async with self.conn.execute(
            """
            SELECT id AS part_id, condition AS cur_cond, unit_cost AS sp_cost, mpn AS cur_mpn
            FROM serialized_parts
            WHERE item_id = ? AND serial_num = ?
            """,
            (item_id, sn_clean),
        ) as cur:
            row = await cur.fetchone()
            if not row:
                raise ValueError(
                    f"Serialized part '{sku_clean}' S/N '{sn_clean}' not found in ShopCrib"
                )

        if matched_mpn and row["cur_mpn"] and row["cur_mpn"].upper() != matched_mpn:
            raise ValueError(
                f"Brand mismatch: S/N '{sn_clean}' is MPN '{row['cur_mpn']}', not requested MPN '{matched_mpn}'"
            )

        part_id = row["part_id"]
        final_cond = cond_clean or row["cur_cond"]

        if status_clean == "installed" and final_cond in ("unserviceable", "as_removed"):
            raise ValueError(
                f"QC Lockout: Cannot install S/N '{sn_clean}' while condition is '{final_cond}'"
            )

        wo_id: str | None = None
        if wo_number:
            async with self.conn.execute(
                "SELECT id FROM work_orders WHERE wo_number = ?",
                (wo_number.strip().upper(),),
            ) as cur:
                wo_row = await cur.fetchone()
                if wo_row:
                    wo_id = wo_row["id"]

        asset_id: str | None = None
        if asset_identifier:
            ident_clean = asset_identifier.strip().upper()
            async with self.conn.execute(
                "SELECT id FROM assets WHERE identifier = ?", (ident_clean,)
            ) as cur:
                a_row = await cur.fetchone()
                if a_row:
                    asset_id = a_row["id"]
                else:
                    asset_id = str(uuid.uuid4())
                    await self.conn.execute(
                        "INSERT INTO assets (id, identifier, updated_at) VALUES (?, ?, ?)",
                        (asset_id, ident_clean, now),
                    )

        tx_id = str(uuid.uuid4())

        if status_clean == "installed":
            await self.conn.execute(
                """
                UPDATE serialized_parts
                SET status = 'installed',
                    condition = ?,
                    location_id = NULL,
                    installed_asset_id = COALESCE(?, installed_asset_id),
                    installed_wo_id = COALESCE(?, installed_wo_id),
                    installed_at = ?,
                    cert_ref = COALESCE(?, cert_ref),
                    exp_date = COALESCE(?, exp_date),
                    tsn = COALESCE(?, tsn),
                    tso = COALESCE(?, tso),
                    notes = COALESCE(?, notes),
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    final_cond,
                    asset_id,
                    wo_id,
                    now,
                    cert_ref,
                    exp_date,
                    tsn,
                    tso,
                    notes,
                    now,
                    part_id,
                ),
            )
        else:
            location_id = await self._async_resolve_or_create_location(
                location_code, now
            )
            await self.conn.execute(
                """
                UPDATE serialized_parts
                SET status = ?,
                    condition = ?,
                    location_id = COALESCE(?, location_id),
                    installed_asset_id = NULL,
                    installed_wo_id = NULL,
                    installed_at = NULL,
                    cert_ref = COALESCE(?, cert_ref),
                    exp_date = COALESCE(?, exp_date),
                    tsn = COALESCE(?, tsn),
                    tso = COALESCE(?, tso),
                    notes = COALESCE(?, notes),
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    status_clean,
                    final_cond,
                    location_id,
                    cert_ref,
                    exp_date,
                    tsn,
                    tso,
                    notes,
                    now,
                    part_id,
                ),
            )

        await self.conn.execute(
            """
            INSERT INTO transactions (
                op_id, item_id, part_id, wo_id, action, delta_qty, user_name, notes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tx_id,
                item_id,
                part_id,
                wo_id,
                f"part_status:{status_clean}:{final_cond}",
                -1.0 if status_clean == "installed" else 0.0,
                user_name,
                notes or f"S/N {sn_clean} -> {status_clean} ({final_cond})",
                now,
            ),
        )

        if status_clean == "installed" and wo_id:
            async with self.conn.execute(
                "SELECT id FROM wo_parts WHERE wo_id = ? AND part_id = ?",
                (wo_id, part_id),
            ) as cur:
                if not await cur.fetchone():
                    await self.conn.execute(
                        """
                        INSERT INTO wo_parts (
                            id, wo_id, item_id, part_id, qty, unit_cost, unit_price, tx_op_id
                        ) VALUES (?, ?, ?, ?, 1, ?, ?, ?)
                        """,
                        (
                            str(uuid.uuid4()),
                            wo_id,
                            item_id,
                            part_id,
                            float(row["sp_cost"]),
                            float(item_row["unit_price"]),
                            tx_id,
                        ),
                    )

        serviceable_qty = await self._async_refresh_reorder_dismissal(
            item_id, float(item_row["min_qty"]), is_serialized=True
        )
        await self.conn.commit()
        return {
            "status": "ok",
            "sku": sku_clean,
            "serial_num": sn_clean,
            "part_status": status_clean,
            "condition": final_cond,
            "serviceable_in_stock": serviceable_qty,
        }

    async def async_delete_serialized_part(
        self,
        *,
        sku: str,
        serial_num: str,
        force_purge: bool = False,
        user_name: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Admin scrap or permanently delete an individual serialized part."""
        now = _utc_now()
        sn_clean = serial_num.strip().upper()
        item_row, _, _ = await self._async_resolve_item_or_mpn(sku)
        sku_clean = item_row["sku"]
        item_id = item_row["id"]

        async with self.conn.execute(
            "SELECT id AS part_id FROM serialized_parts WHERE item_id = ? AND serial_num = ?",
            (item_id, sn_clean),
        ) as cur:
            row = await cur.fetchone()
            if not row:
                raise ValueError(
                    f"Serialized part '{sku_clean}' S/N '{sn_clean}' not found"
                )

        part_id = row["part_id"]

        async with self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM wo_parts WHERE part_id = ?", (part_id,)
        ) as cur:
            wo_refs = (await cur.fetchone())["cnt"]

        if wo_refs > 0 and not force_purge:
            await self.conn.execute(
                """
                UPDATE serialized_parts
                SET status = 'scrapped', condition = 'unserviceable',
                    location_id = NULL, installed_asset_id = NULL,
                    notes = COALESCE(?, notes), updated_at = ?
                WHERE id = ?
                """,
                (notes, now, part_id),
            )
            mode = "scrapped_wo_history_preserved"
            tx_part_id = part_id
        else:
            if force_purge and wo_refs > 0:
                await self.conn.execute(
                    "DELETE FROM wo_parts WHERE part_id = ?", (part_id,)
                )
            await self.conn.execute(
                "DELETE FROM serialized_parts WHERE id = ?", (part_id,)
            )
            mode = "hard_deleted"
            tx_part_id = None

        await self.conn.execute(
            """
            INSERT INTO transactions (op_id, item_id, part_id, action, user_name, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                item_id,
                tx_part_id,
                f"delete_serialized_part:{mode}",
                user_name,
                notes or f"Removed {sku_clean} S/N {sn_clean}",
                now,
            ),
        )
        await self._async_refresh_reorder_dismissal(
            item_id, float(item_row["min_qty"]), is_serialized=True
        )
        await self.conn.commit()
        return {"status": "ok", "sku": sku_clean, "serial_num": sn_clean, "mode": mode}

    # ---------------------------------------------------------------------
    # Tool Crib, Kits/Sub-Tools, Loaned Ownership, Locations & Calibrations
    # ---------------------------------------------------------------------

    async def _async_resolve_tool(self, tool_num_or_sn: str) -> aiosqlite.Row:
        """Resolve a tool by internal Tool Control Number (primary) or Serial Number (fallback)."""
        code = tool_num_or_sn.strip().upper()
        async with self.conn.execute(
            "SELECT * FROM tools WHERE tool_num = ?", (code,)
        ) as cur:
            row = await cur.fetchone()
            if row:
                return row

        async with self.conn.execute(
            "SELECT * FROM tools WHERE UPPER(COALESCE(serial_num, '')) = ?", (code,)
        ) as cur:
            matches = await cur.fetchall()
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                tnums = ", ".join(r["tool_num"] for r in matches)
                raise ValueError(
                    f"Multiple tools share serial '{code}' ({tnums}); specify exact tool_num"
                )
        raise ValueError(f"Tool Control # '{code}' was not found in ShopCrib")

    async def async_upsert_tool(
        self,
        *,
        tool_num: str,
        name: str,
        is_kit: bool = False,
        parent_tool_num: str | None = None,
        manufacturer: str | None = None,
        mpn: str | None = None,
        serial_num: str | None = None,
        consumable_sku: str | None = None,
        home_location_code: str | None = None,
        current_location_code: str | None = None,
        owner: str | None = None,
        home_base: str | None = None,
        cal_due_date: str | None = None,
        cal_interval_days: int | None = None,
        barcode: str | None = None,
        cert_ref: str | None = None,
        notes: str | None = None,
    ) -> str:
        """Register or update a tool, master kit, or sub-kit tool by internal Tool Control Number."""
        now = _utc_now()
        tn_clean = tool_num.strip().upper()
        sn_clean = (
            serial_num.strip().upper() if serial_num and serial_num.strip() else None
        )
        mpn_clean = mpn.strip().upper() if mpn and mpn.strip() else None
        mfg_clean = (
            manufacturer.strip() if manufacturer and manufacturer.strip() else None
        )
        cons_clean = (
            consumable_sku.strip().upper()
            if consumable_sku and consumable_sku.strip()
            else None
        )
        owner_clean = owner.strip() if owner and owner.strip() else None
        base_clean = (
            home_base.strip().upper() if home_base and home_base.strip() else None
        )

        parent_id: str | None = None
        if parent_tool_num and parent_tool_num.strip():
            p_clean = parent_tool_num.strip().upper()
            if p_clean == tn_clean:
                raise ValueError("A tool cannot be its own parent kit")
            async with self.conn.execute(
                "SELECT id FROM tools WHERE tool_num = ?", (p_clean,)
            ) as cur:
                p_row = await cur.fetchone()
                if not p_row:
                    raise ValueError(
                        f"Parent Kit '{p_clean}' does not exist; create the master kit first"
                    )
                parent_id = p_row["id"]
                await self.conn.execute(
                    "UPDATE tools SET is_kit = 1, updated_at = ? WHERE id = ?",
                    (now, parent_id),
                )

        cons_item_id: str | None = None
        if cons_clean:
            try:
                c_row, _, _ = await self._async_resolve_item_or_mpn(cons_clean)
                cons_item_id = c_row["id"]
            except ValueError:
                cons_item_id = None

        home_loc_id = await self._async_resolve_or_create_location(
            home_location_code, now
        )
        cur_loc_id = await self._async_resolve_or_create_location(
            current_location_code, now
        )

        async with self.conn.execute(
            "SELECT * FROM tools WHERE tool_num = ?", (tn_clean,)
        ) as cur:
            row = await cur.fetchone()

        if row:
            tool_id = row["id"]
            next_status = "available" if row["status"] == "retired" else row["status"]
            eff_home_loc = home_loc_id or row["home_location_id"]
            eff_cur_loc = cur_loc_id or row["current_location_id"] or eff_home_loc
            eff_is_kit = 1 if (is_kit or row["is_kit"]) else 0

            await self.conn.execute(
                """
                UPDATE tools
                SET parent_tool_id = COALESCE(?, parent_tool_id),
                    is_kit = ?,
                    name = ?,
                    manufacturer = COALESCE(?, manufacturer),
                    mpn = COALESCE(?, mpn),
                    serial_num = COALESCE(?, serial_num),
                    consumable_sku = COALESCE(?, consumable_sku),
                    consumable_item_id = COALESCE(?, consumable_item_id),
                    home_location_id = ?,
                    current_location_id = ?,
                    owner = COALESCE(?, owner),
                    home_base = COALESCE(?, home_base),
                    cal_due_date = COALESCE(?, cal_due_date),
                    cal_interval_days = COALESCE(?, cal_interval_days),
                    barcode = COALESCE(?, barcode),
                    cert_ref = COALESCE(?, cert_ref),
                    notes = COALESCE(?, notes),
                    status = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    parent_id,
                    eff_is_kit,
                    name,
                    mfg_clean,
                    mpn_clean,
                    sn_clean,
                    cons_clean,
                    cons_item_id,
                    eff_home_loc,
                    eff_cur_loc,
                    owner_clean,
                    base_clean,
                    cal_due_date,
                    cal_interval_days,
                    barcode,
                    cert_ref,
                    notes,
                    next_status,
                    now,
                    tool_id,
                ),
            )
        else:
            tool_id = str(uuid.uuid4())
            eff_cur_loc = cur_loc_id or home_loc_id
            await self.conn.execute(
                """
                INSERT INTO tools (
                    id, tool_num, parent_tool_id, is_kit, name, manufacturer, mpn,
                    serial_num, consumable_sku, consumable_item_id, barcode,
                    home_location_id, current_location_id, owner, home_base,
                    cal_due_date, cal_interval_days, cert_ref, notes, status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'available', ?)
                """,
                (
                    tool_id,
                    tn_clean,
                    parent_id,
                    1 if is_kit else 0,
                    name,
                    mfg_clean,
                    mpn_clean,
                    sn_clean,
                    cons_clean,
                    cons_item_id,
                    barcode,
                    home_loc_id,
                    eff_cur_loc,
                    owner_clean,
                    base_clean,
                    cal_due_date,
                    cal_interval_days,
                    cert_ref,
                    notes,
                    now,
                ),
            )

        await self.conn.commit()
        return tool_id

    async def async_set_tool_checkout(
        self,
        *,
        tool_num: str,
        checked_out: bool,
        user_name: str | None = None,
        target: str | None = None,
        wo_number: str | None = None,
        current_location_code: str | None = None,
        return_to_home_location: bool = True,
        cascade_subtools: bool = True,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Check a tool or kit out to a person + aircraft/vehicle/area, or check it back in."""
        now = _utc_now()
        row = await self._async_resolve_tool(tool_num)
        tool_id = row["id"]
        tn_clean = row["tool_num"]
        cur_status = row["status"]
        is_kit = bool(row["is_kit"])

        if checked_out:
            if cur_status in ("damaged", "lost", "out_for_cal", "retired"):
                raise ValueError(
                    f"Cannot check out '{tn_clean}': current status is '{cur_status}'"
                )

            subtools: list[aiosqlite.Row] = []
            if is_kit and cascade_subtools:
                async with self.conn.execute(
                    "SELECT * FROM tools WHERE parent_tool_id = ? AND status != 'retired'",
                    (tool_id,),
                ) as cur:
                    subtools = await cur.fetchall()
                down_subs = [
                    f"{s['tool_num']} ({s['status']})"
                    for s in subtools
                    if s["status"] in ("damaged", "lost", "out_for_cal")
                ]
                if down_subs:
                    raise ValueError(
                        f"Kit '{tn_clean}' cannot be checked out — incomplete/down sub-tools: {', '.join(down_subs)}"
                    )

            who = (user_name or "Shop Floor").strip()
            tgt_clean = target.strip() if target and target.strip() else None

            asset_id: str | None = None
            if tgt_clean:
                async with self.conn.execute(
                    "SELECT id FROM assets WHERE identifier = ?", (tgt_clean.upper(),)
                ) as cur:
                    a_row = await cur.fetchone()
                    if a_row:
                        asset_id = a_row["id"]

            wo_id: str | None = None
            if wo_number and wo_number.strip():
                async with self.conn.execute(
                    "SELECT id, asset_id FROM work_orders WHERE wo_number = ?",
                    (wo_number.strip().upper(),),
                ) as cur:
                    wo_row = await cur.fetchone()
                    if wo_row:
                        wo_id = wo_row["id"]
                        asset_id = asset_id or wo_row["asset_id"]

            cur_loc_id = await self._async_resolve_or_create_location(
                current_location_code, now
            )

            await self.conn.execute(
                """
                UPDATE tools
                SET status = 'checked_out',
                    checked_out_by = ?,
                    checked_out_target = ?,
                    checked_out_asset_id = ?,
                    checked_out_wo_id = ?,
                    checked_out_at = ?,
                    current_location_id = COALESCE(?, current_location_id),
                    updated_at = ?
                WHERE id = ?
                """,
                (who, tgt_clean, asset_id, wo_id, now, cur_loc_id, now, tool_id),
            )

            cascaded = 0
            for sub in subtools:
                if sub["status"] == "available":
                    await self.conn.execute(
                        """
                        UPDATE tools
                        SET status = 'checked_out',
                            checked_out_by = ?,
                            checked_out_target = ?,
                            checked_out_asset_id = ?,
                            checked_out_wo_id = ?,
                            checked_out_at = ?,
                            current_location_id = COALESCE(?, current_location_id),
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            who,
                            tgt_clean,
                            asset_id,
                            wo_id,
                            now,
                            cur_loc_id,
                            now,
                            sub["id"],
                        ),
                    )
                    cascaded += 1

            tgt_note = f" -> {tgt_clean}" if tgt_clean else ""
            await self.conn.execute(
                """
                INSERT INTO transactions (op_id, tool_id, wo_id, action, user_name, notes, created_at)
                VALUES (?, ?, ?, 'checkout_tool', ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    tool_id,
                    wo_id,
                    who,
                    notes or f"Checked out {tn_clean}{tgt_note}",
                    now,
                ),
            )
            await self.conn.commit()
            return {
                "status": "ok",
                "tool_num": tn_clean,
                "checked_out_by": who,
                "target": tgt_clean,
                "cascaded_subtools": cascaded,
            }

        if cur_status == "retired":
            raise ValueError(
                f"Tool '{tn_clean}' is retired; use set_tool_status to restore it"
            )

        override_loc_id = await self._async_resolve_or_create_location(
            current_location_code, now
        )
        next_loc_id = (
            override_loc_id
            if override_loc_id
            else (
                row["home_location_id"]
                if return_to_home_location
                else row["current_location_id"]
            )
        )

        kit_who = row["checked_out_by"]
        kit_target = row["checked_out_target"]

        await self.conn.execute(
            """
            UPDATE tools
            SET status = 'available',
                checked_out_by = NULL,
                checked_out_target = NULL,
                checked_out_asset_id = NULL,
                checked_out_wo_id = NULL,
                checked_out_at = NULL,
                current_location_id = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (next_loc_id, now, tool_id),
        )

        cascaded_in = 0
        if is_kit and cascade_subtools:
            async with self.conn.execute(
                "SELECT * FROM tools WHERE parent_tool_id = ? AND status = 'checked_out'",
                (tool_id,),
            ) as cur:
                out_subs = await cur.fetchall()
            for sub in out_subs:
                if (
                    sub["checked_out_by"] == kit_who
                    and sub["checked_out_target"] == kit_target
                ):
                    sub_loc = (
                        override_loc_id
                        if override_loc_id
                        else (
                            sub["home_location_id"]
                            if return_to_home_location
                            else sub["current_location_id"]
                        )
                    )
                    await self.conn.execute(
                        """
                        UPDATE tools
                        SET status = 'available',
                            checked_out_by = NULL,
                            checked_out_target = NULL,
                            checked_out_asset_id = NULL,
                            checked_out_wo_id = NULL,
                            checked_out_at = NULL,
                            current_location_id = ?,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (sub_loc, now, sub["id"]),
                    )
                    cascaded_in += 1

        await self.conn.execute(
            """
            INSERT INTO transactions (op_id, tool_id, action, user_name, notes, created_at)
            VALUES (?, ?, 'checkin_tool', ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                tool_id,
                user_name,
                notes or f"Checked in {tn_clean}",
                now,
            ),
        )
        await self.conn.commit()
        return {
            "status": "ok",
            "tool_num": tn_clean,
            "cascaded_subtools": cascaded_in,
        }

    async def async_set_tool_status(
        self,
        *,
        tool_num: str,
        status: str,
        current_location_code: str | None = None,
        cal_due_date: str | None = None,
        reset_cal_from_today: bool = False,
        cert_ref: str | None = None,
        user_name: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Set tool operational status (available, out_for_cal, damaged, lost, retired) & location."""
        now = _utc_now()
        status_clean = status.strip().lower()

        if status_clean not in VALID_TOOL_STATUSES:
            raise ValueError(
                f"Invalid tool status '{status_clean}'. Expected one of: {', '.join(VALID_TOOL_STATUSES)}"
            )

        row = await self._async_resolve_tool(tool_num)
        tool_id = row["id"]
        tn_clean = row["tool_num"]
        interval = row["cal_interval_days"]

        next_cal_date = cal_due_date
        if reset_cal_from_today and not next_cal_date:
            if interval and int(interval) > 0:
                next_cal_date = (
                    date.today() + timedelta(days=int(interval))
                ).isoformat()
            else:
                raise ValueError(
                    f"Tool '{tn_clean}' has no cal_interval_days configured to auto-calculate next due date"
                )

        cur_loc_id = await self._async_resolve_or_create_location(
            current_location_code, now
        )
        if status_clean == "available" and cur_loc_id is None:
            cur_loc_id = row["home_location_id"]

        if status_clean == "checked_out":
            await self.conn.execute(
                """
                UPDATE tools
                SET status = 'checked_out',
                    checked_out_by = COALESCE(?, checked_out_by, 'Shop Floor'),
                    checked_out_at = COALESCE(checked_out_at, ?),
                    current_location_id = COALESCE(?, current_location_id),
                    cal_due_date = COALESCE(?, cal_due_date),
                    cert_ref = COALESCE(?, cert_ref),
                    notes = COALESCE(?, notes),
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    user_name,
                    now,
                    cur_loc_id,
                    next_cal_date,
                    cert_ref,
                    notes,
                    now,
                    tool_id,
                ),
            )
        else:
            clear_notes = "" if status_clean == "available" and notes is None else None
            await self.conn.execute(
                """
                UPDATE tools
                SET status = ?,
                    checked_out_by = NULL,
                    checked_out_target = NULL,
                    checked_out_asset_id = NULL,
                    checked_out_wo_id = NULL,
                    checked_out_at = NULL,
                    current_location_id = COALESCE(?, current_location_id),
                    cal_due_date = COALESCE(?, cal_due_date),
                    cert_ref = COALESCE(?, cert_ref),
                    notes = CASE WHEN ? IS NOT NULL THEN ? ELSE COALESCE(?, notes) END,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    status_clean,
                    cur_loc_id,
                    next_cal_date,
                    cert_ref,
                    clear_notes,
                    clear_notes,
                    notes,
                    now,
                    tool_id,
                ),
            )

        await self.conn.execute(
            """
            INSERT INTO transactions (op_id, tool_id, action, user_name, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                tool_id,
                f"tool_status:{status_clean}",
                user_name,
                notes,
                now,
            ),
        )
        await self.conn.commit()
        return {
            "status": "ok",
            "tool_num": tn_clean,
            "tool_status": status_clean,
            "cal_due_date": next_cal_date or row["cal_due_date"],
        }

    async def async_delete_tool(
        self,
        *,
        tool_num: str,
        force_purge: bool = False,
        user_name: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Admin retire or permanently delete a tool/kit."""
        now = _utc_now()
        row = await self._async_resolve_tool(tool_num)
        tool_id = row["id"]
        tn_clean = row["tool_num"]
        tool_name = row["name"]

        if force_purge:
            await self.conn.execute("DELETE FROM tools WHERE id = ?", (tool_id,))
            mode = "hard_deleted"
            tx_tool_id = None
        else:
            await self.conn.execute(
                """
                UPDATE tools
                SET status = 'retired',
                    checked_out_by = NULL,
                    checked_out_target = NULL,
                    checked_out_asset_id = NULL,
                    checked_out_wo_id = NULL,
                    checked_out_at = NULL,
                    notes = COALESCE(?, notes),
                    updated_at = ?
                WHERE id = ?
                """,
                (notes, now, tool_id),
            )
            mode = "retired"
            tx_tool_id = tool_id

        await self.conn.execute(
            """
            INSERT INTO transactions (op_id, tool_id, action, user_name, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                tx_tool_id,
                f"delete_tool:{mode}",
                user_name,
                notes or f"Removed tool {tn_clean} ({tool_name})",
                now,
            ),
        )
        await self.conn.commit()
        return {"status": "ok", "tool_num": tn_clean, "mode": mode}

    # ---------------------------------------------------------------------
    # Work Order Numbering Sequences & Lifecycle Operations
    # ---------------------------------------------------------------------

    async def async_configure_wo_numbering(
        self,
        *,
        pattern: str | None = None,
        reset_period: str | None = None,
        next_seq: int | None = None,
        user_name: str | None = None,
    ) -> dict[str, Any]:
        """Configure Work Order auto-numbering pattern, reset period, and starting counter."""
        now = _utc_now()
        today = date.today()

        async with self.conn.execute(
            "SELECT * FROM number_sequences WHERE seq_key = 'work_order'"
        ) as cur:
            row = await cur.fetchone()

        eff_pattern = (
            pattern.strip()
            if pattern and pattern.strip()
            else (row["pattern"] if row else DEFAULT_WO_PATTERN)
        )
        if not _SEQ_TOKEN_RE.search(eff_pattern):
            raise ValueError(
                f"Pattern '{eff_pattern}' must contain a {{SEQ}} or {{SEQ:N}} token (e.g. '{{YYYY}}-{{SEQ:5}}')"
            )

        eff_reset = (
            reset_period.strip().lower()
            if reset_period and reset_period.strip()
            else (row["reset_period"] if row else DEFAULT_WO_RESET_PERIOD)
        )
        if eff_reset not in VALID_WO_RESET_PERIODS:
            raise ValueError(
                f"Invalid reset_period '{eff_reset}'. Expected one of: {', '.join(VALID_WO_RESET_PERIODS)}"
            )

        target_bucket = _period_bucket(eff_reset, today)
        if next_seq is not None:
            if int(next_seq) < 1:
                raise ValueError("next_seq must be >= 1")
            eff_next = int(next_seq)
        elif row:
            eff_next = 1 if row["active_bucket"] != target_bucket else int(row["next_val"])
        else:
            eff_next = 1

        await self.conn.execute(
            """
            INSERT INTO number_sequences (
                seq_key, pattern, reset_period, active_bucket, next_val, updated_at
            ) VALUES ('work_order', ?, ?, ?, ?, ?)
            ON CONFLICT(seq_key) DO UPDATE SET
                pattern = excluded.pattern,
                reset_period = excluded.reset_period,
                active_bucket = excluded.active_bucket,
                next_val = excluded.next_val,
                updated_at = excluded.updated_at
            """,
            (eff_pattern, eff_reset, target_bucket, eff_next, now),
        )

        preview = _render_number_pattern(eff_pattern, eff_next, today)
        if user_name:
            await self.conn.execute(
                """
                INSERT INTO transactions (op_id, action, user_name, notes, created_at)
                VALUES (?, 'configure_wo_numbering', ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    user_name,
                    f"Set WO numbering -> pattern='{eff_pattern}', reset='{eff_reset}', next={preview}",
                    now,
                ),
            )

        await self.conn.commit()
        return {
            "status": "ok",
            "pattern": eff_pattern,
            "reset_period": eff_reset,
            "next_seq": eff_next,
            "next_preview": preview,
        }

    async def _async_allocate_next_wo_number(self, now: str) -> str:
        """Atomically allocate the next unique Work Order number per shop configuration."""
        today = date.today()
        async with self.conn.execute(
            "SELECT * FROM number_sequences WHERE seq_key = 'work_order'"
        ) as cur:
            row = await cur.fetchone()

        pattern = row["pattern"] if row else DEFAULT_WO_PATTERN
        reset_period = row["reset_period"] if row else DEFAULT_WO_RESET_PERIOD
        bucket = _period_bucket(reset_period, today)
        candidate_seq = (
            int(row["next_val"])
            if (row and row["active_bucket"] == bucket)
            else 1
        )

        # Skip past any manually-created numbers that already occupy a slot
        while True:
            wo_candidate = _render_number_pattern(pattern, candidate_seq, today)
            async with self.conn.execute(
                "SELECT 1 FROM work_orders WHERE wo_number = ?", (wo_candidate,)
            ) as cur:
                if not await cur.fetchone():
                    break
            candidate_seq += 1

        await self.conn.execute(
            """
            INSERT INTO number_sequences (
                seq_key, pattern, reset_period, active_bucket, next_val, updated_at
            ) VALUES ('work_order', ?, ?, ?, ?, ?)
            ON CONFLICT(seq_key) DO UPDATE SET
                active_bucket = excluded.active_bucket,
                next_val = excluded.next_val,
                updated_at = excluded.updated_at
            """,
            (pattern, reset_period, bucket, candidate_seq + 1, now),
        )
        return wo_candidate

    async def async_create_work_order(
        self,
        *,
        title: str,
        wo_number: str | None = None,
        asset_identifier: str | None = None,
        client_name: str | None = None,
        due_date: str | None = None,
        user_name: str | None = None,
        notes: str | None = None,
    ) -> dict[str, str]:
        """Create a work order using auto-sequence numbering when wo_number is omitted/blank."""
        now = _utc_now()
        if wo_number and wo_number.strip():
            wo_clean = wo_number.strip().upper()
            async with self.conn.execute(
                "SELECT 1 FROM work_orders WHERE wo_number = ?", (wo_clean,)
            ) as cur:
                if await cur.fetchone():
                    raise ValueError(f"Work Order '{wo_clean}' already exists")
        else:
            wo_clean = await self._async_allocate_next_wo_number(now)

        client_id: str | None = None
        asset_id: str | None = None

        if client_name:
            async with self.conn.execute(
                "SELECT id FROM clients WHERE LOWER(name) = LOWER(?)",
                (client_name.strip(),),
            ) as cur:
                c_row = await cur.fetchone()
                if c_row:
                    client_id = c_row["id"]
                else:
                    client_id = str(uuid.uuid4())
                    await self.conn.execute(
                        "INSERT INTO clients (id, name, updated_at) VALUES (?, ?, ?)",
                        (client_id, client_name.strip(), now),
                    )

        if asset_identifier:
            ident_clean = asset_identifier.strip().upper()
            async with self.conn.execute(
                "SELECT id FROM assets WHERE identifier = ?", (ident_clean,)
            ) as cur:
                a_row = await cur.fetchone()
                if a_row:
                    asset_id = a_row["id"]
                else:
                    asset_id = str(uuid.uuid4())
                    await self.conn.execute(
                        "INSERT INTO assets (id, client_id, identifier, updated_at) VALUES (?, ?, ?, ?)",
                        (asset_id, client_id, ident_clean, now),
                    )

        wo_id = str(uuid.uuid4())
        await self.conn.execute(
            """
            INSERT INTO work_orders (
                id, wo_number, client_id, asset_id, title, status, due_date, opened_at, notes, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'open', ?, ?, ?, ?)
            """,
            (wo_id, wo_clean, client_id, asset_id, title, due_date, now, notes, now),
        )
        await self.conn.execute(
            """
            INSERT INTO transactions (op_id, wo_id, action, user_name, notes, created_at)
            VALUES (?, ?, 'create_work_order', ?, ?, ?)
            """,
            (str(uuid.uuid4()), wo_id, user_name, f"Opened {wo_clean}: {title}", now),
        )
        await self.conn.commit()
        return {"wo_id": wo_id, "wo_number": wo_clean}

    async def async_set_work_order_status(
        self,
        *,
        wo_number: str,
        status: str,
        meter_out: float | None = None,
        user_name: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Update Work Order status (open, in_progress, awaiting_parts, completed, cancelled)."""
        now = _utc_now()
        wo_clean = wo_number.strip().upper()
        st_clean = status.strip().lower()
        if st_clean not in VALID_WO_STATUSES:
            raise ValueError(
                f"Invalid WO status '{st_clean}'. Expected one of: {', '.join(VALID_WO_STATUSES)}"
            )

        async with self.conn.execute(
            "SELECT id FROM work_orders WHERE wo_number = ?", (wo_clean,)
        ) as cur:
            row = await cur.fetchone()
            if not row:
                raise ValueError(f"Work Order '{wo_clean}' not found")
            wo_id = row["id"]

        closed_at = now if st_clean in ("completed", "cancelled") else None
        await self.conn.execute(
            """
            UPDATE work_orders
            SET status = ?,
                meter_out = COALESCE(?, meter_out),
                closed_at = ?,
                notes = COALESCE(?, notes),
                updated_at = ?
            WHERE id = ?
            """,
            (st_clean, meter_out, closed_at, notes, now, wo_id),
        )
        await self.conn.execute(
            """
            INSERT INTO transactions (op_id, wo_id, action, user_name, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                wo_id,
                f"wo_status:{st_clean}",
                user_name,
                notes or f"{wo_clean} -> {st_clean}",
                now,
            ),
        )
        await self.conn.commit()
        return {"status": "ok", "wo_number": wo_clean, "wo_status": st_clean}

    async def async_set_reorder_dismissed(self, item_id: str, dismissed: bool) -> None:
        """Mark or unmark a low-stock item as ordered/completed in the HA Todo list."""
        if dismissed:
            await self.conn.execute(
                "INSERT OR REPLACE INTO reorder_dismissed (item_id, dismissed_at) VALUES (?, ?)",
                (item_id, _utc_now()),
            )
        else:
            await self.conn.execute(
                "DELETE FROM reorder_dismissed WHERE item_id = ?", (item_id,)
            )
        await self.conn.commit()

    # ---------------------------------------------------------------------
    # Summary Queries for HA Coordinator, Todo & Calendar
    # ---------------------------------------------------------------------

    async def async_get_summary(
        self, expiry_warn_days: int, cal_warn_days: int
    ) -> dict[str, Any]:
        """Compute lightweight operational metrics for Home Assistant entities."""
        today = date.today()
        exp_cutoff = (today + timedelta(days=expiry_warn_days)).isoformat()
        cal_cutoff = (today + timedelta(days=cal_warn_days)).isoformat()

        async with self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM items WHERE archived = 0"
        ) as cur:
            total_skus = (await cur.fetchone())["cnt"]

        async with self.conn.execute(
            """
            SELECT username, display_name, role, cert_ref, badge_uid,
                   CASE WHEN pin_hash IS NOT NULL THEN 1 ELSE 0 END AS has_pin
            FROM shop_users
            WHERE active = 1
            ORDER BY role ASC, display_name ASC
            """
        ) as cur:
            shop_users = [dict(r) for r in await cur.fetchall()]

        async with self.conn.execute(
            """
            SELECT m.id, i.sku, i.name, i.uom, i.is_serialized,
                   m.mpn, m.manufacturer, m.min_qty AS mpn_min_qty,
                   m.supplier, m.supplier_pn, m.is_primary,
                   CASE
                       WHEN i.is_serialized = 1 THEN (
                           SELECT COUNT(*) FROM serialized_parts sp
                           WHERE sp.item_id = i.id
                             AND sp.status = 'in_stock'
                             AND sp.condition IN ('new', 'overhauled', 'serviceable')
                             AND UPPER(COALESCE(sp.mpn, '')) = m.mpn
                       )
                       ELSE (
                           SELECT COALESCE(SUM(l.qty), 0) FROM stock_lots l
                           WHERE l.item_id = i.id AND UPPER(COALESCE(l.mpn, '')) = m.mpn
                       )
                   END AS mpn_qty,
                   CASE
                       WHEN i.is_serialized = 1 THEN (
                           SELECT COUNT(*) FROM serialized_parts sp2
                           WHERE sp2.item_id = i.id
                             AND sp2.status = 'in_stock'
                             AND sp2.condition IN ('new', 'overhauled', 'serviceable')
                       )
                       ELSE (
                           SELECT COALESCE(SUM(l2.qty), 0) FROM stock_lots l2
                           WHERE l2.item_id = i.id
                       )
                   END AS pooled_qty
            FROM item_mpns m
            JOIN items i ON i.id = m.item_id
            WHERE i.archived = 0
            ORDER BY i.sku ASC, m.is_primary DESC, m.mpn ASC
            """
        ) as cur:
            mpn_xrefs = [dict(r) for r in await cur.fetchall()]

        async with self.conn.execute(
            """
            WITH item_rollup AS (
                SELECT
                    i.id,
                    i.sku,
                    i.name,
                    i.uom,
                    i.is_serialized,
                    i.min_qty,
                    i.reorder_qty,
                    i.supplier,
                    i.supplier_pn,
                    (
                        SELECT GROUP_CONCAT(
                            CASE WHEN m.manufacturer != '' THEN m.manufacturer || ' ' || m.mpn ELSE m.mpn END,
                            ', '
                        )
                        FROM item_mpns m WHERE m.item_id = i.id
                    ) AS alt_mpns,
                    (
                        SELECT GROUP_CONCAT(
                            (CASE WHEN m.manufacturer != '' THEN m.manufacturer || ' ' || m.mpn ELSE m.mpn END)
                            || ' (' || CAST(ROUND(
                                CASE WHEN i.is_serialized = 1 THEN (
                                    SELECT COUNT(*) FROM serialized_parts sp
                                    WHERE sp.item_id = i.id
                                      AND sp.status = 'in_stock'
                                      AND sp.condition IN ('new', 'overhauled', 'serviceable')
                                      AND UPPER(COALESCE(sp.mpn, '')) = m.mpn
                                ) ELSE (
                                    SELECT COALESCE(SUM(l.qty), 0) FROM stock_lots l
                                    WHERE l.item_id = i.id AND UPPER(COALESCE(l.mpn, '')) = m.mpn
                                ) END, 2
                            ) AS TEXT) || '/' || CAST(ROUND(m.min_qty, 2) AS TEXT) || ')',
                            ', '
                        )
                        FROM item_mpns m
                        WHERE m.item_id = i.id
                          AND m.min_qty > 0
                          AND (
                              CASE WHEN i.is_serialized = 1 THEN (
                                  SELECT COUNT(*) FROM serialized_parts sp
                                  WHERE sp.item_id = i.id
                                    AND sp.status = 'in_stock'
                                    AND sp.condition IN ('new', 'overhauled', 'serviceable')
                                    AND UPPER(COALESCE(sp.mpn, '')) = m.mpn
                              ) ELSE (
                                  SELECT COALESCE(SUM(l.qty), 0) FROM stock_lots l
                                  WHERE l.item_id = i.id AND UPPER(COALESCE(l.mpn, '')) = m.mpn
                              ) END
                          ) < m.min_qty
                    ) AS mpn_shortages,
                    CASE
                        WHEN i.is_serialized = 1 THEN (
                            SELECT COUNT(*) FROM serialized_parts sp
                            WHERE sp.item_id = i.id
                              AND sp.status = 'in_stock'
                              AND sp.condition IN ('new', 'overhauled', 'serviceable')
                        )
                        ELSE (
                            SELECT COALESCE(SUM(l.qty), 0) FROM stock_lots l
                            WHERE l.item_id = i.id
                        )
                    END AS current_qty,
                    CASE WHEN rd.item_id IS NOT NULL THEN 1 ELSE 0 END AS is_dismissed
                FROM items i
                LEFT JOIN reorder_dismissed rd ON rd.item_id = i.id
                WHERE i.archived = 0
            )
            SELECT * FROM item_rollup
            WHERE (min_qty > 0 AND current_qty < min_qty)
               OR mpn_shortages IS NOT NULL
            ORDER BY sku ASC
            """
        ) as cur:
            low_stock = [dict(r) for r in await cur.fetchall()]

        async with self.conn.execute(
            """
            SELECT l.id, i.sku, i.name, l.mpn, l.lot_number, l.qty, l.exp_date
            FROM stock_lots l
            JOIN items i ON i.id = l.item_id
            WHERE i.archived = 0 AND l.qty > 0 AND l.exp_date IS NOT NULL AND l.exp_date <= ?
            UNION ALL
            SELECT sp.id, i.sku, i.name, sp.mpn, ('S/N ' || sp.serial_num) AS lot_number, 1 AS qty, sp.exp_date
            FROM serialized_parts sp
            JOIN items i ON i.id = sp.item_id
            WHERE i.archived = 0
              AND sp.status IN ('in_stock', 'reserved', 'installed')
              AND sp.exp_date IS NOT NULL
              AND sp.exp_date <= ?
            ORDER BY exp_date ASC
            """,
            (exp_cutoff, exp_cutoff),
        ) as cur:
            expiring_lots = [dict(r) for r in await cur.fetchall()]

        async with self.conn.execute(
            """
            SELECT sp.id, i.sku, i.name, sp.serial_num, sp.mpn, sp.manufacturer,
                   sp.condition, sp.status, sp.cert_ref, sp.exp_date, sp.tsn, sp.tso,
                   loc.code AS location_code
            FROM serialized_parts sp
            JOIN items i ON i.id = sp.item_id
            LEFT JOIN locations loc ON loc.id = sp.location_id
            WHERE i.archived = 0
              AND sp.status IN ('in_stock', 'reserved')
              AND sp.condition IN ('new', 'overhauled', 'serviceable')
            ORDER BY i.sku ASC, sp.serial_num ASC
            """
        ) as cur:
            serialized_in_stock = [dict(r) for r in await cur.fetchall()]

        async with self.conn.execute(
            """
            SELECT sp.id, i.sku, i.name, sp.serial_num, sp.mpn, sp.condition, sp.cert_ref,
                   a.identifier AS asset, w.wo_number, sp.installed_at
            FROM serialized_parts sp
            JOIN items i ON i.id = sp.item_id
            LEFT JOIN assets a ON a.id = sp.installed_asset_id
            LEFT JOIN work_orders w ON w.id = sp.installed_wo_id
            WHERE sp.status = 'installed'
            ORDER BY sp.installed_at DESC
            """
        ) as cur:
            serialized_installed = [dict(r) for r in await cur.fetchall()]

        async with self.conn.execute(
            """
            SELECT sp.id, i.sku, i.name, sp.serial_num, sp.mpn, sp.status, sp.condition,
                   loc.code AS location_code, sp.notes, sp.updated_at
            FROM serialized_parts sp
            JOIN items i ON i.id = sp.item_id
            LEFT JOIN locations loc ON loc.id = sp.location_id
            WHERE sp.status = 'out_for_repair'
               OR (sp.status IN ('in_stock', 'reserved') AND sp.condition IN ('unserviceable', 'as_removed'))
            ORDER BY sp.updated_at DESC
            """
        ) as cur:
            quarantine_parts = [dict(r) for r in await cur.fetchall()]

        async with self.conn.execute(
            """
            SELECT t.id, t.tool_num, pt.tool_num AS parent_tool_num, t.is_kit,
                   t.name, t.manufacturer, t.mpn, t.serial_num, t.consumable_sku,
                   hl.code AS home_loc, cl.code AS current_loc,
                   t.owner, t.home_base, t.status,
                   t.checked_out_by, t.checked_out_target, w.wo_number, t.checked_out_at,
                   t.cal_due_date, t.notes
            FROM tools t
            LEFT JOIN tools pt ON pt.id = t.parent_tool_id
            LEFT JOIN locations hl ON hl.id = t.home_location_id
            LEFT JOIN locations cl ON cl.id = t.current_location_id
            LEFT JOIN work_orders w ON w.id = t.checked_out_wo_id
            WHERE t.status != 'retired'
            ORDER BY COALESCE(pt.tool_num, t.tool_num) ASC, t.is_kit DESC, t.tool_num ASC
            """
        ) as cur:
            all_active_tools = [dict(r) for r in await cur.fetchall()]

        checked_out_tools = [
            t for t in all_active_tools if t["status"] == "checked_out"
        ]
        unavailable_tools = [
            t
            for t in all_active_tools
            if t["status"] in ("out_for_cal", "damaged", "lost")
        ]
        loaned_tools = [t for t in all_active_tools if t["owner"] or t["home_base"]]
        displaced_tools = [
            t
            for t in all_active_tools
            if t["status"] == "available"
            and t["home_loc"]
            and t["current_loc"]
            and t["home_loc"] != t["current_loc"]
        ]

        async with self.conn.execute(
            """
            SELECT id, tool_num, name, serial_num, status, cal_due_date
            FROM tools
            WHERE status NOT IN ('retired', 'lost', 'out_for_cal')
              AND cal_due_date IS NOT NULL
              AND cal_due_date <= ?
            ORDER BY cal_due_date ASC
            """,
            (cal_cutoff,),
        ) as cur:
            calibrations_due = [dict(r) for r in await cur.fetchall()]

        async with self.conn.execute(
            """
            SELECT w.id, w.wo_number, w.title, w.status, w.due_date, a.identifier AS asset
            FROM work_orders w
            LEFT JOIN assets a ON a.id = w.asset_id
            WHERE w.status IN ('open', 'in_progress', 'awaiting_parts')
            ORDER BY w.opened_at DESC
            """
        ) as cur:
            active_wos = [dict(r) for r in await cur.fetchall()]

        # Compute live preview of the next auto-generated Work Order number
        async with self.conn.execute(
            "SELECT * FROM number_sequences WHERE seq_key = 'work_order'"
        ) as cur:
            seq_row = await cur.fetchone()
        wo_pattern = seq_row["pattern"] if seq_row else DEFAULT_WO_PATTERN
        wo_reset = seq_row["reset_period"] if seq_row else DEFAULT_WO_RESET_PERIOD
        cur_bucket = _period_bucket(wo_reset, today)
        wo_next_seq = (
            int(seq_row["next_val"])
            if (seq_row and seq_row["active_bucket"] == cur_bucket)
            else 1
        )
        next_wo_preview = _render_number_pattern(wo_pattern, wo_next_seq, today)

        async with self.conn.execute(
            """
            SELECT COUNT(*) AS cnt, COALESCE(SUM(total - amount_paid), 0) AS balance
            FROM invoices
            WHERE status IN ('sent', 'partial')
            """
        ) as cur:
            inv_row = await cur.fetchone()

        return {
            "total_skus": total_skus,
            "shop_users": shop_users,
            "mpn_xrefs": mpn_xrefs,
            "low_stock": low_stock,
            "expiring_lots": expiring_lots,
            "serialized_in_stock": serialized_in_stock,
            "serialized_installed": serialized_installed,
            "quarantine_parts": quarantine_parts,
            "total_tools": len(all_active_tools),
            "tool_roster": all_active_tools,
            "checked_out_tools": checked_out_tools,
            "unavailable_tools": unavailable_tools,
            "loaned_tools": loaned_tools,
            "displaced_tools": displaced_tools,
            "calibrations_due": calibrations_due,
            "active_work_orders": active_wos,
            "wo_pattern": wo_pattern,
            "wo_reset_period": wo_reset,
            "wo_next_seq": wo_next_seq,
            "next_wo_preview": next_wo_preview,
            "unpaid_invoice_count": inv_row["cnt"],
            "unpaid_invoice_balance": round(float(inv_row["balance"]), 2),
        }

    async def async_get_calendar_deadlines(
        self, start_date: str, end_date: str
    ) -> list[dict[str, str]]:
        """Return shelf-life, serialized life-limit, calibration, and WO deadlines."""
        events: list[dict[str, str]] = []

        async with self.conn.execute(
            """
            SELECT i.sku, i.name, l.lot_number, l.exp_date
            FROM stock_lots l
            JOIN items i ON i.id = l.item_id
            WHERE i.archived = 0 AND l.qty > 0 AND l.exp_date BETWEEN ? AND ?
            """,
            (start_date, end_date),
        ) as cur:
            for r in await cur.fetchall():
                lot_str = f" (Lot {r['lot_number']})" if r["lot_number"] else ""
                events.append(
                    {
                        "date": r["exp_date"][:10],
                        "summary": f"Shelf-Life Exp: {r['sku']} - {r['name']}{lot_str}",
                        "description": "ShopCrib batch/consumable expiration deadline.",
                    }
                )

        async with self.conn.execute(
            """
            SELECT i.sku, i.name, sp.serial_num, sp.status, sp.exp_date
            FROM serialized_parts sp
            JOIN items i ON i.id = sp.item_id
            WHERE i.archived = 0
              AND sp.status IN ('in_stock', 'reserved', 'installed')
              AND sp.exp_date BETWEEN ? AND ?
            """,
            (start_date, end_date),
        ) as cur:
            for r in await cur.fetchall():
                events.append(
                    {
                        "date": r["exp_date"][:10],
                        "summary": f"Part Limit Exp: {r['sku']} (S/N {r['serial_num']})",
                        "description": f"ShopCrib serialized part expiration ({r['status']}).",
                    }
                )

        async with self.conn.execute(
            """
            SELECT tool_num, name, serial_num, status, cal_due_date
            FROM tools
            WHERE status NOT IN ('retired', 'lost')
              AND cal_due_date BETWEEN ? AND ?
            """,
            (start_date, end_date),
        ) as cur:
            for r in await cur.fetchall():
                tag = " [AT CAL LAB]" if r["status"] == "out_for_cal" else ""
                sn_str = f" S/N {r['serial_num']}" if r["serial_num"] else ""
                events.append(
                    {
                        "date": r["cal_due_date"][:10],
                        "summary": f"Tool Cal Due: {r['tool_num']} - {r['name']}{sn_str}{tag}",
                        "description": "ShopCrib tool calibration due date.",
                    }
                )

        async with self.conn.execute(
            """
            SELECT wo_number, title, due_date
            FROM work_orders
            WHERE status NOT IN ('completed', 'cancelled') AND due_date BETWEEN ? AND ?
            """,
            (start_date, end_date),
        ) as cur:
            for r in await cur.fetchall():
                events.append(
                    {
                        "date": r["due_date"][:10],
                        "summary": f"WO Due: {r['wo_number']} - {r['title']}",
                        "description": "ShopCrib work order target completion date.",
                    }
                )

        return events
