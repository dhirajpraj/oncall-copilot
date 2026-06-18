# On-call RCA Copilot

An agent that investigates a production alert and writes a root-cause analysis (RCA).
It plans, calls tools (Prometheus metrics, Confluence runbooks, Elasticsearch/EFK
logs), observes the results, and iterates until it can explain the failure — the
core **agentic loop**, written out by hand so you can see every step.

```
alert ──▶ [ Claude: plan ] ──▶ tool call ──▶ result ──▶ [ Claude: re-plan ] ──▶ … ──▶ RCA
              ▲                                                  │
              └──────────────── loop until done ─────────────────┘
```

Works against **AWS Bedrock** or the **direct Anthropic API**. Runs in **mock mode**
with zero infra so you can try it immediately.

---

## 1. Install (once)

```bash
cd oncall-copilot
python3 -m venv .venv
source .venv/bin/activate          # or use ./.venv/bin/python without activating
pip install -r requirements.txt

# If you'll use AWS Bedrock, also:
pip install 'anthropic[bedrock]'   # adds boto3
```

Create your config from the template:
```bash
cp .env.example .env
```

---

## 2. Pick a provider (edit `.env`)

### Option A — AWS Bedrock (no Anthropic key)

```ini
LLM_PROVIDER=bedrock
AWS_REGION=us-east-1
MODEL=us.anthropic.claude-sonnet-4-6     # see "Finding your Bedrock model ID" below
```
Auth comes from the standard AWS chain — `AWS_PROFILE`, env vars
(`AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` / `AWS_SESSION_TOKEN`), or an IAM
role. The principal needs `bedrock:InvokeModel`, and the model must be **enabled**
in that region (Bedrock console → *Model access*).

### Option B — Direct Anthropic API

```ini
LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-...
# MODEL=claude-opus-4-8                   # optional; this is the default
```

---

## 3. Run it

The tools default to **mock mode** (`TOOL_MODE=mock`) — canned, internally-consistent
data describing a payment-service incident — so the whole loop works without any
real Prometheus/Confluence/ES.

```bash
# from the project dir, with the venv active:
python main.py
# …or without activating the venv:
./.venv/bin/python main.py
```

You'll see the agent discover its tools, investigate step-by-step (each tool call
tagged `🔌 mcp` or `🧰 local`), then print the RCA and a token/cost line.

---

## 4. How to pass an alert

Three ways, in priority order:

**a) As a command-line argument** (everything after `main.py` is the alert text):
```bash
python main.py "[FIRING] CheckoutLatencyHigh p99=4s service=checkout for 10m"
```

**b) Piped via stdin** — handy for wiring to a script or an Alertmanager payload:
```bash
echo "[FIRING] PaymentService 5xx=18% for 5m, started 14:32 UTC" | python main.py

# or feed a file:
cat alert.json | python main.py
```

**c) Nothing** → it uses a built-in sample alert (the payment-service incident):
```bash
python main.py
```

