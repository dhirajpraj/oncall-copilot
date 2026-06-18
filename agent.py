"""The agent: a manual tool-use loop that investigates an alert and writes an RCA.

This is a *manual* loop (rather than the SDK tool-runner) so you can see every
step — the model's plan, each tool call, the result, and the running token/cost
meter. That visibility is the whole point of the exercise.

Tool sourcing is HYBRID (the production-shaped pattern):
  - Prometheus + Elasticsearch  -> in-process custom tools (tools.py)
  - Runbook search (Confluence) -> discovered & called over MCP (mcp_servers/)

Token guardrails (rung 5):
  (a) HARD BUDGET   — a cumulative full-price-token ceiling. When hit, the loop
                      stops investigating and forces a final RCA from the evidence
                      gathered so far (graceful degradation, not a crash).
  (b) PROMPT CACHE  — the stable system+tools prefix is cached, and a rotating
                      breakpoint caches the growing conversation history, so each
                      step re-reads the prefix at ~0.1x instead of full price.
  (c) RESULT CLIP   — oversized tool outputs are truncated before re-entering the
                      context window, so one chatty tool can't balloon every step.
"""
from __future__ import annotations

import os
import sys

import anthropic
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import config
from tools import TOOLS as CUSTOM_TOOLS
from tools import run_tool as run_custom_tool

SYSTEM = """You are an on-call SRE copilot. Your job is to investigate a production \
alert and produce a root-cause analysis (RCA).

You have tools to:
- query_prometheus: fetch metrics / time series
- search_runbooks: search Confluence runbooks and past postmortems
- search_logs: search application logs in Elasticsearch (EFK)

Approach:
1. Read the alert and form initial hypotheses.
2. Investigate iteratively. Each tool call should be driven by what you learned \
from the previous result — don't fire all tools blindly.
3. Correlate signals across sources (e.g. an error-log spike that lines up with a \
metric anomaly and a recent deploy).
4. Stop investigating once you can explain the likely root cause, or you've \
exhausted the useful avenues.

When done, respond with a concise RCA in this structure:
- **Summary**: one line — the most likely root cause
- **Evidence**: bullets, each citing which tool showed what
- **Root cause**: ranked hypotheses with a confidence level
- **Remediation**: concrete next steps
- **Confidence & gaps**: what you could not verify

Be honest about uncertainty. Do NOT invent metric values or log lines — rely only \
on what the tools actually return."""

# (b) System prompt as a cached block. Tools render before system, so a cache
# breakpoint on the last system block caches tools + system together — the largest
# stable chunk of the request, re-read every step. (If system+tools is below the
# model's min cacheable size, this silently no-ops; the history breakpoint below
# does the heavy lifting once the conversation grows.)
SYSTEM_BLOCKS = [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}]

WRAP_UP_NUDGE = (
    "You have reached your token budget. Stop investigating now and write your best "
    "RCA from the evidence gathered so far. Be explicit about what remains unverified."
)

RUNBOOKS_SERVER = StdioServerParameters(
    command=sys.executable,
    args=[os.path.join(os.path.dirname(__file__), "mcp_servers", "runbooks_server.py")],
    env=os.environ.copy(),
)


def _print(text: str) -> None:
    print(text, flush=True)


def _clip(text: str) -> str:
    """(c) Truncate an oversized tool result before it re-enters the context."""
    limit = config.MAX_TOOL_RESULT_CHARS
    if limit and len(text) > limit:
        dropped = len(text) - limit
        return text[:limit] + f"\n…[truncated {dropped:,} chars to protect the context window]"
    return text


def _mcp_result_text(result) -> tuple[str, bool]:
    parts = [c.text for c in result.content if getattr(c, "type", None) == "text"]
    text = "\n".join(parts) if parts else str(result.content)
    return text, bool(getattr(result, "isError", False))


