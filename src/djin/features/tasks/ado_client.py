"""
ABOUTME: Azure DevOps REST API client for fetching work items.
ABOUTME: Uses WIQL queries and PAT authentication to retrieve tasks worked on for a given date.
"""

import os
from typing import Any, Dict, List

import requests
from loguru import logger

from djin.common.errors import AzureDevOpsError

# States in which an item is being worked on. Approved is left out: it is backlog that has
# been accepted and not started.
IN_PROGRESS_STATES = ("In Progress", "Committed", "Active", "Resolved", "Doing")

# States an item reaches when its work is finished. Ready for test counts, because the
# work ends there and someone else sets Done after testing.
FINISHED_STATES = ("Done", "Ready for test", "Closed")

# Types that group other items and are not worked on themselves.
CONTAINER_TYPES = ("Epic", "Feature")


def _get_ado_headers() -> Dict[str, str]:
    """Build HTTP headers with PAT-based Basic auth."""
    pat = os.environ.get("ADO_PAT")
    if not pat:
        raise AzureDevOpsError("ADO_PAT environment variable is not set.")
    return {
        "Content-Type": "application/json",
        "Authorization": f"Basic {_encode_pat(pat)}",
    }


def _encode_pat(pat: str) -> str:
    """Encode PAT for Basic auth (username is empty, password is the PAT)."""
    import base64

    token = base64.b64encode(f":{pat}".encode()).decode()
    return token


def _next_day(date_str: str) -> str:
    """Return the date string for the day after date_str."""
    from datetime import datetime, timedelta

    dt = datetime.strptime(date_str, "%Y-%m-%d")
    return (dt + timedelta(days=1)).strftime("%Y-%m-%d")


def _quoted(values: tuple[str, ...]) -> str:
    """Write values as the comma-separated quoted list a WIQL IN clause takes."""
    return ", ".join(f"'{value}'" for value in values)


def _execute_wiql(base_url: str, headers: Dict[str, str], wiql_query: str) -> List[int]:
    """Run a WIQL query and return the matching work item IDs."""
    wiql_url = f"{base_url}/_apis/wit/wiql?api-version=7.1"
    logger.debug(f"WIQL: {wiql_query}")
    response = requests.post(
        wiql_url,
        headers=headers,
        json={"query": wiql_query},
        timeout=30,
    )
    if not response.ok:
        body = response.text
        logger.error(f"WIQL query failed ({response.status_code}): {body}")
        raise AzureDevOpsError(f"WIQL query failed ({response.status_code}): {body}")

    return [ref["id"] for ref in response.json().get("workItems", [])]


def get_current_user(org: str) -> Dict[str, str]:
    """
    Return identity info for the PAT-authenticated user under the given ADO org.

    Returns:
        Dict with keys 'displayName', 'email', 'id' (any may be empty if not provided).

    Raises:
        AzureDevOpsError: If ADO_PAT is missing or the connectionData call fails.
    """
    headers = _get_ado_headers()
    url = f"https://dev.azure.com/{org}/_apis/connectionData?api-version=7.1"
    response = requests.get(url, headers=headers, timeout=15)
    if not response.ok:
        raise AzureDevOpsError(
            f"connectionData failed ({response.status_code}): {response.text[:200]}"
        )
    user = response.json().get("authenticatedUser", {}) or {}
    properties = user.get("properties", {}) or {}
    account = properties.get("Account", {}) or {}
    return {
        "displayName": user.get("providerDisplayName", "") or "",
        "email": account.get("$value", "") or "",
        "id": user.get("id", "") or "",
    }


