from __future__ import annotations

import csv
import sqlite3
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

REQUIRED_COLUMNS = {"product_id", "name", "category", "price", "updated_at"}


@dataclass(frozen=True)
class ProductLoadResult:
    loaded: int
    quarantined: int
    duplicate_ids: int


def _connect(database_path: str | Path) -> sqlite3.Connection:
    connection = sqlite3.connect(database_path)
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS dim_products (
            product_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            category TEXT NOT NULL,
            price_cents INTEGER NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS product_quarantine (
            quarantine_id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_row INTEGER NOT NULL,
            product_id TEXT,
            reason TEXT NOT NULL,
            raw_row TEXT NOT NULL
        );
        """
    )
    return connection


def load_products(
    csv_path: str | Path,
    database_path: str | Path,
) -> ProductLoadResult:
    """Load valid synthetic products and quarantine invalid source rows."""
    csv_path = Path(csv_path)
    database_path = Path(database_path)

    seen_ids: set[str] = set()
    duplicate_ids = 0
    loaded = 0
    quarantined = 0

    connection = _connect(database_path)
    try:
        with csv_path.open("r", encoding="utf-8", newline="") as source:
            reader = csv.DictReader(source)
            fieldnames = set(reader.fieldnames or [])
            missing = sorted(REQUIRED_COLUMNS - fieldnames)
            if missing:
                raise ValueError(f"Missing required columns: {', '.join(missing)}")

            with connection:
                for source_row, row in enumerate(reader, start=2):
                    product_id = (row.get("product_id") or "").strip()
                    name = (row.get("name") or "").strip()
                    category = (row.get("category") or "").strip()
                    price_text = (row.get("price") or "").strip()
                    updated_at = (row.get("updated_at") or "").strip()

                    reasons: list[str] = []
                    price_cents: int | None = None

                    if not product_id:
                        reasons.append("missing product_id")
                    if not name:
                        reasons.append("missing name")
                    if not category:
                        reasons.append("missing category")
                    if not updated_at:
                        reasons.append("missing updated_at")

                    try:
                        price = Decimal(price_text)
                        if price <= 0:
                            reasons.append("price must be positive")
                        elif price.as_tuple().exponent < -2:
                            reasons.append("price has more than two decimal places")
                        else:
                            price_cents = int(price * 100)
                    except (InvalidOperation, ValueError):
                        reasons.append("invalid price")

                    if product_id and product_id in seen_ids:
                        duplicate_ids += 1
                        reasons.append("duplicate product_id")
                    if product_id:
                        seen_ids.add(product_id)

                    if reasons:
                        connection.execute(
                            """
                            INSERT INTO product_quarantine
                                (source_row, product_id, reason, raw_row)
                            VALUES (?, ?, ?, ?)
                            """,
                            (
                                source_row,
                                product_id or None,
                                "; ".join(reasons),
                                repr(dict(row)),
                            ),
                        )
                        quarantined += 1
                        continue

                    if price_cents is None:
                        continue

                    connection.execute(
                        """
                        INSERT INTO dim_products
                            (product_id, name, category, price_cents, updated_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(product_id) DO UPDATE SET
                            name = excluded.name,
                            category = excluded.category,
                            price_cents = excluded.price_cents,
                            updated_at = excluded.updated_at
                        """,
                        (product_id, name, category, price_cents, updated_at),
                    )
                    loaded += 1
    finally:
        connection.close()

    return ProductLoadResult(
        loaded=loaded,
        quarantined=quarantined,
        duplicate_ids=duplicate_ids,
    )