def _move_breakpoint(new_block: dict, state: dict) -> None:
    """(b) Keep a single rotating cache breakpoint on the latest history turn.

    The API allows at most 4 breakpoints per request, and stale markers in old
    turns would accumulate past that limit — so we clear the previous one before
    marking the new last block.
    """
    if state.get("anchor") is not None:
        state["anchor"].pop("cache_control", None)
    new_block["cache_control"] = {"type": "ephemeral"}
    state["anchor"] = new_block


async def investigate(alert: str) -> str:
    """Run the agent loop on an alert and return the final RCA text."""
    if config.PROVIDER == "bedrock":
        # Uses the standard AWS credential chain (env vars, AWS_PROFILE, or IAM role)
        # + AWS_REGION. No Anthropic API key involved.
        client = anthropic.AsyncAnthropicBedrock(aws_region=config.AWS_REGION)
    else:
        client = anthropic.AsyncAnthropic()  # reads ANTHROPIC_API_KEY from the env

    async with stdio_client(RUNBOOKS_SERVER) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            listed = await session.list_tools()
            mcp_tools = [
                {"name": t.name, "description": t.description, "input_schema": t.inputSchema}
                for t in listed.tools
            ]
            mcp_names = {t["name"] for t in mcp_tools}
            tools = CUSTOM_TOOLS + mcp_tools
            _print(
                f"🔌 MCP server 'runbooks' exposes: {sorted(mcp_names)}\n"
                f"🧰 Custom (in-process) tools: {[t['name'] for t in CUSTOM_TOOLS]}\n"
                f"💰 Token budget: {config.TOKEN_BUDGET:,} full-price tokens"
                f"{' (unlimited)' if not config.TOKEN_BUDGET else ''}\n"
            )

            tool_names = ", ".join(t["name"] for t in tools)
            messages = [{
                "role": "user",
                "content": (
                    f"Production alert:\n\n{alert}\n\n"
                    f"(Tools available to you this run: {tool_names}. Use only these.)"
                ),
            }]
            usage = {"in": 0, "out": 0, "cache_read": 0, "cache_write": 0}
            cache_state: dict = {"anchor": None}
            final_text = ""
            model_kwargs = config.model_params()  # thinking/effort per model generation

            def spent() -> int:
                return usage["in"] + usage["out"]  # full-price tokens only

            for step in range(1, config.MAX_AGENT_STEPS + 1):
                over_budget = config.TOKEN_BUDGET and spent() >= config.TOKEN_BUDGET

                try:
                    if over_budget:
                        # (a) Stop investigating; force a final RCA with no tools.
                        _print(
                            f"\n🛑 Token budget reached ({spent():,} ≥ {config.TOKEN_BUDGET:,}). "
                            "Forcing wrap-up with the evidence so far."
                        )
                        messages.append({"role": "user", "content": WRAP_UP_NUDGE})
                        response = await client.messages.create(
                            model=config.MODEL,
                            max_tokens=config.MAX_TOKENS,
                            system=SYSTEM_BLOCKS,
                            messages=messages,
                            **model_kwargs,
                        )
                    else:
                        response = await client.messages.create(
                            model=config.MODEL,
                            max_tokens=config.MAX_TOKENS,
                            system=SYSTEM_BLOCKS,
                            tools=tools,
                            messages=messages,
                            **model_kwargs,
                        )
                except anthropic.AuthenticationError:
                    _print(
                        "\n❌ Authentication failed (401): ANTHROPIC_API_KEY is missing or invalid.\n"
                        "   Put a real key in .env  (ANTHROPIC_API_KEY=sk-ant-...)  and re-run."
                    )
                    return ""
                except anthropic.PermissionDeniedError:
                    _print(
                        f"\n❌ Permission denied (403) on Bedrock for model '{config.MODEL}'.\n"
                        f"   Check: the model is ENABLED in Bedrock for region '{config.AWS_REGION}',\n"
                        "   your IAM principal allows bedrock:InvokeModel, and the model ID is the\n"
                        "   exact one from your Bedrock catalog (often a 'us.anthropic.*' profile)."
                    )
                    return final_text
                except anthropic.APIStatusError as exc:
                    _print(f"\n❌ API error {exc.status_code}: {exc.message}")
                    msg = str(getattr(exc, "message", "")).lower()
                    if "adaptive" in msg or "thinking" in msg or "output_config" in msg or "effort" in msg:
                        _print(
                            "   ↳ Hint: this model is likely older than 4.6. In .env set "
                            "THINKING=disabled (or enabled) and EFFORT=off, then re-run."
                        )
                    return final_text
                except Exception as exc:  # noqa: BLE001 - surface AWS setup issues cleanly
                    name = type(exc).__name__
                    if name in {
                        "NoCredentialsError", "PartialCredentialsError",
                        "CredentialRetrievalError", "NoRegionError",
                        "EndpointConnectionError", "ClientError",
                    }:
                        _print(
                            f"\n❌ AWS/Bedrock setup issue ({name}): {exc}\n"
                            "   Check your AWS credentials (AWS_PROFILE / env vars / role) and AWS_REGION."
                        )
                        return final_text
                    raise

                u = response.usage
                usage["in"] += u.input_tokens
                usage["out"] += u.output_tokens
                usage["cache_read"] += getattr(u, "cache_read_input_tokens", 0) or 0
                usage["cache_write"] += getattr(u, "cache_creation_input_tokens", 0) or 0

                for block in response.content:
                    if block.type == "text" and block.text.strip():
                        _print(f"\n🤖 [step {step}]\n{block.text}\n")
                        final_text = block.text

                if over_budget or response.stop_reason == "end_turn":
                    break
                if response.stop_reason == "pause_turn":
                    messages.append({"role": "assistant", "content": response.content})
                    continue
                if response.stop_reason != "tool_use":
                    break

                messages.append({"role": "assistant", "content": response.content})

                tool_results = []
                for block in response.content:
                    if block.type != "tool_use":
                        continue
                    via = "🔌 mcp" if block.name in mcp_names else "🧰 local"
                    _print(f"{via} [step {step}] {block.name}({block.input})")

                    if block.name in mcp_names:
                        result = await session.call_tool(block.name, arguments=block.input)
                        text, is_error = _mcp_result_text(result)
                    else:
                        text, is_error = run_custom_tool(block.name, block.input)

                    text = _clip(text)  # (c) bound context growth
                    _print(f"   ↳ {text if len(text) < 400 else text[:400] + ' …'}\n")
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": text,
                        "is_error": is_error,
                    })

                messages.append({"role": "user", "content": tool_results})
                # (b) Cache the conversation prefix up to this turn for the next step.
                if tool_results:
                    _move_breakpoint(tool_results[-1], cache_state)
            else:
                _print(f"\n⚠️  Hit the {config.MAX_AGENT_STEPS}-step cap before finishing.")

            _print_cost(usage)
            return final_text


def _print_cost(usage: dict) -> None:
    rates = config.price_rates(config.MODEL)
    _print(
        f"\n📊 Tokens — input(full): {usage['in']:,}  output: {usage['out']:,}  "
        f"cache-read: {usage['cache_read']:,}  cache-write: {usage['cache_write']:,}"
    )
    if rates:
        in_rate, out_rate = rates
        # Cache reads bill ~0.1x, writes ~1.25x of the input rate.
        cost = (
            usage["in"] * in_rate
            + usage["cache_write"] * in_rate * 1.25
            + usage["cache_read"] * in_rate * 0.1
            + usage["out"] * out_rate
        ) / 1e6
        saved = usage["cache_read"] * in_rate * 0.9 / 1e6  # vs. paying full price
        note = f"  (prompt cache saved ~${saved:.4f})" if usage["cache_read"] else ""
        _print(f"💵 Est. cost: ${cost:.4f} ({config.MODEL}){note}")
