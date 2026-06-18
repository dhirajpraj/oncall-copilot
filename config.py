"""Central configuration — everything reads from environment (.env)."""
import os

from dotenv import load_dotenv

load_dotenv()

# --- Provider ---
# "anthropic" -> direct Anthropic API (needs ANTHROPIC_API_KEY)
# "bedrock"   -> AWS Bedrock (uses your AWS credentials; no Anthropic key needed)
PROVIDER = os.getenv("LLM_PROVIDER", "anthropic").lower()

# --- Model ---
# Default depends on provider. Bedrock model IDs differ from first-party ones
# (provider prefix, often a cross-region inference profile like "us.anthropic.").
# Confirm the exact ID enabled in YOUR Bedrock region in the console / model catalog.
_DEFAULT_MODEL = {
    "anthropic": "claude-opus-4-8",
    "bedrock": "us.anthropic.claude-opus-4-8",
}
MODEL = os.getenv("MODEL") or _DEFAULT_MODEL.get(PROVIDER, "claude-opus-4-8")
AWS_REGION = os.getenv("AWS_REGION", "us-east-1")  # Bedrock region

# Thinking mode — MUST match the model generation:
#   adaptive  -> Claude 4.6+ / Fable (the modern default)
#   enabled   -> older models (Sonnet 4.5, 3.x); uses THINKING_BUDGET_TOKENS
#   disabled  -> turn thinking off explicitly
#   off       -> omit the thinking parameter entirely
THINKING = os.getenv("THINKING", "adaptive").strip().lower()
THINKING_BUDGET_TOKENS = int(os.getenv("THINKING_BUDGET_TOKENS", "4000"))

# Effort: low | medium | high | max  (Claude 4.5+/4.6+). Older models reject it —
# set EFFORT=off to omit the output_config.effort parameter.
EFFORT = os.getenv("EFFORT", "high").strip().lower()
MAX_TOKENS = int(os.getenv("MAX_TOKENS", "16000"))
MAX_AGENT_STEPS = int(os.getenv("MAX_AGENT_STEPS", "12"))  # safety cap on the loop

# --- Token guardrails (rung 5) ---
# Hard cumulative budget of full-price tokens (uncached input + output) per run.
# When exceeded, the loop stops investigating and forces a final RCA. 0 = unlimited.
TOKEN_BUDGET = int(os.getenv("TOKEN_BUDGET", "150000"))
# Oversized tool outputs are clipped to this many chars BEFORE re-entering the
# context window (protects against a chatty tool blowing up cost every step). 0 = off.
MAX_TOOL_RESULT_CHARS = int(os.getenv("MAX_TOOL_RESULT_CHARS", "6000"))

# --- Tool mode ---
TOOL_MODE = os.getenv("TOOL_MODE", "mock").lower()  # "mock" or "live"


def _flag(name: str, default: str = "true") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


# --- Tool toggles ---
# When false, the search_logs (Elasticsearch) tool is NOT exposed to the agent,
# so the model never calls it.
ENABLE_ELASTICSEARCH = _flag("ENABLE_ELASTICSEARCH", "true")

# --- Live endpoints (only used when TOOL_MODE=live) ---
PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://localhost:9090")

ELASTICSEARCH_URL = os.getenv("ELASTICSEARCH_URL", "http://localhost:9200")
ELASTICSEARCH_INDEX = os.getenv("ELASTICSEARCH_INDEX", "filebeat-*")
ELASTICSEARCH_API_KEY = os.getenv("ELASTICSEARCH_API_KEY")

CONFLUENCE_BASE_URL = os.getenv("CONFLUENCE_BASE_URL", "")
CONFLUENCE_EMAIL = os.getenv("CONFLUENCE_EMAIL", "")
CONFLUENCE_API_TOKEN = os.getenv("CONFLUENCE_API_TOKEN", "")
CONFLUENCE_SPACE_KEY = os.getenv("CONFLUENCE_SPACE_KEY")

# --- Pricing for the cost meter (USD per 1M tokens) ---
# Cached from the Anthropic pricing table (2026-06). Verify current rates at
# https://platform.claude.com/docs/en/pricing before trusting these numbers.
PRICE_PER_MTOK = {
    "claude-opus-4-8": (5.0, 25.0),
    "claude-sonnet-4-6": (3.0, 15.0),
    "claude-haiku-4-5": (1.0, 5.0),
}


def model_params() -> dict:
    """Build the thinking / effort request params appropriate for the model.

    Kept here (not hardcoded in the loop) because these differ by model generation:
    adaptive thinking + effort are 4.6+ only; older models use enabled/disabled.
    """
    params: dict = {}
    if THINKING == "adaptive":
        params["thinking"] = {"type": "adaptive"}
    elif THINKING in ("enabled", "on"):
        params["thinking"] = {"type": "enabled", "budget_tokens": THINKING_BUDGET_TOKENS}
    elif THINKING == "disabled":
        params["thinking"] = {"type": "disabled"}
    # "off"/anything else -> omit thinking entirely

    if EFFORT not in ("off", "none", ""):
        params["output_config"] = {"effort": EFFORT}
    return params


def price_rates(model: str):
    """Look up (input, output) $/MTok, tolerating Bedrock-style IDs.

    e.g. 'us.anthropic.claude-opus-4-8' -> strips 'us.' and 'anthropic.' -> match.
    Bedrock pricing can differ from first-party; treat the figure as a rough guide.
    """
    norm = model
    for prefix in ("us.", "eu.", "apac.", "anthropic."):
        if norm.startswith(prefix):
            norm = norm[len(prefix):]
    if norm.startswith("anthropic."):  # handles "us.anthropic.*"
        norm = norm[len("anthropic."):]
    for key, rates in PRICE_PER_MTOK.items():
        if norm.startswith(key):
            return rates
    return None
