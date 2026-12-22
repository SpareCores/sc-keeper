"""Create a small copy of the sc-data database, for quick local test runs.

Keeper spends most of its startup on the two largest tables, so this keeps only some of
their rows, and all rows of the other tables. Usage:

    SC_DATA_DB_PATH=$(python tests/small_db.py) pytest tests/test_markdown.py

The snapshot and data version tests need the full database, as a custom file has no hash
in sc-data. Run the full test suite without `SC_DATA_DB_PATH` before opening a PR, as CI
does.
"""

import os
import sqlite3
import tempfile

# always start from the full database
os.environ.pop("SC_DATA_DB_PATH", None)
os.environ.setdefault("SC_DATA_NO_UPDATE", "1")

from sc_data import db  # noqa: E402

# servers and regions that the tests look for, and the servers with rare features
AWS_SERIES = "('t3', 'm7g', 'g5')"
SERVERS = f"""(
    SELECT vendor_id, server_id FROM src.server
    WHERE vendor_id = 'hcloud'
       OR (vendor_id = 'aws' AND series IN {AWS_SERIES})
       OR accelerator_type NOT IN ('GPU')
)"""
ROWS_TO_KEEP = {
    "server_price": f"""
        region_id IN ('us-east-1', 'eu-central-1')
        OR (vendor_id, server_id) IN {SERVERS}""",
    "benchmark_score": f"""
        resource_type = 'DATABASE'
        OR benchmark_id IN ('stress_ng:best1', 'stress_ng:bestn')
        OR (vendor_id, resource_id) IN {SERVERS}""",
}


def create_small_db(source: str, target: str) -> None:
    conn = sqlite3.connect(target)
    conn.execute("ATTACH ? AS src", (source,))
    tables = conn.execute(
        "SELECT name, sql FROM src.sqlite_master "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    for name, sql in tables:
        conn.execute(sql)
        where = ROWS_TO_KEEP.get(name, "true")
        conn.execute(f'INSERT INTO "{name}" SELECT * FROM src."{name}" WHERE {where}')
    conn.commit()
    conn.close()


if __name__ == "__main__":
    path = os.path.join(tempfile.gettempdir(), "sc-data-small.db")
    # replaced in one step, as another test run might be reading the previous file
    new_path = f"{path}.{os.getpid()}"
    create_small_db(db.path, new_path)
    os.replace(new_path, path)
    print(path)
