"""A minimal MCP server exposing runbook search over stdio.

This replaces the in-process `search_runbooks` custom tool. The agent launches
this file as a subprocess, speaks MCP over stdin/stdout, discovers the tool, and
calls it — the same way it would talk to a real vendor MCP server (Atlassian,
Grafana, Elastic). We host it ourselves here so the demo runs offline.

Run standalone to sanity-check it:
    python mcp_servers/runbooks_server.py        # then it waits on stdio
"""
import os
import sys

# Make the project root importable so we can reuse config.py when run as a subprocess.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests  # noqa: E402
from mcp.server.fastmcp import FastMCP  # noqa: E402

import config  # noqa: E402

mcp = FastMCP("runbooks")


@mcp.tool()
def search_runbooks(query: str) -> str:
    """Search Confluence runbooks and past postmortems for known causes,
    mitigation steps, and similar past incidents. Use when you have a hypothesis
    and want to check documented procedures.

    Args:
        query: Keywords, e.g. 'payment service 5xx connection pool'.
    """
    if config.TOOL_MODE == "mock":
        return _mock_runbooks(query)
    # Live mode: query Confluence's search API (read-only).
    cql = f'text ~ "{query}"'
    if config.CONFLUENCE_SPACE_KEY:
        cql = f'space = "{config.CONFLUENCE_SPACE_KEY}" AND {cql}'
    resp = requests.get(
        f"{config.CONFLUENCE_BASE_URL}/rest/api/search",
        params={"cql": cql, "limit": 5},
        auth=(config.CONFLUENCE_EMAIL, config.CONFLUENCE_API_TOKEN),
        timeout=15,
    )
    resp.raise_for_status()
    results = resp.json().get("results", [])
    if not results:
        return f"No runbooks matched `{query}`."
    lines = [f"Runbook search `{query}` — top {len(results)} hits:"]
    for r in results:
        title = r.get("content", {}).get("title", "(untitled)")
        excerpt = r.get("excerpt", "").strip().replace("\n", " ")
        lines.append(f"  - {title}: {excerpt[:200]}")
    return "\n".join(lines)


def _mock_runbooks(query: str) -> str:
    q = query.lower()
    if "payment" in q or "5xx" in q or "error" in q:
        return (
            f"Runbook search `{query}` — top hits:\n"
            "  - 'Payment Service Runbook': Common cause of 5xx spikes is DB connection "
            "pool exhaustion. Check `db_pool_wait_seconds`. Mitigation: roll back the most "
            "recent deploy and raise pool size via the PAYMENT_DB_POOL env var.\n"
            "  - 'Postmortem 2026-02-11': A deploy reduced the pool size from 50 to 10, "
            "causing identical 5xx + latency symptoms. Fixed by rollback."
        )
    if "deploy" in q or "rollback" in q:
        return (
            f"Runbook search `{query}` — top hits:\n"
            "  - 'Deploy & Rollback Runbook': `argocd app rollback <app>` reverts to the "
            "previous synced revision. Deploys are tagged in #deployments."
        )
    return f"Runbook search `{query}`: no clearly relevant runbook found."


if __name__ == "__main__":
    mcp.run()  # stdio transport by default
