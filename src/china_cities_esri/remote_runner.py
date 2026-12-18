"""Remote CLI entrypoint executed on the Coder workspace via `coder ssh`.

Reads a JSON request on stdin and writes a JSON response on stdout:
    {"prompt": "...", "conversation_id": "c42GDDY", "cwd": "...", "shelley_bin": "...", "timeout": 180}
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from typing import Any


def read_messages(shelley_bin: str, cid: str) -> list[dict[str, Any]]:
    """Read all messages in `cid` from `shelley client read`."""
    res = subprocess.run(
        [shelley_bin, "client", "read", cid],
        capture_output=True,
        text=True,
        check=True,
    )
    out: list[dict[str, Any]] = []
    for line in res.stdout.splitlines():
        stripped = line.strip()
        if stripped:
            out.append(json.loads(stripped))
    return out


def extract_turn_reply(
    messages: list[dict[str, Any]],
    prev_max_seq: int,
) -> str | None:
    """Return the completed agent reply after `prev_max_seq`, or None if still working."""
    new_msgs = [m for m in messages if m.get("sequence_id", 0) > prev_max_seq]
    errors = [m for m in new_msgs if m.get("type") == "error"]
    if errors:
        raise RuntimeError(errors[-1].get("text") or "Shelley returned an error")

    done_agent = [m for m in new_msgs if m.get("type") == "agent" and m.get("end_of_turn") is True]
    if not done_agent:
        return None

    parts = [str(m.get("text")) for m in new_msgs if m.get("type") == "agent" and m.get("text")]
    return "\n\n".join(parts)


def run_request(req: dict[str, Any]) -> dict[str, str]:
    """Post prompt to Shelley and poll until the agent turn completes."""
    shelley_bin = str(req.get("shelley_bin") or "/home/coder/.local/bin/shelley")
    prompt = str(req["prompt"])
    conv_id = str(req.get("conversation_id") or "").strip()
    cwd = str(req.get("cwd") or "/home/coder/workspace/china-cities-esri")
    timeout = int(req.get("timeout", 180))

    prev_max = 0
    if conv_id and conv_id.upper() != "NEW":
        existing = read_messages(shelley_bin, conv_id)
        if existing:
            prev_max = max(int(m.get("sequence_id", 0)) for m in existing)
        cmd = [shelley_bin, "client", "chat", "-c", conv_id, "-p", prompt]
    else:
        cmd = [shelley_bin, "client", "chat", "-cwd", cwd, "-p", prompt]

    chat_res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    cid = str(json.loads(chat_res.stdout)["conversation_id"])

    deadline = time.time() + timeout
    while time.time() < deadline:
        msgs = read_messages(shelley_bin, cid)
        reply = extract_turn_reply(msgs, prev_max)
        if reply is not None:
            return {"conversation_id": cid, "reply": reply}
        time.sleep(1.0)

    raise TimeoutError(f"Timed out after {timeout}s waiting for Shelley reply (conversation {cid})")


def main() -> int:
    req = json.load(sys.stdin)
    resp = run_request(req)
    print(json.dumps(resp))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
