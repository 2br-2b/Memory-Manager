"""
Direct asyncpg migration runner — replaces subprocess alembic call.
Reads SQL from migrations/versions/ and applies unapplied revisions.
"""
from __future__ import annotations

import logging
import types
from pathlib import Path

import asyncpg

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).parent.parent.parent / "migrations" / "versions"


async def run_migrations(dsn: str) -> None:
    """
    Apply all unapplied migrations in order.
    Creates a simple alembic_version table to track state.
    Idempotent — safe to call on every startup.
    """
    conn = await asyncpg.connect(dsn=dsn)
    try:
        # Create version tracking table if needed
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS alembic_version (
                version_num TEXT PRIMARY KEY
            )
        """)

        applied = {
            row["version_num"]
            for row in await conn.fetch("SELECT version_num FROM alembic_version")
        }

        # Collect migration files sorted by revision prefix
        migration_files = sorted(f for f in MIGRATIONS_DIR.glob("*.py") if f.name != "__init__.py")

        for path in migration_files:
            # Import and run the upgrade() function
            import importlib.util
            spec = importlib.util.spec_from_file_location(path.stem, path)
            if spec is None or spec.loader is None:
                logger.warning("Could not load migration spec for %s, skipping", path)
                continue
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)

            revision = getattr(mod, "revision", path.stem)
            if revision in applied:
                continue

            logger.info("Applying migration [revision=%s]", revision)
            # Run the upgrade SQL inside a transaction
            async with conn.transaction():
                # mod.upgrade() uses op.execute() which we mock with a simple runner
                sql_runner = _SQLRunner(conn)
                await sql_runner.run_upgrade(mod)
                await conn.execute(
                    "INSERT INTO alembic_version (version_num) VALUES ($1)", revision
                )
            logger.info("Migration applied [revision=%s]", revision)

    finally:
        await conn.close()


class _SQLRunner:
    """Minimal op.execute() shim so migration files can be run without alembic."""

    def __init__(self, conn: asyncpg.Connection):
        self._conn = conn
        self._statements: list[str] = []

    async def run_upgrade(self, mod: types.ModuleType) -> None:
        """
        Collect SQL from op.execute() calls then run them.
        Patches the 'op' global that migration files import from alembic.
        """
        import sys
        import types

        # Create a fake alembic.op module as a real ModuleType
        fake_op_mod = types.ModuleType("alembic.op")
        setattr(fake_op_mod, "execute", self._collect_sql)
        fake_alembic = types.ModuleType("alembic")
        setattr(fake_alembic, "op", fake_op_mod)
        sys.modules.setdefault("alembic", fake_alembic)
        sys.modules.setdefault("alembic.op", fake_op_mod)

        # Patch op in the migration module's globals
        setattr(mod, "op", fake_op_mod)
        mod.upgrade()

        # Run all collected SQL statements
        for stmt in self._statements:
            # Split on semicolons to handle multi-statement blocks
            for sql in _split_sql(stmt):
                sql = sql.strip()
                if sql:
                    await self._conn.execute(sql)

    def _collect_sql(self, sql: str) -> None:
        self._statements.append(sql)


def _split_sql(sql: str) -> list[str]:
    """
    Split a SQL string into individual statements at semicolons,
    but not semicolons inside function bodies ($$...$$).
    """
    statements: list[str] = []
    current: list[str] = []
    in_dollar_quote = False
    i = 0

    while i < len(sql):
        # Detect $$ dollar-quoting
        if sql[i:i+2] == "$$":
            in_dollar_quote = not in_dollar_quote
            current.append("$$")
            i += 2
            continue

        if sql[i] == ";" and not in_dollar_quote:
            stmt = "".join(current).strip()
            if stmt:
                statements.append(stmt)
            current = []
            i += 1
            continue

        current.append(sql[i])
        i += 1

    # Remaining content
    stmt = "".join(current).strip()
    if stmt:
        statements.append(stmt)

    return statements
