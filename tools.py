"""The agent's tools: Prometheus, Confluence runbooks, Elasticsearch logs.

Each tool has:
  - a JSON schema (what Claude sees and fills in)
  - a Python implementation that runs in mock OR live mode

In mock mode the tools return canned data so the whole agent runs with no infra.
In live mode they hit the real endpoints configured in config.py / .env.

A tool returns a plain string (the `tool_result` content). On failure it returns
an error string and the loop marks the result with is_error=True.
"""
from __future__ import annotations

import json

import requests

import config


class ToolError(Exception):
    """Raised by a tool when it cannot complete; surfaced back to Claude."""


# ---------------------------------------------------------------------------
# Tool 1: Prometheus metrics
# ---------------------------------------------------------------------------

def query_prometheus(query: str, lookback_minutes: int = 30) -> str:
    if config.TOOL_MODE == "mock":
        return _mock_prometheus(query)
    try:
        # Instant query is the simplest starting point. For ranges, use
        # /api/v1/query_range with start/end/step — left as an exercise.
        resp = requests.get(
            f"{config.PROMETHEUS_URL}/api/v1/query",
            params={"query": query},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("status") != "success":
            raise ToolError(f"Prometheus error: {data}")
        results = data["data"]["result"]
        if not results:
            return f"No series matched `{query}`."
        lines = [f"Query `{query}` returned {len(results)} series:"]
        for series in results[:10]:
            metric = series.get("metric", {})
            value = series.get("value", ["", "?"])[1]
            lines.append(f"  {json.dumps(metric)} = {value}")
        return "\n".join(lines)
    except requests.RequestException as exc:
        raise ToolError(f"Could not reach Prometheus at {config.PROMETHEUS_URL}: {exc}")


def _mock_prometheus(query: str) -> str:
    q = query.lower()
    if "error" in q or "5xx" in q or "http_requests" in q:
        return (
            f"Query `{query}` (last 30m):\n"
            "  payment-service 5xx rate: 0.2% baseline -> 18% starting 14:32 UTC\n"
            "  other services: flat at baseline\n"
            "  The spike begins ~2 min after the 14:30 deploy window."
        )
    if "latency" in q or "duration" in q or "p99" in q:
        return (
            f"Query `{query}` (last 30m):\n"
            "  payment-service p99 latency: 120ms -> 4200ms at 14:32 UTC\n"
            "  db connection pool wait time climbing in lockstep."
        )
    if "cpu" in q or "memory" in q:
        return (
            f"Query `{query}` (last 30m):\n"
            "  payment-service CPU and memory within normal range (no saturation)."
        )
    return f"Query `{query}` (last 30m): no significant anomaly detected in matched series."


# ---------------------------------------------------------------------------
# Runbook search (Confluence) has MOVED to an MCP server:
#   mcp_servers/runbooks_server.py
# The agent discovers and calls it over MCP at runtime (see agent.py) instead of
# importing it here. This file now holds only the in-process custom tools.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Tool 2: Elasticsearch / EFK logs
# ---------------------------------------------------------------------------

def search_logs(query: str, lookback_minutes: int = 30, service: str | None = None) -> str:
    if config.TOOL_MODE == "mock":
        return _mock_logs(query, service)
    try:
        must = [{"query_string": {"query": query}}]
        if service:
            must.append({"match": {"kubernetes.labels.app": service}})
        body = {
            "size": 20,
            "sort": [{"@timestamp": "desc"}],
            "query": {
                "bool": {
                    "must": must,
                    "filter": [{"range": {"@timestamp": {"gte": f"now-{lookback_minutes}m"}}}],
                }
            },
        }
        headers = {"Content-Type": "application/json"}
        if config.ELASTICSEARCH_API_KEY:
            headers["Authorization"] = f"ApiKey {config.ELASTICSEARCH_API_KEY}"
        resp = requests.post(
            f"{config.ELASTICSEARCH_URL}/{config.ELASTICSEARCH_INDEX}/_search",
            json=body,
            headers=headers,
            timeout=15,
        )
        resp.raise_for_status()
        hits = resp.json().get("hits", {}).get("hits", [])
        if not hits:
            return f"No logs matched `{query}` in the last {lookback_minutes}m."
        lines = [f"Log search `{query}` — {len(hits)} recent matches:"]
        for h in hits[:15]:
            src = h.get("_source", {})
            ts = src.get("@timestamp", "")
            msg = src.get("message", json.dumps(src))[:200]
            lines.append(f"  [{ts}] {msg}")
        return "\n".join(lines)
    except requests.RequestException as exc:
        raise ToolError(f"Could not reach Elasticsearch: {exc}")


def _mock_logs(query: str, service: str | None) -> str:
    q = query.lower()
    if "error" in q or "exception" in q or "5xx" in q or "timeout" in q:
        return (
            f"Log search `{query}` — recent matches (payment-service):\n"
            "  [14:32:07] ERROR HikariPool-1 - Connection is not available, request timed out after 30000ms\n"
            "  [14:32:07] ERROR Failed to acquire DB connection (pool exhausted, active=10 max=10)\n"
            "  [14:31:58] INFO  Started payment-service build sha 9f2c1a (deploy by argocd)\n"
            "  The errors begin immediately after the new build started."
        )
    return f"Log search `{query}`: no matching error logs found."


# ---------------------------------------------------------------------------
# Tool registry — schemas (for Claude) + dispatch (for us)
# ---------------------------------------------------------------------------

TOOLS = [
    {
        "name": "query_prometheus",
        "description": (
            "Query Prometheus for metrics/time series (error rates, latency, CPU, "
            "memory, custom app metrics). Use this to spot anomalies and correlate "
            "them with the alert's timeframe."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "PromQL query, e.g. rate(http_requests_total{status=~\"5..\"}[5m])"},
                "lookback_minutes": {"type": "integer", "description": "How far back to look (default 30)"},
            },
            "required": ["query"],
        },
    },
]

# The Elasticsearch log-search tool is exposed only when enabled via env var.
# If disabled, it's absent from TOOLS (the agent never sees it) and from dispatch.
_ELASTICSEARCH_TOOL = {
    "name": "search_logs",
    "description": (
        "Search application logs in Elasticsearch (EFK) for errors, stack traces, "
        "and events. Use to find what actually failed and when, and to correlate "
        "with metric anomalies or deploys."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Lucene query, e.g. 'level:ERROR AND connection'"},
            "lookback_minutes": {"type": "integer", "description": "How far back to look (default 30)"},
            "service": {"type": "string", "description": "Optional service/app name to scope the search"},
        },
        "required": ["query"],
    },
}

_DISPATCH = {
    "query_prometheus": query_prometheus,
}

if config.ENABLE_ELASTICSEARCH:
    TOOLS.append(_ELASTICSEARCH_TOOL)
    _DISPATCH["search_logs"] = search_logs


def run_tool(name: str, tool_input: dict) -> tuple[str, bool]:
    """Execute a tool by name. Returns (result_text, is_error)."""
    fn = _DISPATCH.get(name)
    if fn is None:
        return f"Unknown tool: {name}", True
    try:
        return fn(**tool_input), False
    except ToolError as exc:
        return str(exc), True
    except Exception as exc:  # noqa: BLE001 - surface anything back to the model
        return f"Tool {name} crashed: {exc}", True
