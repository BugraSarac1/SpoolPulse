"""SQLite / SQLAlchemy kurulumu."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.timeutil import UTCDateTime


class Base(DeclarativeBase):
    pass


def make_engine(db_path: Path) -> Engine:
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 30},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record):  # pragma: no cover - trivial
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.close()

    return engine


def make_session_factory(engine: Engine) -> sessionmaker:
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=False, future=True)


def init_db(engine: Engine) -> None:
    from app import models  # noqa: F401  (tabloları kaydet)

    Base.metadata.create_all(engine)
    _migrate(engine)


def _migrate(engine: Engine) -> None:
    """Eski veritabanını yerinde günceller; tekrar çalıştırmak zararsızdır.

    - Modelde olup tabloda olmayan sütunlar eklenir.
    - Saat dilimi eki olmayan eski kayıtlar (hepsi UTC idi) '...Z' biçimine çevrilir.
    """
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            existing = {row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info({table.name})")}
            for col in table.columns:
                if col.name not in existing:
                    ddl = col.type.compile(dialect=engine.dialect)
                    if col.nullable:
                        default = ""
                    elif col.server_default is not None:
                        default = f" NOT NULL DEFAULT '{col.server_default.arg}'"
                    else:
                        default = " NOT NULL DEFAULT ''"
                    conn.exec_driver_sql(f"ALTER TABLE {table.name} ADD COLUMN {col.name} {ddl}{default}")
                if isinstance(col.type, UTCDateTime):
                    conn.exec_driver_sql(
                        f"UPDATE {table.name} SET {col.name} = substr(replace({col.name}, ' ', 'T'), 1, 19) || 'Z' "
                        f"WHERE {col.name} IS NOT NULL AND substr({col.name}, -1) != 'Z'"
                    )


@contextmanager
def session_scope(factory: sessionmaker) -> Iterator[Session]:
    """İşlem kapsamı: hata olursa rollback, yoksa commit."""
    session: Session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