def get_worked_on_items(org: str, project: str, date_str: str, key_prefix: str = "DA") -> List[Dict[str, Any]]:
    """
    Fetch work items assigned to the authenticated user that were active on the given date.

    Args:
        org: Azure DevOps organization name.
        project: Azure DevOps project name.
        date_str: Date in YYYY-MM-DD format.
        key_prefix: Prefix for the normalized work item key (e.g. "DA-123").

    Returns:
        List of normalized task dicts with keys: key, summary, status, type, priority,
        assignee, worklog_seconds.

    Raises:
        AzureDevOpsError: If the API call fails.
    """
    headers = _get_ado_headers()
    base_url = f"https://dev.azure.com/{org}/{project}"

    end_of_date = f"{date_str}T23:59:59Z"

    # Both queries read the items as they stood at the end of the date (ASOF), so a state an
    # item moved to afterwards does not change what a past date answers.

    # Query A: items whose state moved to a finished one on the target date. An edit that
    # leaves the state alone, such as a comment from someone else, does not count as work.
    finished_query = (
        "SELECT [System.Id] FROM WorkItems "
        "WHERE [System.AssignedTo] = @Me "
        "AND [System.TeamProject] = @project "
        f"AND [Microsoft.VSTS.Common.StateChangeDate] >= '{date_str}' "
        f"AND [Microsoft.VSTS.Common.StateChangeDate] < '{_next_day(date_str)}' "
        f"AND [System.State] IN ({_quoted(FINISHED_STATES)}) "
        f"AND [System.WorkItemType] NOT IN ({_quoted(CONTAINER_TYPES)}) "
        f"ASOF '{end_of_date}'"
    )

    logger.info(f"Executing WIQL queries against {org}/{project} for date {date_str}")
    finished_ids = _execute_wiql(base_url, headers, finished_query)
    logger.info(f"Query A (finished on date): {len(finished_ids)} work items")

    # Query B: items that were in progress at the end of the target date.
    in_progress_query = (
        "SELECT [System.Id] FROM WorkItems "
        "WHERE [System.AssignedTo] = @Me "
        "AND [System.TeamProject] = @project "
        f"AND [System.State] IN ({_quoted(IN_PROGRESS_STATES)}) "
        f"AND [System.WorkItemType] NOT IN ({_quoted(CONTAINER_TYPES)}) "
        f"ASOF '{end_of_date}'"
    )
    in_progress_ids = _execute_wiql(base_url, headers, in_progress_query)
    logger.info(f"Query B (in progress at end of date): {len(in_progress_ids)} work items")

    # Combine and deduplicate, preserving order (finished-on-date first)
    seen: set[int] = set()
    all_ids: List[int] = []
    for wid in finished_ids + in_progress_ids:
        if wid not in seen:
            seen.add(wid)
            all_ids.append(wid)

    if not all_ids:
        logger.info(f"No work items found for {date_str}")
        return []

    logger.info(f"Found {len(all_ids)} unique work item IDs, fetching details")

    # Fetch full details via batch endpoint
    batch_url = (
        f"https://dev.azure.com/{org}/_apis/wit/workitemsbatch?api-version=7.1"
    )
    batch_response = requests.post(
        batch_url,
        headers=headers,
        json={
            "ids": all_ids,
            "fields": [
                "System.Id",
                "System.Title",
                "System.State",
                "System.WorkItemType",
                "Microsoft.VSTS.Common.Priority",
                "System.AssignedTo",
            ],
        },
        timeout=30,
    )
    if not batch_response.ok:
        body = batch_response.text
        logger.error(f"Batch fetch failed ({batch_response.status_code}): {body}")
        raise AzureDevOpsError(f"Batch work item fetch failed ({batch_response.status_code}): {body}")

    raw_items = batch_response.json().get("value", [])
    logger.info(f"Fetched details for {len(raw_items)} work items")

    return [_normalize_work_item(item, key_prefix) for item in raw_items]


def _normalize_work_item(item: Dict[str, Any], key_prefix: str = "DA") -> Dict[str, Any]:
    """Convert an ADO work item response into the normalized task dict format."""
    fields = item.get("fields", {})
    item_id = item.get("id", fields.get("System.Id", 0))
    assigned_to = fields.get("System.AssignedTo", {})

    return {
        "key": f"{key_prefix}-{item_id}",
        "summary": fields.get("System.Title", ""),
        "status": fields.get("System.State", ""),
        "type": fields.get("System.WorkItemType", ""),
        "priority": str(fields.get("Microsoft.VSTS.Common.Priority", "")),
        "assignee": assigned_to.get("displayName", "") if isinstance(assigned_to, dict) else str(assigned_to),
        "worklog_seconds": 0,
    }
