"""Async SQLite WAL database engine for ShopCrib."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import logging
from pathlib import Path
from typing import Any
import uuid

import aiosqlite

from .const import (
    SCHEMA_VERSION,
    VALID_PART_CONDITIONS,
    VALID_PART_STATUSES,
    VALID_TOOL_STATUSES,
)

_LOGGER = logging.getLogger(__name__)

SCHEMA_V1_SQL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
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

CREATE TABLE IF NOT EXISTS stock_lots (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    location_id TEXT REFERENCES locations(id) ON DELETE SET NULL,
    qty REAL NOT NULL DEFAULT 0,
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
    item_id TEXT REFERENCES items(id) ON DELETE SET NULL,
    name TEXT NOT NULL,
    serial_num TEXT UNIQUE,
    barcode TEXT,
    nfc_uid TEXT,
    location_id TEXT REFERENCES locations(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'available',
    checked_out_by TEXT,
    checked_out_at TEXT,
    cal_due_date TEXT,
    cal_interval_days INTEGER,
    cert_ref TEXT,
    notes TEXT,
    updated_at TEXT NOT NULL
);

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


class ShopCribDatabase:
    """Async SQLite manager for a single ShopCrib instance."""

    def __init__(self, db_path: Path) -> None:
        """Initialize database path."""
        self._db_path = db_path
        self._conn: aiosqlite.Connection | None = None

    async def async_initialize(self) -> None:
        """Open connection, enable WAL & foreign keys, and run migrations."""
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self._db_path))
        self._conn.row_factory = aiosqlite.Row

        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA synchronous=NORMAL;")
        await self._conn.execute("PRAGMA foreign_keys=ON;")
        await self._conn.executescript(SCHEMA_V1_SQL)

        async with self._conn.execute(
            "SELECT MAX(version) AS ver FROM schema_version"
        ) as cursor:
            row = await cursor.fetchone()
            current_ver = row["ver"] if row and row["ver"] is not None else 0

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

        await self._conn.commit()
        _LOGGER.debug(
            "ShopCrib SQLite initialized at %s (v%s)", self._db_path, SCHEMA_VERSION
        )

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

    async def _async_refresh_reorder_dismissal(
        self, item_id: str, min_qty: float, is_serialized: bool
    ) -> float:
        """Compute current serviceable stock and clear reorder dismissal if >= min_qty."""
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

        if total_qty >= float(min_qty):
            await self.conn.execute(
                "DELETE FROM reorder_dismissed WHERE item_id = ?", (item_id,)
            )
        return total_qty

    # ---------------------------------------------------------------------
    # Catalog & Bench-Stock Lot Operations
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

        await self.conn.commit()
        return item_id

    async def async_adjust_stock(
        self,
        *,
        sku: str,
        delta_qty: float,
        op_id: str | None = None,
        lot_number: str | None = None,
        exp_date: str | None = None,
        cert_ref: str | None = None,
        location_code: str | None = None,
        wo_number: str | None = None,
        user_name: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Apply an idempotent stock delta against a bulk/lot-controlled item."""
        tx_id = op_id or str(uuid.uuid4())
        now = _utc_now()
        sku_clean = sku.strip().upper()

        async with self.conn.execute(
            "SELECT op_id FROM transactions WHERE op_id = ?", (tx_id,)
        ) as cur:
            if await cur.fetchone():
                return {"status": "duplicate_ignored", "op_id": tx_id}

        async with self.conn.execute(
            "SELECT id, min_qty, is_serialized FROM items WHERE sku = ? AND archived = 0",
            (sku_clean,),
        ) as cur:
            item_row = await cur.fetchone()
            if not item_row:
                raise ValueError(
                    f"Active SKU '{sku_clean}' does not exist in ShopCrib"
                )
            if item_row["is_serialized"]:
                raise ValueError(
                    f"SKU '{sku_clean}' is tracked by serial number; use shopcrib.upsert_serialized_part instead of bulk adjust_stock"
                )
            item_id = item_row["id"]

        location_id = await self._async_resolve_or_create_location(location_code, now)

        if lot_number:
            async with self.conn.execute(
                "SELECT id, qty FROM stock_lots WHERE item_id = ? AND lot_number = ?",
                (item_id, lot_number),
            ) as cur:
                lot_row = await cur.fetchone()
        else:
            async with self.conn.execute(
                """
                SELECT id, qty FROM stock_lots
                WHERE item_id = ?
                ORDER BY CASE WHEN exp_date IS NULL THEN 1 ELSE 0 END, exp_date ASC
                LIMIT 1
                """,
                (item_id,),
            ) as cur:
                lot_row = await cur.fetchone()

        if lot_row:
            lot_id = lot_row["id"]
            new_qty = max(0.0, float(lot_row["qty"]) + float(delta_qty))
            await self.conn.execute(
                """
                UPDATE stock_lots
                SET qty = ?, location_id = COALESCE(?, location_id),
                    exp_date = COALESCE(?, exp_date), cert_ref = COALESCE(?, cert_ref),
                    updated_at = ?
                WHERE id = ?
                """,
                (new_qty, location_id, exp_date, cert_ref, now, lot_id),
            )
        else:
            lot_id = str(uuid.uuid4())
            new_qty = max(0.0, float(delta_qty))
            await self.conn.execute(
                """
                INSERT INTO stock_lots (
                    id, item_id, location_id, qty, lot_number, exp_date, cert_ref, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lot_id,
                    item_id,
                    location_id,
                    new_qty,
                    lot_number,
                    exp_date,
                    cert_ref,
                    now,
                ),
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

        await self.conn.execute(
            """
            INSERT INTO transactions (
                op_id, item_id, lot_id, wo_id, action, delta_qty, user_name, notes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tx_id,
                item_id,
                lot_id,
                wo_id,
                "adjust_stock",
                delta_qty,
                user_name,
                notes,
                now,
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
        """Receive or update an individual serialized part under a catalog SKU."""
        now = _utc_now()
        sku_clean = sku.strip().upper()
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

        async with self.conn.execute(
            "SELECT id, min_qty, is_serialized, unit_cost FROM items WHERE sku = ? AND archived = 0",
            (sku_clean,),
        ) as cur:
            item_row = await cur.fetchone()
            if not item_row:
                raise ValueError(
                    f"Active SKU '{sku_clean}' does not exist; create the catalog SKU first"
                )
            item_id = item_row["id"]

        # Automatically promote SKU to is_serialized=1 if no bulk stock lots exist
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
                    id, item_id, serial_num, location_id, status, condition,
                    cert_ref, mfg_date, exp_date, tsn, tso, unit_cost, notes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    part_id,
                    item_id,
                    sn_clean,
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
        sku_clean = sku.strip().upper()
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

        async with self.conn.execute(
            """
            SELECT sp.id AS part_id, sp.condition AS cur_cond, sp.unit_cost AS sp_cost,
                   i.id AS item_id, i.min_qty, i.unit_price
            FROM serialized_parts sp
            JOIN items i ON i.id = sp.item_id
            WHERE i.sku = ? AND sp.serial_num = ?
            """,
            (sku_clean, sn_clean),
        ) as cur:
            row = await cur.fetchone()
            if not row:
                raise ValueError(
                    f"Serialized part '{sku_clean}' S/N '{sn_clean}' not found in ShopCrib"
                )

        part_id = row["part_id"]
        item_id = row["item_id"]
        final_cond = cond_clean or row["cur_cond"]

        if status_clean == "installed" and final_cond in ("unserviceable", "as_removed"):
            raise ValueError(
                f"QC Lockout: Cannot install S/N '{sn_clean}' while condition is '{final_cond}'"
            )

        wo_id: str | None = None
        if wo_number:
            async with self.conn.execute(
                "SELECT id, asset_id FROM work_orders WHERE wo_number = ?",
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

        # Record serialized part installation onto Work Order bill-of-materials if linked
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
                            float(row["unit_price"]),
                            tx_id,
                        ),
                    )

        serviceable_qty = await self._async_refresh_reorder_dismissal(
            item_id, float(row["min_qty"]), is_serialized=True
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
        sku_clean = sku.strip().upper()
        sn_clean = serial_num.strip().upper()

        async with self.conn.execute(
            """
            SELECT sp.id AS part_id, i.id AS item_id, i.min_qty
            FROM serialized_parts sp
            JOIN items i ON i.id = sp.item_id
            WHERE i.sku = ? AND sp.serial_num = ?
            """,
            (sku_clean, sn_clean),
        ) as cur:
            row = await cur.fetchone()
            if not row:
                raise ValueError(
                    f"Serialized part '{sku_clean}' S/N '{sn_clean}' not found"
                )

        part_id = row["part_id"]
        item_id = row["item_id"]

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
            item_id, float(row["min_qty"]), is_serialized=True
        )
        await self.conn.commit()
        return {"status": "ok", "sku": sku_clean, "serial_num": sn_clean, "mode": mode}

    # ---------------------------------------------------------------------
    # Tool Crib, Status Lifecycle & Calibration Operations
    # ---------------------------------------------------------------------

    async def async_upsert_tool(
        self,
        *,
        name: str,
        serial_num: str,
        cal_due_date: str | None = None,
        cal_interval_days: int | None = None,
        barcode: str | None = None,
        cert_ref: str | None = None,
        notes: str | None = None,
    ) -> str:
        """Register or update a serialized tool."""
        now = _utc_now()
        sn_clean = serial_num.strip().upper()
        async with self.conn.execute(
            "SELECT id, status FROM tools WHERE serial_num = ?", (sn_clean,)
        ) as cur:
            row = await cur.fetchone()

        if row:
            tool_id = row["id"]
            next_status = "available" if row["status"] == "retired" else row["status"]
            await self.conn.execute(
                """
                UPDATE tools
                SET name = ?, cal_due_date = COALESCE(?, cal_due_date),
                    cal_interval_days = COALESCE(?, cal_interval_days),
                    barcode = COALESCE(?, barcode), cert_ref = COALESCE(?, cert_ref),
                    notes = COALESCE(?, notes), status = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    name,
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
            await self.conn.execute(
                """
                INSERT INTO tools (
                    id, name, serial_num, cal_due_date, cal_interval_days,
                    barcode, cert_ref, notes, status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'available', ?)
                """,
                (
                    tool_id,
                    name,
                    sn_clean,
                    cal_due_date,
                    cal_interval_days,
                    barcode,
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
        serial_num: str,
        checked_out: bool,
        user_name: str | None = None,
        notes: str | None = None,
    ) -> None:
        """Check a tool out of or back into the crib (with non-serviceable lockout)."""
        now = _utc_now()
        sn_clean = serial_num.strip().upper()
        async with self.conn.execute(
            "SELECT id, status, checked_out_by FROM tools WHERE serial_num = ?",
            (sn_clean,),
        ) as cur:
            row = await cur.fetchone()
            if not row:
                raise ValueError(f"Tool with serial '{sn_clean}' not found")
            tool_id = row["id"]
            cur_status = row["status"]

        if checked_out:
            if cur_status in ("damaged", "lost", "out_for_cal", "retired"):
                raise ValueError(
                    f"Cannot check out tool '{sn_clean}': current status is '{cur_status}'"
                )
            await self.conn.execute(
                """
                UPDATE tools
                SET status = 'checked_out', checked_out_by = ?, checked_out_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (user_name or "Shop Floor", now, now, tool_id),
            )
            action = "checkout_tool"
        else:
            if cur_status == "retired":
                raise ValueError(
                    f"Tool '{sn_clean}' is retired; use set_tool_status to restore it"
                )
            await self.conn.execute(
                """
                UPDATE tools
                SET status = 'available', checked_out_by = NULL, checked_out_at = NULL, updated_at = ?
                WHERE id = ?
                """,
                (now, tool_id),
            )
            action = "checkin_tool"

        await self.conn.execute(
            """
            INSERT INTO transactions (op_id, tool_id, action, user_name, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (str(uuid.uuid4()), tool_id, action, user_name, notes, now),
        )
        await self.conn.commit()

    async def async_set_tool_status(
        self,
        *,
        serial_num: str,
        status: str,
        cal_due_date: str | None = None,
        reset_cal_from_today: bool = False,
        cert_ref: str | None = None,
        user_name: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Set tool operational status (available, out_for_cal, damaged, lost, retired)."""
        now = _utc_now()
        sn_clean = serial_num.strip().upper()
        status_clean = status.strip().lower()

        if status_clean not in VALID_TOOL_STATUSES:
            raise ValueError(
                f"Invalid tool status '{status_clean}'. Expected one of: {', '.join(VALID_TOOL_STATUSES)}"
            )

        async with self.conn.execute(
            "SELECT id, cal_due_date, cal_interval_days FROM tools WHERE serial_num = ?",
            (sn_clean,),
        ) as cur:
            row = await cur.fetchone()
            if not row:
                raise ValueError(f"Tool with serial '{sn_clean}' not found")
            tool_id = row["id"]
            interval = row["cal_interval_days"]

        next_cal_date = cal_due_date
        if reset_cal_from_today and not next_cal_date:
            if interval and int(interval) > 0:
                next_cal_date = (
                    date.today() + timedelta(days=int(interval))
                ).isoformat()
            else:
                raise ValueError(
                    f"Tool '{sn_clean}' has no cal_interval_days configured to auto-calculate next due date"
                )

        if status_clean == "checked_out":
            await self.conn.execute(
                """
                UPDATE tools
                SET status = 'checked_out',
                    checked_out_by = COALESCE(?, checked_out_by, 'Shop Floor'),
                    checked_out_at = COALESCE(checked_out_at, ?),
                    cal_due_date = COALESCE(?, cal_due_date),
                    cert_ref = COALESCE(?, cert_ref),
                    notes = COALESCE(?, notes),
                    updated_at = ?
                WHERE id = ?
                """,
                (user_name, now, next_cal_date, cert_ref, notes, now, tool_id),
            )
        else:
            clear_notes = "" if status_clean == "available" and notes is None else None
            await self.conn.execute(
                """
                UPDATE tools
                SET status = ?,
                    checked_out_by = NULL,
                    checked_out_at = NULL,
                    cal_due_date = COALESCE(?, cal_due_date),
                    cert_ref = COALESCE(?, cert_ref),
                    notes = CASE WHEN ? IS NOT NULL THEN ? ELSE COALESCE(?, notes) END,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    status_clean,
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
            "serial_num": sn_clean,
            "tool_status": status_clean,
            "cal_due_date": next_cal_date or row["cal_due_date"],
        }

    async def async_delete_tool(
        self,
        *,
        serial_num: str,
        force_purge: bool = False,
        user_name: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Admin retire or permanently delete a serialized tool."""
        now = _utc_now()
        sn_clean = serial_num.strip().upper()

        async with self.conn.execute(
            "SELECT id, name FROM tools WHERE serial_num = ?", (sn_clean,)
        ) as cur:
            row = await cur.fetchone()
            if not row:
                raise ValueError(f"Tool with serial '{sn_clean}' not found")
            tool_id = row["id"]
            tool_name = row["name"]

        if force_purge:
            await self.conn.execute("DELETE FROM tools WHERE id = ?", (tool_id,))
            mode = "hard_deleted"
            tx_tool_id = None
        else:
            await self.conn.execute(
                """
                UPDATE tools
                SET status = 'retired', checked_out_by = NULL, checked_out_at = NULL,
                    notes = COALESCE(?, notes), updated_at = ?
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
                notes or f"Removed tool {sn_clean} ({tool_name})",
                now,
            ),
        )
        await self.conn.commit()
        return {"status": "ok", "serial_num": sn_clean, "mode": mode}

    # ---------------------------------------------------------------------
    # Work Order Operations
    # ---------------------------------------------------------------------

    async def async_create_work_order(
        self,
        *,
        wo_number: str,
        title: str,
        asset_identifier: str | None = None,
        client_name: str | None = None,
        due_date: str | None = None,
        notes: str | None = None,
    ) -> str:
        """Create a new work order (auto-creating client/asset stubs if provided)."""
        now = _utc_now()
        wo_clean = wo_number.strip().upper()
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
        await self.conn.commit()
        return wo_id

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

        # Unified low-stock check: sums bulk lots OR counts serviceable in_stock serials
        async with self.conn.execute(
            """
            SELECT i.id, i.sku, i.name, i.uom, i.is_serialized, i.min_qty, i.reorder_qty,
                   i.supplier, i.supplier_pn,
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
            WHERE i.min_qty > 0 AND i.archived = 0
            GROUP BY i.id
            HAVING current_qty < i.min_qty
            ORDER BY i.sku ASC
            """
        ) as cur:
            low_stock = [dict(r) for r in await cur.fetchall()]

        # Combine expiring bulk lots + life-limited/expiring serialized parts
        async with self.conn.execute(
            """
            SELECT l.id, i.sku, i.name, l.lot_number, l.qty, l.exp_date
            FROM stock_lots l
            JOIN items i ON i.id = l.item_id
            WHERE i.archived = 0 AND l.qty > 0 AND l.exp_date IS NOT NULL AND l.exp_date <= ?
            UNION ALL
            SELECT sp.id, i.sku, i.name, ('S/N ' || sp.serial_num) AS lot_number, 1 AS qty, sp.exp_date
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

        # Serviceable serialized parts in stock / reserved
        async with self.conn.execute(
            """
            SELECT sp.id, i.sku, i.name, sp.serial_num, sp.condition, sp.status,
                   sp.cert_ref, sp.exp_date, sp.tsn, sp.tso, loc.code AS location_code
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

        # Installed serialized parts (for active configuration/traceability view)
        async with self.conn.execute(
            """
            SELECT sp.id, i.sku, i.name, sp.serial_num, sp.condition, sp.cert_ref,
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

        # Quarantine shelf, unserviceable cores, as-removed units & external repairs
        async with self.conn.execute(
            """
            SELECT sp.id, i.sku, i.name, sp.serial_num, sp.status, sp.condition,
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
            SELECT id, name, serial_num, checked_out_by, checked_out_at
            FROM tools
            WHERE status = 'checked_out'
            ORDER BY checked_out_at ASC
            """
        ) as cur:
            checked_out_tools = [dict(r) for r in await cur.fetchall()]

        async with self.conn.execute(
            """
            SELECT id, name, serial_num, status, cal_due_date, notes, updated_at
            FROM tools
            WHERE status IN ('out_for_cal', 'damaged', 'lost')
            ORDER BY updated_at DESC
            """
        ) as cur:
            unavailable_tools = [dict(r) for r in await cur.fetchall()]

        async with self.conn.execute(
            """
            SELECT id, name, serial_num, status, cal_due_date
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
            "low_stock": low_stock,
            "expiring_lots": expiring_lots,
            "serialized_in_stock": serialized_in_stock,
            "serialized_installed": serialized_installed,
            "quarantine_parts": quarantine_parts,
            "checked_out_tools": checked_out_tools,
            "unavailable_tools": unavailable_tools,
            "calibrations_due": calibrations_due,
            "active_work_orders": active_wos,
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
            SELECT name, serial_num, status, cal_due_date
            FROM tools
            WHERE status NOT IN ('retired', 'lost')
              AND cal_due_date BETWEEN ? AND ?
            """,
            (start_date, end_date),
        ) as cur:
            for r in await cur.fetchall():
                tag = " [AT CAL LAB]" if r["status"] == "out_for_cal" else ""
                events.append(
                    {
                        "date": r["cal_due_date"][:10],
                        "summary": f"Tool Cal Due: {r['name']} ({r['serial_num']}){tag}",
                        "description": "ShopCrib tool calibration due date.",
                    }
                )

        async with self.conn.execute(
            """
            SELECT wo_number, title, due_date
            FROM work_orders
            WHERE status != 'completed' AND due_date BETWEEN ? AND ?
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
