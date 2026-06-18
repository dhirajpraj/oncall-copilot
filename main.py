"""CLI entry point. Feed it an alert; it prints the investigation and RCA.

Usage:
    python main.py                        # uses the built-in sample alert
    python main.py "PaymentService 5xx rate > 15% for 5m"
    echo "<alert text>" | python main.py  # read alert from stdin
"""
import asyncio
import sys

import config
from agent import investigate

SAMPLE_ALERT = (
    "Alert: Pod CPU usage > 80 - critical\n"
    " Description: Pod CPU usage is above 80%\n"
    " VALUE = 81.67533743857967\n"
    " LABELS = map[container:fantasy-landing-pages namespace:mec-fantasy-landing-pages-prod pod:fantasy-landing-pages-5b65c6bd98-b2kzf techteam:mec-be]\n"
)


def main() -> None:
    if len(sys.argv) > 1:
        alert = " ".join(sys.argv[1:])
    elif not sys.stdin.isatty():
        alert = sys.stdin.read().strip()
    else:
        alert = SAMPLE_ALERT
        print("(no alert provided — using the built-in sample)\n")

    print(
        f"=== On-call copilot | provider={config.PROVIDER} | model={config.MODEL} "
        f"| tool_mode={config.TOOL_MODE} ===\n"
    )
    print(f"ALERT:\n{alert}\n" + "-" * 60)
    asyncio.run(investigate(alert))


if __name__ == "__main__":
    main()
