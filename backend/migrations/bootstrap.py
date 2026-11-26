from sqlalchemy import inspect, text

from src.config.database import Base, engine
from src.models import account, dataset, renumber, review, run  # noqa: F401


# 早期快照库可能已存在 analysis_runs / datasets 表，create_all 不会补列；
# 这里做最小限度的幂等 ADD COLUMN，保证旧卷也能运行分组新鲜度逻辑。
_EXTRA_COLUMNS = {
    'analysis_runs': {
        'grouping_signature': 'VARCHAR(64)',
        'chains_signature': 'VARCHAR(64)',
        'source_revision': 'INTEGER NOT NULL DEFAULT 0',
        'grouping_stale': 'BOOLEAN NOT NULL DEFAULT 0',
        'recompute_count': 'INTEGER NOT NULL DEFAULT 0',
        'last_recomputed_at': 'VARCHAR(32)',
        'recomputed_from_id': 'INTEGER REFERENCES analysis_runs(id)',
    },
    'datasets': {
        'revision': 'INTEGER NOT NULL DEFAULT 0',
    },
}


def _add_missing_columns():
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    with engine.begin() as connection:
        for table, columns in _EXTRA_COLUMNS.items():
            if table not in existing_tables:
                continue
            present = {column['name'] for column in inspector.get_columns(table)}
            for name, declaration in columns.items():
                if name not in present:
                    connection.execute(text(f'ALTER TABLE {table} ADD COLUMN {name} {declaration}'))


def bootstrap():
    Base.metadata.create_all(engine)
    _add_missing_columns()
