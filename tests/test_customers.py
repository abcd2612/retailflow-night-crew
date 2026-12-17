import sqlite3

from etl.customers import load_customers


def test_load_customers_and_quarantine_bad_rows(tmp_path):
    csv_path = tmp_path / "customers.csv"
    csv_path.write_text(
        "customer_id,name,email,country,updated_at\n"
        "C001,Asha Rao,asha@example.com,India,2026-12-17T08:00:00Z\n"
        "C002,Daniel Kim,not-an-email,South Korea,2026-12-17T08:05:00Z\n"
        "C001,Asha Rao,asha@example.com,India,2026-12-17T09:00:00Z\n",
        encoding="utf-8",
    )
    database_path = tmp_path / "warehouse.db"

    first = load_customers(csv_path, database_path)

    assert first.loaded == 1
    assert first.quarantined == 2
    assert first.duplicate_ids == 1

    with sqlite3.connect(database_path) as connection:
        valid = connection.execute(
            "SELECT customer_id, name, email FROM dim_customers"
        ).fetchall()
        quarantine = connection.execute(
            "SELECT reason FROM customer_quarantine ORDER BY source_row"
        ).fetchall()

    assert valid == [("C001", "Asha Rao", "asha@example.com")]
    assert "invalid email" in quarantine[0][0]
    assert "duplicate customer_id" in quarantine[1][0]


def test_reloading_is_idempotent(tmp_path):
    csv_path = tmp_path / "customers.csv"
    csv_path.write_text(
        "customer_id,name,email,country,updated_at\n"
        "C001,Asha Rao,asha@example.com,India,2026-12-17T08:00:00Z\n",
        encoding="utf-8",
    )
    database_path = tmp_path / "warehouse.db"

    load_customers(csv_path, database_path)
    load_customers(csv_path, database_path)

    with sqlite3.connect(database_path) as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM dim_customers"
        ).fetchone()[0]

    assert count == 1


def test_missing_required_column_fails_clearly(tmp_path):
    csv_path = tmp_path / "customers.csv"
    csv_path.write_text("customer_id,name,email\nC001,Asha,asha@example.com\n")
    database_path = tmp_path / "warehouse.db"

    try:
        load_customers(csv_path, database_path)
    except ValueError as error:
        assert "Missing required columns" in str(error)
    else:
        raise AssertionError("Expected missing-column validation to fail")
