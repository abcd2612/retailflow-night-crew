from __future__ import annotations

import csv
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
REQUIRED_COLUMNS = {"customer_id", "name", "email", "country", "updated_at"}


@dataclass(frozen=True)
class CustomerLoadResult:
    loaded: int
    quarantined: int
    duplicate_ids: int


def _connect(database_path: str | Path) -> sqlite3.Connection:
    connection = sqlite3.connect(database_path)
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS dim_customers (
            customer_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            email TEXT NOT NULL,
            country TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS customer_quarantine (
            quarantine_id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_row INTEGER NOT NULL,
            customer_id TEXT,
            reason TEXT NOT NULL,
            raw_row TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS customer_load_receipts (
            receipt_id TEXT PRIMARY KEY,
            customer_id TEXT NOT NULL,
            source_hash TEXT NOT NULL,
            loaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (customer_id) REFERENCES dim_customers(customer_id)
        );
        """
    )
    return connection


def load_customers(
    csv_path: str | Path,
    database_path: str | Path,
) -> CustomerLoadResult:
    """Load valid synthetic customers and quarantine invalid source rows."""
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
                    customer_id = (row.get("customer_id") or "").strip()
                    name = (row.get("name") or "").strip()
                    email = (row.get("email") or "").strip()
                    country = (row.get("country") or "").strip()
                    updated_at = (row.get("updated_at") or "").strip()

                    reasons: list[str] = []
                    if not customer_id:
                        reasons.append("missing customer_id")
                    if not name:
                        reasons.append("missing name")
                    if not EMAIL_PATTERN.fullmatch(email):
                        reasons.append("invalid email")
                    if not country:
                        reasons.append("missing country")
                    if not updated_at:
                        reasons.append("missing updated_at")

                    if customer_id and customer_id in seen_ids:
                        duplicate_ids += 1
                        reasons.append("duplicate customer_id")
                    if customer_id:
                        seen_ids.add(customer_id)

                    if reasons:
                        connection.execute(
                            """
                            INSERT INTO customer_quarantine
                                (source_row, customer_id, reason, raw_row)
                            VALUES (?, ?, ?, ?)
                            """,
                            (
                                source_row,
                                customer_id or None,
                                "; ".join(reasons),
                                repr(dict(row)),
                            ),
                        )
                        quarantined += 1
                        continue

                    connection.execute(
                        """
                        INSERT INTO dim_customers
                            (customer_id, name, email, country, updated_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(customer_id) DO UPDATE SET
                            name = excluded.name,
                            email = excluded.email,
                            country = excluded.country,
                            updated_at = excluded.updated_at
                        """,
                        (customer_id, name, email, country, updated_at),
                    )
                    loaded += 1
    finally:
        connection.close()

    return CustomerLoadResult(
        loaded=loaded,
        quarantined=quarantined,
        duplicate_ids=duplicate_ids,
    )
