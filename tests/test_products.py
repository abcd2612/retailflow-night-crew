import sqlite3

from etl.products import load_products


def test_load_products_and_quarantine_bad_rows(tmp_path):
    csv_path = tmp_path / "products.csv"
    csv_path.write_text(
        "product_id,name,category,price,updated_at\n"
        "P001,Mouse,Accessories,29.99,2026-12-17T08:00:00Z\n"
        "P002,Hub,Accessories,-12.00,2026-12-17T08:05:00Z\n"
        "P001,Mouse,Accessories,31.50,2026-12-17T09:00:00Z\n",
        encoding="utf-8",
    )
    database_path = tmp_path / "warehouse.db"

    first = load_products(csv_path, database_path)

    assert first.loaded == 1
    assert first.quarantined == 2
    assert first.duplicate_ids == 1

    with sqlite3.connect(database_path) as connection:
        valid = connection.execute(
            "SELECT product_id, name, category, price_cents FROM dim_products"
        ).fetchall()
        quarantine = connection.execute(
            "SELECT reason FROM product_quarantine ORDER BY source_row"
        ).fetchall()

    assert valid == [("P001", "Mouse", "Accessories", 2999)]
    assert "price must be positive" in quarantine[0][0]
    assert "duplicate product_id" in quarantine[1][0]


def test_reloading_is_idempotent(tmp_path):
    csv_path = tmp_path / "products.csv"
    csv_path.write_text(
        "product_id,name,category,price,updated_at\n"
        "P001,Mouse,Accessories,29.99,2026-12-17T08:00:00Z\n",
        encoding="utf-8",
    )
    database_path = tmp_path / "warehouse.db"

    load_products(csv_path, database_path)
    load_products(csv_path, database_path)

    with sqlite3.connect(database_path) as connection:
        count = connection.execute("SELECT COUNT(*) FROM dim_products").fetchone()[0]

    assert count == 1


def test_missing_required_column_fails_clearly(tmp_path):
    csv_path = tmp_path / "products.csv"
    csv_path.write_text("product_id,name,price\nP001,Mouse,29.99\n")
    database_path = tmp_path / "warehouse.db"

    try:
        load_products(csv_path, database_path)
    except ValueError as error:
        assert "Missing required columns" in str(error)
    else:
        raise AssertionError("Expected missing-column validation to fail")
