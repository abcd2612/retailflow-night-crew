import sqlite3

from etl.payments import load_payments


def _create_order(database_path, order_id="O001", total_cents=2999):
    with sqlite3.connect(database_path) as connection:
        connection.executescript(
            """
            CREATE TABLE dim_customers (
                customer_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT NOT NULL,
                country TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE dim_products (
                product_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                price_cents INTEGER NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        connection.execute(
            """
            CREATE TABLE fact_orders (
                order_id TEXT PRIMARY KEY,
                customer_id TEXT NOT NULL,
                status TEXT NOT NULL,
                order_date TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                total_cents INTEGER NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO fact_orders
                (order_id, customer_id, status, order_date, updated_at, total_cents)
            VALUES (?, 'C001', 'completed', '2026-12-17', '2026-12-17T10:00:00Z', ?)
            """,
            (order_id, total_cents),
        )


def test_load_payments_and_reconcile(tmp_path):
    database_path = tmp_path / "warehouse.db"
    _create_order(database_path)

    csv_path = tmp_path / "payments.csv"
    csv_path.write_text(
        "payment_id,order_id,amount,status,payment_date,updated_at\n"
        "PAY001,O001,29.99,completed,2026-12-17,2026-12-17T11:00:00Z\n"
        "PAY002,UNKNOWN,10.00,completed,2026-12-17,2026-12-17T11:05:00Z\n"
        "PAY003,O001,-10.00,completed,2026-12-17,2026-12-17T11:10:00Z\n"
        "PAY001,O001,29.99,completed,2026-12-17,2026-12-17T12:00:00Z\n",
        encoding="utf-8",
    )

    result = load_payments(csv_path, database_path)

    assert result.payments_loaded == 1
    assert result.payments_quarantined == 3
    assert result.duplicate_payment_ids == 1
    assert result.reconciliation_rows == 1

    with sqlite3.connect(database_path) as connection:
        payment = connection.execute(
            "SELECT payment_id, amount_cents, status FROM fact_payments"
        ).fetchone()
        reconciliation = connection.execute(
            "SELECT order_total_cents, payment_total_cents, difference_cents, reconciliation_status "
            "FROM payment_reconciliation"
        ).fetchone()

    assert payment == ("PAY001", 2999, "completed")
    assert reconciliation == (2999, 2999, 0, "matched")


def test_reloading_payments_is_idempotent(tmp_path):
    database_path = tmp_path / "warehouse.db"
    _create_order(database_path)
    csv_path = tmp_path / "payments.csv"
    csv_path.write_text(
        "payment_id,order_id,amount,status,payment_date,updated_at\n"
        "PAY001,O001,29.99,completed,2026-12-17,2026-12-17T11:00:00Z\n",
        encoding="utf-8",
    )

    load_payments(csv_path, database_path)
    load_payments(csv_path, database_path)

    with sqlite3.connect(database_path) as connection:
        count = connection.execute("SELECT COUNT(*) FROM fact_payments").fetchone()[0]

    assert count == 1


def test_missing_required_columns_fail_clearly(tmp_path):
    database_path = tmp_path / "warehouse.db"
    _create_order(database_path)
    csv_path = tmp_path / "payments.csv"
    csv_path.write_text("payment_id,order_id,amount\nPAY001,O001,29.99\n")

    try:
        load_payments(csv_path, database_path)
    except ValueError as error:
        assert "Missing required columns" in str(error)
    else:
        raise AssertionError("Expected missing-column validation to fail")
