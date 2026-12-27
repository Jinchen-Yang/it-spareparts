"""Fail before pytest if the hosted shard has no dedicated local PostgreSQL 15."""

import os


def check_target(database, test_database, port):
    if not port.isascii() or not port.isdecimal() or not 1024 < int(port) < 65536:
        raise ValueError("Missing or invalid PostgreSQL service port")
    expected = f"postgresql+psycopg://shop:shop@127.0.0.1:{port}/shop_test"
    if database != expected or test_database != expected:
        raise ValueError("Both database URLs must target this shard's loopback service")


def main():
    import psycopg

    port = os.environ.get("SHOP_SERVICE_PORT", "")
    check_target(os.environ.get("DATABASE_URL"), os.environ.get("TEST_DATABASE_URL"), port)
    with psycopg.connect(host="127.0.0.1", port=port, dbname="shop_test",
                         user="shop", password="shop", connect_timeout=5) as connection:
        identity = connection.execute(
            "SELECT current_database(), current_user, current_setting('server_version_num')::int / 10000"
        ).fetchone()
        if identity != ("shop_test", "shop", 15):
            raise RuntimeError("Unexpected PostgreSQL service identity")


if __name__ == "__main__":
    main()
