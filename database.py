import os
from contextlib import contextmanager

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

# Load environment variables from .env file
load_dotenv()

from credential_config import database_url, production

SQLALCHEMY_DATABASE_URL = database_url()
try:
    engine = create_engine(
        SQLALCHEMY_DATABASE_URL, pool_pre_ping=True, hide_parameters=True
    )
except Exception:
    raise RuntimeError("Invalid database configuration") from None

if production():
    from sqlalchemy import event

    @event.listens_for(engine, "do_connect")
    def connect_without_sensitive_details(dialect, conn_rec, cargs, cparams):
        try:
            return dialect.connect(*cargs, **cparams)
        except Exception:
            raise RuntimeError("Database connection failed") from None


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def get_db_context():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
