"""Source connectors. `resolve(uri)` picks the one that understands a URI.

Order matters: the first connector whose `accepts` is true wins, so the
specific schemes come before the catch-alls (any `scheme://` is SQL, any
other http URL is an API).
"""
from __future__ import annotations

from .api import APIConnector
from .base import ChunkWriter, Connector, Context, Probe
from .code import DuckSQLConnector, NotebookConnector, PythonConnector
from .files import FileConnector
from .huggingface import HuggingFaceConnector
from .sql import SQLConnector

REGISTRY: list[type[Connector]] = [
    HuggingFaceConnector,
    NotebookConnector,
    PythonConnector,
    DuckSQLConnector,
    FileConnector,
    APIConnector,
    SQLConnector,
]
BY_KIND = {c.kind: c for c in REGISTRY}


def resolve(uri: str, options: dict | None = None, kind: str = "auto") -> Connector:
    if kind and kind != "auto":
        if kind not in BY_KIND:
            raise ValueError(f"unknown source type {kind}; known: {sorted(BY_KIND)}")
        return BY_KIND[kind](uri, options)
    for cls in REGISTRY:
        if cls.accepts(uri):
            return cls(uri, options)
    raise ValueError(f"no connector understands {uri!r}. Try `datawork sources` for the forms it takes.")


__all__ = ["resolve", "REGISTRY", "Connector", "Context", "Probe", "ChunkWriter"]
