import unittest
from unittest.mock import MagicMock

from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from sqlalchemy import text

from shared.db import (
    DatabaseConfigError,
    check_database_connection,
    create_db_engine,
    create_session_factory,
    enable_hnsw_iterative_scan,
    get_session,
    resolve_database_url,
)


class DatabaseLayerTests(unittest.TestCase):
    def test_resolve_database_url_rejects_empty(self):
        with self.assertRaises(DatabaseConfigError):
            resolve_database_url("")
        with self.assertRaises(DatabaseConfigError):
            resolve_database_url("   ")

    def test_resolve_database_url_returns_stripped_value(self):
        self.assertEqual(
            resolve_database_url("  sqlite:///:memory:  "),
            "sqlite:///:memory:",
        )

    def test_create_db_engine_validates_pool_settings_for_postgres(self):
        with self.assertRaises(DatabaseConfigError):
            create_db_engine(
                "postgresql+psycopg://u:p@localhost:5432/db",
                pool_size=0,
            )
        with self.assertRaises(DatabaseConfigError):
            create_db_engine(
                "postgresql+psycopg://u:p@localhost:5432/db",
                max_overflow=-1,
            )

    def test_session_commit_and_rollback(self):
        engine = create_db_engine("sqlite:///:memory:")
        try:
            with engine.begin() as conn:
                conn.execute(text("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)"))

            factory = create_session_factory(engine)
            with get_session(factory) as session:
                session.execute(text("INSERT INTO items (id, name) VALUES (1, 'committed')"))

            with self.assertRaises(RuntimeError):
                with get_session(factory) as session:
                    session.execute(text("INSERT INTO items (id, name) VALUES (2, 'rolled_back')"))
                    raise RuntimeError("force rollback")

            with engine.connect() as conn:
                rows = conn.execute(text("SELECT id, name FROM items ORDER BY id")).fetchall()
            self.assertEqual(rows, [(1, "committed")])
        finally:
            engine.dispose()

    def test_check_database_connection_sqlite(self):
        engine = create_db_engine("sqlite:///:memory:")
        try:
            status = check_database_connection(engine)
            self.assertTrue(status["ok"])
            self.assertEqual(status["dialect"], "sqlite")
            self.assertIsNone(status["pgvector_version"])
        finally:
            engine.dispose()

    def test_enable_hnsw_iterative_scan_validates_mode_and_executes_on_postgres(self):
        fake_session = MagicMock()
        fake_session.get_bind.return_value.dialect.name = "postgresql"

        enable_hnsw_iterative_scan(fake_session, "relaxed_order")
        executed_sql = str(fake_session.execute.call_args.args[0])
        self.assertEqual(executed_sql, "SET LOCAL hnsw.iterative_scan = relaxed_order")

        with self.assertRaises(ValueError):
            enable_hnsw_iterative_scan(fake_session, "invalid; DROP TABLE meetings")

    def test_enable_hnsw_iterative_scan_noop_on_non_postgres(self):
        fake_session = MagicMock()
        fake_session.get_bind.return_value.dialect.name = "sqlite"

        enable_hnsw_iterative_scan(fake_session, "relaxed_order")
        fake_session.execute.assert_not_called()

    def test_alembic_has_single_head_revision(self):
        cfg = AlembicConfig("alembic.ini")
        script = ScriptDirectory.from_config(cfg)
        heads = script.get_heads()
        self.assertEqual(heads, ["0004_transcripts_and_vectors"])


if __name__ == "__main__":
    unittest.main()
