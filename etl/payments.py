from __future__ import annotations

import csv
import sqlite3
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

REQUIRED_COLUMNS = {
    "payment_id",
    "order_id",
    "amount",
    "status",
    "payment_date",
    "updated_at",
}


@dataclass(frozen=True)
class PaymentLoadResult:
    payments_loaded: int
    payments_quarantined: int
    duplicate_payment_ids: int
    reconciliation_rows: int


def _connect(database_path: str | Path) -> sqlite3.Connection:
    connection = sqlite3.connect(database_path)
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS fact_payments (
            payment_id TEXT PRIMARY KEY,
            order_id TEXT NOT NULL,
            amount_cents INTEGER NOT NULL,
            status TEXT NOT NULL,
            payment_date TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (order_id) REFERENCES fact_orders(order_id)
        );

        CREATE TABLE IF NOT EXISTS payment_quarantine (
            quarantine_id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_row INTEGER NOT NULL,
            payment_id TEXT,
            order_id TEXT,
            reason TEXT NOT NULL,
            raw_row TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS payment_reconciliation (
            order_id TEXT PRIMARY KEY,
            order_total_cents INTEGER NOT NULL,
            payment_total_cents INTEGER NOT NULL,
            difference_cents INTEGER NOT NULL,
            reconciliation_status TEXT NOT NULL,
            FOREIGN KEY (order_id) REFERENCES fact_orders(order_id)
        );
        """
    )
    return connection


def load_payments(
    csv_path: str | Path,
    database_path: str | Path,
) -> PaymentLoadResult:
    """Load valid payments and reconcile completed totals against orders."""
    csv_path = Path(csv_path)
    database_path = Path(database_path)

    seen_ids: set[str] = set()
    duplicate_payment_ids = 0
    payments_loaded = 0
    payments_quarantined = 0

    connection = _connect(database_path)
    try:
        with csv_path.open("r", encoding="utf-8", newline="") as source:
            reader = csv.DictReader(source)
            missing = sorted(REQUIRED_COLUMNS - set(reader.fieldnames or []))
            if missing:
                raise ValueError(f"Missing required columns: {', '.join(missing)}")

            with connection:
                for source_row, row in enumerate(reader, start=2):
                    payment_id = (row.get("payment_id") or "").strip()
                    order_id = (row.get("order_id") or "").strip()
                    amount_text = (row.get("amount") or "").strip()
                    status = (row.get("status") or "").strip()
                    payment_date = (row.get("payment_date") or "").strip()
                    updated_at = (row.get("updated_at") or "").strip()

                    reasons: list[str] = []
                    amount_cents: int | None = None

                    if not payment_id:
                        reasons.append("missing payment_id")
                    if not order_id:
                        reasons.append("missing order_id")
                    if status not in {"pending", "completed", "failed", "refunded"}:
                        reasons.append("invalid status")
                    if not updated_at:
                        reasons.append("missing updated_at")

                    try:
                        date.fromisoformat(payment_date)
                    except ValueError:
                        reasons.append("invalid payment_date")

                    try:
                        amount = Decimal(amount_text)
                        if amount <= 0:
                            reasons.append("amount must be positive")
                        elif amount.as_tuple().exponent < -2:
                            reasons.append("amount has more than two decimal places")
                        else:
                            amount_cents = int(amount * 100)
                    except (InvalidOperation, ValueError):
                        reasons.append("invalid amount")

                    if payment_id and payment_id in seen_ids:
                        duplicate_payment_ids += 1
                        reasons.append("duplicate payment_id")
                    if payment_id:
                        seen_ids.add(payment_id)

                    if order_id:
                        order_exists = connection.execute(
                            "SELECT 1 FROM fact_orders WHERE order_id = ?",
                            (order_id,),
                        ).fetchone()
                        if order_exists is None:
                            reasons.append("unknown order_id")

                    if reasons:
                        connection.execute(
                            """
                            INSERT INTO payment_quarantine
                                (source_row, payment_id, order_id, reason, raw_row)
                            VALUES (?, ?, ?, ?, ?)
                            """,
                            (
                                source_row,
                                payment_id or None,
                                order_id or None,
                                "; ".join(reasons),
                                repr(dict(row)),
                            ),
                        )
                        payments_quarantined += 1
                        continue

                    if amount_cents is None:
                        continue

                    connection.execute(
                        """
                        INSERT INTO fact_payments
                            (payment_id, order_id, amount_cents, status,
                             payment_date, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(payment_id) DO UPDATE SET
                            order_id = excluded.order_id,
                            amount_cents = excluded.amount_cents,
                            status = excluded.status,
                            payment_date = excluded.payment_date,
                            updated_at = excluded.updated_at
                        """,
                        (
                            payment_id,
                            order_id,
                            amount_cents,
                            status,
                            payment_date,
                            updated_at,
                        ),
                    )
                    payments_loaded += 1

            reconciliation_rows = 0
            reconciliation_orders = connection.execute(
                "SELECT DISTINCT order_id FROM fact_orders"
            ).fetchall()

            for (order_id,) in reconciliation_orders:
                order_total = connection.execute(
                    "SELECT total_cents FROM fact_orders WHERE order_id = ?",
                    (order_id,),
                ).fetchone()[0]
                payment_total = connection.execute(
                    """
                    SELECT COALESCE(SUM(amount_cents), 0)
                    FROM fact_payments
                    WHERE order_id = ? AND status = 'completed'
                    """,
                    (order_id,),
                ).fetchone()[0]
                difference = payment_total - order_total

                reconciliation_status = (
                    "matched" if difference == 0 else "mismatched"
                )
                connection.execute(
                    """
                    INSERT INTO payment_reconciliation
                        (order_id, order_total_cents, payment_total_cents,
                         difference_cents, reconciliation_status)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(order_id) DO UPDATE SET
                        order_total_cents = excluded.order_total_cents,
                        payment_total_cents = excluded.payment_total_cents,
                        difference_cents = excluded.difference_cents,
                        reconciliation_status = excluded.reconciliation_status
                    """,
                    (
                        order_id,
                        order_total,
                        payment_total,
                        difference,
                        reconciliation_status,
                    ),
                )
                reconciliation_rows += 1
            connection.commit()
    finally:
        connection.close()

    return PaymentLoadResult(
        payments_loaded=payments_loaded,
        payments_quarantined=payments_quarantined,
        duplicate_payment_ids=duplicate_payment_ids,
        reconciliation_rows=reconciliation_rows,
    )
