"""
Tiny schema upgrader
====================
``db.create_all()`` creates missing *tables* but never adds *columns* to tables
that already exist. This app ships with a pre-seeded ``instance/database.db``,
so on startup we diff the SQLAlchemy metadata against the live database and
``ALTER TABLE ... ADD COLUMN`` anything new, then backfill defaults.

Deliberately dependency-free (no Alembic) and safe to run on every boot.
"""

from sqlalchemy import inspect, text

from models import db


def _default_literal(column):
    """Best-effort Python default for backfilling existing rows."""
    default = getattr(column, "default", None)
    arg = getattr(default, "arg", None)
    if callable(arg) or arg is None:
        return None
    if isinstance(arg, bool):
        return int(arg)
    if isinstance(arg, (int, float, str)):
        return arg
    return None


def ensure_schema(app):
    """Add any missing columns to existing tables. Returns a list of changes."""
    changes = []
    with app.app_context():
        engine = db.engine
        inspector = inspect(engine)
        existing_tables = set(inspector.get_table_names())

        for table in db.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue                       # create_all() handles new tables
            live_columns = {c["name"] for c in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in live_columns:
                    continue
                ddl_type = column.type.compile(dialect=engine.dialect)
                statement = (f'ALTER TABLE "{table.name}" '
                             f'ADD COLUMN "{column.name}" {ddl_type}')
                with engine.begin() as conn:
                    conn.execute(text(statement))
                    literal = _default_literal(column)
                    if literal is not None:
                        conn.execute(
                            text(f'UPDATE "{table.name}" SET "{column.name}" = :v '
                                 f'WHERE "{column.name}" IS NULL'),
                            {"v": literal},
                        )
                changes.append(f"{table.name}.{column.name}")

        if changes:
            app.logger.warning("Schema upgraded: %s", ", ".join(changes))
        return changes
