"""Initialize only an empty, explicitly named PostgreSQL database."""
import argparse

from sqlalchemy import inspect, text

from alembic import command
from alembic.config import Config


def install(expected_name):
    from database import engine

    if not expected_name or expected_name in ("postgres", "template0", "template1"):
        raise RuntimeError("Use a dedicated application database.")
    with engine.connect() as connection:
        if connection.scalar(text("SELECT current_database()")) != expected_name:
            raise RuntimeError("Database name does not match the configured connection.")
        if inspect(connection).get_table_names():
            raise RuntimeError("Database contains tables. Choose a new empty database.")
    config = Config("alembic.ini")
    command.upgrade(config, "head")
    command.check(config)
    with engine.connect() as connection:
        for table in ("site_config", "users", "bookings", "mobile_sessions", "notices"):
            if connection.scalar(text(f"SELECT count(*) FROM {table}")):
                raise RuntimeError("Expected a fresh database without application data.")
    print("Fresh database initialized. Sign in at /owner_login to create the first property.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", help="Exact name of the new empty database")
    install(parser.parse_args().database)
