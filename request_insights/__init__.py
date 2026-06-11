"""Request-level insight extraction for LLM proxy feed data."""

__all__ = [
    "EXTRACTORS",
    "REQUEST_INSIGHTS_COLUMNS",
    "create_table_columns_sql",
    "dataset_record",
    "process_request",
]


def __getattr__(name: str):
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from . import pipeline

    return pipeline.__dict__[name]
