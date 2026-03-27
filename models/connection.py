import os

import duckdb


def get_duckdb_connection():
    """Create a DuckDB connection using a safe local path or in-memory DB.

    Set DUCKDB_PATH in your .env to persist data in a local file.
    Example: DUCKDB_PATH=./data/aga.duckdb
    """
    db_path = os.getenv("DUCKDB_PATH", ":memory:")
    return duckdb.connect(database=db_path)
