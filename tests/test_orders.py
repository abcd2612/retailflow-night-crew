import sqlite3

from etl.orders import load_orders


def _create_dimensions(database_path):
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
            INSERT INTO dim_customers VALUES
                ('C001', 'Asha Rao', 'asha@example.com', 'India', '2026-12-17T08:00:00Z'),
                ('C002', 'Daniel Kim', 'daniel@example.com', 'South Korea', '2026-12-17T08:05:00Z');
            INSERT INTO dim_products VALUES
                ('P001', 'Mouse', 'Accessories', 2999, '2026-12-17T08:00:00Z'),
                ('P002', 'Keyboard', 'Accessories', 8950, '2026-12-17T08:05:00Z'),
                ('P004', 'Headphones', 'Audio', 14999, '2026-12-17T08:15:00Z');
            """
        )


def test_load_orders_and_items(tmp_path):
    database_path = tmp_path / "warehouse.db"
    _create_dimensions(database_path)

    orders_csv = tmp_path / "orders.csv"
    orders_csv.write_text(
        "order_id,customer_id,status,order_date,updated_at\n"
        "O001,C001,completed,2026-12-17,2026-12-17T10:00:00Z\n"
        "O002,UNKNOWN,completed,2026-12-17,2026-12-17T10:05:00Z\n",
        encoding="utf-8",
    )
    items_csv = tmp_path / "order_items.csv"
    items_csv.write_text(
        "order_id,product_id,quantity,unit_price\n"
        "O001,P001,2,29.99\n"
        "O001,P999,1,10.00\n",
        encoding="utf-8",
    )

    result = load_orders(orders_csv, items_csv, database_path)

    assert result.orders_loaded == 1
    assert result.orders_quarantined == 1
    assert result.items_loaded == 1
    assert result.items_quarantined == 1

    with sqlite3.connect(database_path) as connection:
        order = connection.execute(
            "SELECT customer_id, status, total_cents FROM fact_orders WHERE order_id = 'O001'"
        ).fetchone()

    assert order == ("C001", "completed", 5998)


def test_reloading_orders_is_idempotent(tmp_path):
    database_path = tmp_path / "warehouse.db"
    _create_dimensions(database_path)

    orders_csv = tmp_path / "orders.csv"
    orders_csv.write_text(
        "order_id,customer_id,status,order_date,updated_at\n"
        "O001,C001,completed,2026-12-17,2026-12-17T10:00:00Z\n",
        encoding="utf-8",
    )
    items_csv = tmp_path / "order_items.csv"
    items_csv.write_text(
        "order_id,product_id,quantity,unit_price\n"
        "O001,P001,1,29.99\n",
        encoding="utf-8",
    )

    load_orders(orders_csv, items_csv, database_path)
    load_orders(orders_csv, items_csv, database_path)

    with sqlite3.connect(database_path) as connection:
        order_count = connection.execute("SELECT COUNT(*) FROM fact_orders").fetchone()[0]
        item_count = connection.execute("SELECT COUNT(*) FROM fact_order_items").fetchone()[0]

    assert order_count == 1
    assert item_count == 1


def test_missing_required_columns_fail_clearly(tmp_path):
    database_path = tmp_path / "warehouse.db"
    _create_dimensions(database_path)
    orders_csv = tmp_path / "orders.csv"
    orders_csv.write_text("order_id,customer_id\nO001,C001\n")
    items_csv = tmp_path / "order_items.csv"
    items_csv.write_text("order_id,product_id,quantity,unit_price\n")

    try:
        load_orders(orders_csv, items_csv, database_path)
    except ValueError as error:
        assert "Missing required columns" in str(error)
    else:
        raise AssertionError("Expected missing-column validation to fail")
