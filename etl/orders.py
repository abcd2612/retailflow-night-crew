from __future__ import annotations

import csv
import sqlite3
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

ORDER_COLUMNS = {"order_id", "customer_id", "status", "order_date", "updated_at"}
ITEM_COLUMNS = {"order_id", "product_id", "quantity", "unit_price"}


@dataclass(frozen=True)
class OrderLoadResult:
    orders_loaded: int
    items_loaded: int
    orders_quarantined: int
    items_quarantined: int


def _connect(database_path: str | Path) -> sqlite3.Connection:
    connection = sqlite3.connect(database_path)
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS fact_orders (
            order_id TEXT PRIMARY KEY,
            customer_id TEXT NOT NULL,
            status TEXT NOT NULL,
            order_date TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            total_cents INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (customer_id) REFERENCES dim_customers(customer_id)
        );

        CREATE TABLE IF NOT EXISTS fact_order_items (
            order_id TEXT NOT NULL,
            product_id TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            unit_price_cents INTEGER NOT NULL,
            PRIMARY KEY (order_id, product_id),
            FOREIGN KEY (order_id) REFERENCES fact_orders(order_id),
            FOREIGN KEY (product_id) REFERENCES dim_products(product_id)
        );

        CREATE TABLE IF NOT EXISTS order_quarantine (
            quarantine_id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_row INTEGER NOT NULL,
            order_id TEXT,
            reason TEXT NOT NULL,
            raw_row TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS order_item_quarantine (
            quarantine_id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_row INTEGER NOT NULL,
            order_id TEXT,
            product_id TEXT,
            reason TEXT NOT NULL,
            raw_row TEXT NOT NULL
        );
        """
    )
    return connection


def _read_rows(csv_path: str | Path, required: set[str]) -> list[dict[str, str]]:
    csv_path = Path(csv_path)
    with csv_path.open("r", encoding="utf-8", newline="") as source:
        reader = csv.DictReader(source)
        missing = sorted(required - set(reader.fieldnames or []))
        if missing:
            raise ValueError(f"Missing required columns: {', '.join(missing)}")
        return list(reader)


def load_orders(
    orders_csv: str | Path,
    items_csv: str | Path,
    database_path: str | Path,
) -> OrderLoadResult:
    """Load orders and order items into a small SQLite retail warehouse."""
    orders = _read_rows(orders_csv, ORDER_COLUMNS)
    items = _read_rows(items_csv, ITEM_COLUMNS)
    connection = _connect(database_path)

    orders_loaded = 0
    items_loaded = 0
    orders_quarantined = 0
    items_quarantined = 0

    try:
        with connection:
            for source_row, row in enumerate(orders, start=2):
                order_id = (row.get("order_id") or "").strip()
                customer_id = (row.get("customer_id") or "").strip()
                status = (row.get("status") or "").strip()
                order_date = (row.get("order_date") or "").strip()
                updated_at = (row.get("updated_at") or "").strip()

                reasons: list[str] = []
                if not order_id:
                    reasons.append("missing order_id")
                if not customer_id:
                    reasons.append("missing customer_id")
                if status not in {"pending", "completed", "cancelled"}:
                    reasons.append("invalid status")

                try:
                    date.fromisoformat(order_date)
                except ValueError:
                    reasons.append("invalid order_date")

                if not updated_at:
                    reasons.append("missing updated_at")

                if customer_id:
                    exists = connection.execute(
                        "SELECT 1 FROM dim_customers WHERE customer_id = ?",
                        (customer_id,),
                    ).fetchone()
                    if exists is None:
                        reasons.append("unknown customer_id")

                if reasons:
                    connection.execute(
                        """
                        INSERT INTO order_quarantine
                            (source_row, order_id, reason, raw_row)
                        VALUES (?, ?, ?, ?)
                        """,
                        (source_row, order_id or None, "; ".join(reasons), repr(dict(row))),
                    )
                    orders_quarantined += 1
                    continue

                connection.execute(
                    """
                    INSERT INTO fact_orders
                        (order_id, customer_id, status, order_date, updated_at, total_cents)
                    VALUES (?, ?, ?, ?, ?, 0)
                    ON CONFLICT(order_id) DO UPDATE SET
                        customer_id = excluded.customer_id,
                        status = excluded.status,
                        order_date = excluded.order_date,
                        updated_at = excluded.updated_at
                    """,
                    (order_id, customer_id, status, order_date, updated_at),
                )
                orders_loaded += 1

            for source_row, row in enumerate(items, start=2):
                order_id = (row.get("order_id") or "").strip()
                product_id = (row.get("product_id") or "").strip()
                quantity_text = (row.get("quantity") or "").strip()
                unit_price_text = (row.get("unit_price") or "").strip()

                reasons = []
                quantity: int | None = None
                unit_price_cents: int | None = None

                try:
                    quantity = int(quantity_text)
                    if quantity <= 0:
                        reasons.append("quantity must be positive")
                except ValueError:
                    reasons.append("invalid quantity")

                try:
                    unit_price = Decimal(unit_price_text)
                    if unit_price <= 0:
                        reasons.append("unit price must be positive")
                    elif unit_price.as_tuple().exponent < -2:
                        reasons.append("unit price has more than two decimal places")
                    else:
                        unit_price_cents = int(unit_price * 100)
                except (InvalidOperation, ValueError):
                    reasons.append("invalid unit_price")

                if not order_id:
                    reasons.append("missing order_id")
                if not product_id:
                    reasons.append("missing product_id")

                if order_id:
                    order_exists = connection.execute(
                        "SELECT 1 FROM fact_orders WHERE order_id = ?",
                        (order_id,),
                    ).fetchone()
                    if order_exists is None:
                        reasons.append("unknown order_id")

                if product_id:
                    product_exists = connection.execute(
                        "SELECT 1 FROM dim_products WHERE product_id = ?",
                        (product_id,),
                    ).fetchone()
                    if product_exists is None:
                        reasons.append("unknown product_id")

                if reasons:
                    connection.execute(
                        """
                        INSERT INTO order_item_quarantine
                            (source_row, order_id, product_id, reason, raw_row)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            source_row,
                            order_id or None,
                            product_id or None,
                            "; ".join(reasons),
                            repr(dict(row)),
                        ),
                    )
                    items_quarantined += 1
                    continue

                if quantity is None or unit_price_cents is None:
                    continue

                connection.execute(
                    """
                    INSERT INTO fact_order_items
                        (order_id, product_id, quantity, unit_price_cents)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(order_id, product_id) DO UPDATE SET
                        quantity = excluded.quantity,
                        unit_price_cents = excluded.unit_price_cents
                    """,
                    (order_id, product_id, quantity, unit_price_cents),
                )

                connection.execute(
                    """
                    UPDATE fact_orders
                    SET total_cents = (
                        SELECT COALESCE(SUM(quantity * unit_price_cents), 0)
                        FROM fact_order_items
                        WHERE order_id = ?
                    )
                    WHERE order_id = ?
                    """,
                    (order_id, order_id),
                )
                items_loaded += 1
    finally:
        connection.close()

    return OrderLoadResult(
        orders_loaded=orders_loaded,
        items_loaded=items_loaded,
        orders_quarantined=orders_quarantined,
        items_quarantined=items_quarantined,
    )
