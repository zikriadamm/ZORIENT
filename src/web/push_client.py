from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, Optional

import requests

DEFAULT_SERVER_URL = "http://127.0.0.1:8000"


def push_analysis(payload: Dict[str, Any], server_url: str = DEFAULT_SERVER_URL, timeout: float = 5.0) -> Dict[str, Any]:
    """Push bespoke AI trading annotations live to the local web chart workstation."""
    resp = requests.post(f"{server_url.rstrip('/')}/api/analysis/push", json=payload, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def trigger_auto_scan(symbol: str, tf: str = "M15", server_url: str = DEFAULT_SERVER_URL) -> Dict[str, Any]:
    resp = requests.post(
        f"{server_url.rstrip('/')}/api/analysis/auto",
        params={"symbol": symbol, "tf": tf},
        timeout=10.0,
    )
    resp.raise_for_status()
    return resp.json()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Push AI analysis overlay to local realtime trading web app")
    parser.add_argument("--url", default=DEFAULT_SERVER_URL)
    parser.add_argument("--json-file", help="Path to JSON payload for /api/analysis/push")
    parser.add_argument("--auto", action="store_true", help="Trigger Auto-Scan for --symbol and --tf")
    parser.add_argument("--symbol", default="XAUUSD")
    parser.add_argument("--tf", default="M15")
    args = parser.parse_args(argv)

    try:
        if args.auto:
            res = trigger_auto_scan(args.symbol, args.tf, args.url)
            print(json.dumps({"ok": True, "bias": res.get("bias"), "title": res.get("title")}))
            return 0
        if args.json_file:
            with open(args.json_file, "r", encoding="utf-8") as fh:
                payload = json.load(fh)
            res = push_analysis(payload, args.url)
            print(json.dumps({"ok": True, "broadcasted_to": res.get("broadcasted_to")}))
            return 0
        parser.print_help()
        return 1
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
