"""Slack entry point (optional).

Listens for alert messages in Slack and runs the RCA agent, posting the result
back in a thread. Uses Socket Mode so you don't need a public URL.

Setup:
  1. pip install slack_bolt
  2. Create a Slack app, enable Socket Mode, add bot scopes: app_mentions:read,
     chat:write, channels:history (or groups:history for private channels).
  3. Put SLACK_BOT_TOKEN (xoxb-) and SLACK_APP_TOKEN (xapp-) in .env.
  4. python slack_app.py

Trigger model: the agent runs when the bot is @mentioned with alert text, e.g.
  @oncall-copilot [FIRING] PaymentServiceHighErrorRate 5xx=18% ...
Mentioning keeps it explicit and avoids reacting to every channel message. To run
RCA automatically on a real alert feed, point your Alertmanager Slack webhook at a
channel and switch the handler below from `app_mention` to `message`.
"""
import asyncio
import io
from contextlib import redirect_stdout

try:
    from slack_bolt import App
    from slack_bolt.adapter.socket_mode import SocketModeHandler
except ImportError:  # pragma: no cover
    raise SystemExit("Install slack_bolt first:  pip install slack_bolt")

import config
from agent import investigate

app = App(token=__import__("os").environ["SLACK_BOT_TOKEN"])


@app.event("app_mention")
def handle_mention(event, say):
    text = event.get("text", "")
    # Strip the leading "<@BOTID>" mention to get the alert payload.
    alert = text.split(">", 1)[-1].strip() if ">" in text else text
    thread_ts = event.get("thread_ts") or event["ts"]

    if not alert:
        say(text="Mention me with the alert text and I'll investigate.", thread_ts=thread_ts)
        return

    say(text=f":mag: Investigating (model `{config.MODEL}`, mode `{config.TOOL_MODE}`)…",
        thread_ts=thread_ts)

    # The agent prints its step-by-step trace to stdout; capture it so the final
    # RCA (its return value) is what we post. The trace still goes to the console.
    buf = io.StringIO()
    with redirect_stdout(buf):
        rca = asyncio.run(investigate(alert))
    print(buf.getvalue())  # echo the captured trace to the server console

    say(text=rca or "Investigation finished but produced no RCA text.", thread_ts=thread_ts)


if __name__ == "__main__":
    handler = SocketModeHandler(app, __import__("os").environ["SLACK_APP_TOKEN"])
    print("⚡ on-call copilot listening on Slack (Socket Mode). Mention the bot with an alert.")
    handler.start()