**d) From Slack** — see [§7](#7-slack-optional).

> Alert text can be anything: an Alertmanager line, a raw log snippet, a Datadog
> monitor message, or a one-line description. The richer the alert, the better the
> first hypotheses.

---

## 5. Configuration reference (`.env`)

| Variable | Default | Purpose |
|----------|---------|---------|
| `LLM_PROVIDER` | `anthropic` | `anthropic` or `bedrock` |
| `ANTHROPIC_API_KEY` | — | Required when provider is `anthropic` |
| `AWS_REGION` | `us-east-1` | Bedrock region |
| `MODEL` | provider default | Model / Bedrock inference-profile ID |
| `THINKING` | `adaptive` | `adaptive` (4.6+/Fable), `enabled` (older models), `disabled`, or `off` |
| `THINKING_BUDGET_TOKENS` | `4000` | Token budget when `THINKING=enabled` |
| `EFFORT` | `high` | `low`/`medium`/`high`/`max`, or `off` to omit (older models reject it) |
| `TOOL_MODE` | `mock` | `mock` (canned data) or `live` (real endpoints) |
| `ENABLE_ELASTICSEARCH` | `true` | When `false`, the `search_logs` tool isn't exposed to the agent (never called) |
| `TOKEN_BUDGET` | `150000` | Hard cap on full-price tokens per run; `0` = unlimited |
| `MAX_TOOL_RESULT_CHARS` | `6000` | Clip oversized tool output before re-entering context; `0` = off |
| `MAX_AGENT_STEPS` | `12` | Max loop iterations |
| `MAX_TOKENS` | `16000` | Max output tokens per model call |
| Prometheus / ES / Confluence vars | — | Used only in `TOOL_MODE=live` (see `.env.example`) |
| `SLACK_BOT_TOKEN` / `SLACK_APP_TOKEN` | — | Only for `slack_app.py` |

Any variable can also be set inline for a single run:
```bash
TOKEN_BUDGET=2000 MODEL=us.anthropic.claude-sonnet-4-6 python main.py
```

---

## 6. Going live (real telemetry)

Set `TOOL_MODE=live` in `.env` and fill in the endpoint vars. The tools then hit
your real Prometheus (`/api/v1/query`), Confluence (`/rest/api/search`), and
Elasticsearch (`/_search`). Mode is global per run, but you can point one service
at a real endpoint and leave the rest returning their mock data — mixing is fine.

---

## 7. Slack (optional)

```bash
pip install slack_bolt
# add SLACK_BOT_TOKEN + SLACK_APP_TOKEN to .env, then:
python slack_app.py
```
Mention the bot with alert text; it investigates and replies in-thread with the
RCA. The header of `slack_app.py` has the app-setup steps and how to wire it to a
real Alertmanager Slack feed.

---

## 8. Troubleshooting

| Symptom | Cause / fix |
|---------|-------------|
| `401 ... invalid x-api-key` | `ANTHROPIC_API_KEY` missing/placeholder (provider `anthropic`). Put a real key in `.env`. |
| `400 ... on-demand throughput isn't supported ... use an inference profile` | Bedrock needs the **inference-profile** form of the ID — add the regional prefix: `us.` / `eu.` / `apac.` (must match `AWS_REGION`). e.g. `us.anthropic.claude-sonnet-4-6`. |
| `400 ... model identifier is invalid` | The exact ID isn't valid in your region/account. List what's available (below) and copy the exact string. The model may not be enabled, or not on Bedrock in that region yet. |
| `403 Permission denied` (Bedrock) | Model not enabled (Bedrock console → *Model access*), or IAM lacks `bedrock:InvokeModel`. |
| `400 ... thinking: 'adaptive' ... expected 'enabled', 'disabled'` | The model is older than 4.6 (common on Bedrock). Set `THINKING=disabled` (or `enabled`) and `EFFORT=off` in `.env`. |
| `AWS/Bedrock setup issue (NoCredentialsError / NoRegionError)` | AWS creds or region not found — set `AWS_PROFILE` / env vars / `AWS_REGION`. |
| `🛑 Token budget reached` | Working as designed — raise `TOKEN_BUDGET`, or lower it to *see* the graceful wrap-up. |

### Finding your Bedrock model ID

Bedrock model IDs are region/account-specific and usually require a cross-region
**inference profile**. List the exact callable IDs:

```bash
aws bedrock list-inference-profiles --region <your-region> \
  --query "inferenceProfileSummaries[].inferenceProfileId" --output table
```
Set `MODEL` to one of those strings verbatim. (Newer models lag on Bedrock — if
Opus 4.8 isn't listed, use whatever Claude is available, e.g. a Sonnet 4.x.)

---

## 9. The files

| File | What it does / teaches |
|------|------------------------|
| `agent.py` | The manual tool-use loop: send → `stop_reason=="tool_use"` → run tools → feed results back → repeat. **Hybrid tool sourcing** (MCP + in-process), provider selection (Anthropic/Bedrock), token guardrails, cost meter. Async (the MCP client is async). |
| `tools.py` | In-process **custom tools** (Prometheus, Elasticsearch): schemas + mock/live implementations. |
| `mcp_servers/runbooks_server.py` | A minimal **MCP server** (stdio) exposing runbook search — same shape as a vendor server (Atlassian/Grafana/Elastic), hosted locally so it runs offline. |
| `main.py` | CLI entry: alert via arg / stdin / built-in sample. |
| `slack_app.py` | Slack trigger surface (Socket Mode). |
| `config.py` | Provider, model, effort, mode, guardrails, endpoints, pricing — all env-driven. |

### Tool architecture (hybrid)

```
                ┌─ in-process custom tools ─ query_prometheus, search_logs  (tools.py)
agent loop ─────┤
                └─ MCP (stdio) ──────────── search_runbooks  (mcp_servers/runbooks_server.py)
```

Mirrors the production split: **read-only, vendor-maintained surfaces over MCP**;
**purpose-built / gated actions as custom tools**. At startup the agent launches the
MCP server, calls `list_tools()` to discover what it offers, and merges those
schemas with the custom ones — the loop treats both identically; only *dispatch* differs.

---

## 10. Token guardrails (built in)

| Guardrail | What it does | Knob (default) |
|-----------|--------------|----------------|
| **Hard token budget** | When cumulative full-price tokens (uncached input + output) cross the ceiling, the loop **stops investigating and forces a final RCA** from the evidence so far — graceful degradation, not a crash. | `TOKEN_BUDGET` (150000; 0 = off) |
| **Prompt caching** | Caches the stable system+tools prefix, plus a rotating breakpoint on the growing history, so each step re-reads the prefix at ~0.1× instead of full price. | always on |
| **Tool-result clipping** | Truncates oversized tool output **before it re-enters the context window**, so one chatty tool can't balloon every step. | `MAX_TOOL_RESULT_CHARS` (6000; 0 = off) |
| **Step cap** | Bounds loop iterations. | `MAX_AGENT_STEPS` (12) |

The cost meter at the end of a run reports full-price / cache-read / cache-write
tokens and an estimated dollar figure, so you can *see* the cache savings. To watch
the budget abort fire: `TOKEN_BUDGET=2000 python main.py`.

> Bedrock note: tool use, the agentic loop, adaptive thinking, `effort`, and prompt
> caching all work on Bedrock, so every guardrail carries over. The dollar figure is
> approximate on Bedrock — verify against AWS pricing.

---

## 11. Where to take it next (the learning ladder)

1. **Add an eval set** — collect ~15 past incidents with known root causes and score
   the agent's RCA automatically. The rung most people skip and the one that matters
   most: it's how you *know* the agent is good.
2. **Range queries** — `query_prometheus` only does instant queries; add `query_range`
   so the agent can see a metric's shape over time.
3. **Human-approval gate** — when you add an *action* tool (e.g. `rollback_deploy`),
   pause the loop for confirmation before executing it.
4. **Wire a real vendor MCP** — swap the local runbooks server's
   `StdioServerParameters` for the remote Atlassian MCP + vault credentials.

---

## Notes

- Default model: `claude-opus-4-8` (Anthropic) / `us.anthropic.claude-opus-4-8`
  (Bedrock), with adaptive thinking. For a cheaper/faster dev loop use a Sonnet model.
- Pricing in the cost meter is cached (2026-06) — verify current rates before relying
  on the dollar figure (especially on Bedrock).
- The system prompt forbids inventing metric/log values; the agent reasons only over
  what the tools actually return.
- Don't commit `.env` — it holds credentials. Add it to `.gitignore`.
