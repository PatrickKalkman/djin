"""
ABOUTME: Tests for the Azure DevOps work item client.
ABOUTME: Checks which work items count as worked on for a date, by the WIQL the client sends.
"""

from typing import Any

import pytest

from djin.features.tasks import ado_client


class BatchResponse:
    """The work item batch endpoint's answer, holding the items it was asked for."""

    ok = True

    def __init__(self, ids: list[int]):
        self.ids = ids

    def json(self) -> dict[str, Any]:
        return {
            "value": [
                {"id": wid, "fields": {"System.Title": f"Item {wid}", "System.State": "Committed"}}
                for wid in self.ids
            ]
        }


@pytest.fixture
def sent_queries(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Answer every WIQL query with nothing and keep the queries that were sent."""
    queries: list[str] = []

    def answer(base_url: str, headers: dict[str, str], wiql_query: str) -> list[int]:
        queries.append(wiql_query)
        return []

    monkeypatch.setenv("ADO_PAT", "test-pat")
    monkeypatch.setattr(ado_client, "_execute_wiql", answer)
    return queries


def finished_query(queries: list[str]) -> str:
    return next(query for query in queries if "StateChangeDate" in query)


def in_progress_query(queries: list[str]) -> str:
    return next(query for query in queries if "StateChangeDate" not in query)


def test_an_item_finished_on_the_date_is_found_by_when_its_state_changed(sent_queries: list[str]) -> None:
    ado_client.get_worked_on_items("org", "Fieldflow", "2026-11-28")

    query = finished_query(sent_queries)
    assert "[Microsoft.VSTS.Common.StateChangeDate] >= '2026-11-28'" in query
    assert "[Microsoft.VSTS.Common.StateChangeDate] < '2026-11-29'" in query
    assert "[System.State] IN ('Done', 'Ready for test', 'Closed')" in query


def test_a_finished_item_is_read_as_it_stood_at_the_end_of_the_date(sent_queries: list[str]) -> None:
    ado_client.get_worked_on_items("org", "Fieldflow", "2026-11-28")

    assert finished_query(sent_queries).endswith("ASOF '2026-11-28T23:59:59Z'")


def test_an_item_someone_else_edited_on_the_date_is_not_worked_on(sent_queries: list[str]) -> None:
    ado_client.get_worked_on_items("org", "Fieldflow", "2026-11-28")

    assert not any("System.ChangedDate" in query for query in sent_queries)


def test_an_item_in_progress_at_the_end_of_the_date_is_worked_on(sent_queries: list[str]) -> None:
    ado_client.get_worked_on_items("org", "Fieldflow", "2026-11-28")

    query = in_progress_query(sent_queries)
    assert "[System.State] IN ('In Progress', 'Committed', 'Active', 'Resolved', 'Doing')" in query
    assert query.endswith("ASOF '2026-11-28T23:59:59Z'")


def test_backlog_that_is_approved_but_not_started_is_not_worked_on(sent_queries: list[str]) -> None:
    ado_client.get_worked_on_items("org", "Fieldflow", "2026-11-28")

    assert not any("'Approved'" in query for query in sent_queries)


def test_epics_and_features_are_left_out(sent_queries: list[str]) -> None:
    ado_client.get_worked_on_items("org", "Fieldflow", "2026-11-28")

    assert len(sent_queries) == 2
    for query in sent_queries:
        assert "[System.WorkItemType] NOT IN ('Epic', 'Feature')" in query


def test_an_item_found_both_ways_is_returned_once(monkeypatch: pytest.MonkeyPatch) -> None:
    def answer(base_url: str, headers: dict[str, str], wiql_query: str) -> list[int]:
        return [7, 8] if "StateChangeDate" in wiql_query else [8, 9]

    asked_for: list[int] = []

    def batch(url: str, headers: dict[str, str], json: dict[str, Any], timeout: int) -> BatchResponse:
        asked_for.extend(json["ids"])
        return BatchResponse(json["ids"])

    monkeypatch.setenv("ADO_PAT", "test-pat")
    monkeypatch.setattr(ado_client, "_execute_wiql", answer)
    monkeypatch.setattr(ado_client.requests, "post", batch)

    items = ado_client.get_worked_on_items("org", "Fieldflow", "2026-11-28", key_prefix="FF")

    assert asked_for == [7, 8, 9]
    assert [item["key"] for item in items] == ["FF-7", "FF-8", "FF-9"]
