"""Every GraphQL document must be valid against the server's schema.

``schema.graphql`` is a copy of the server's schema (the player repository
keeps the same copy in ``lib/graphql``); refresh it when the server changes.
"""

from __future__ import annotations

from pathlib import Path

from graphql import build_schema, parse, validate
import pytest

from custom_components.ister import queries

SCHEMA = build_schema((Path(__file__).parent / "schema.graphql").read_text())
DOCUMENTS = {
    name: value
    for name, value in vars(queries).items()
    if name.isupper() and not name.startswith("_") and isinstance(value, str)
    # Introspection is validated by every GraphQL server itself.
    and name != "SESSION_FIELDS"
}


@pytest.mark.parametrize("name", sorted(DOCUMENTS))
def test_document_is_valid(name: str) -> None:
    assert validate(SCHEMA, parse(DOCUMENTS[name])) == []
