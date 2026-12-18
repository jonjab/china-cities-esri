"""Remote CLI entrypoint executed on the Coder workspace via `coder ssh`.

Reads a JSON request on stdin and writes JSON output on stdout:
    {"prompt": "...", "conversation_id": "c42GDDY", "cwd": "...", "shelley_bin": "...", "timeout": 180, "stream": false}

When `stream` is true, emits one NDJSON event per line as messages arrive, ending with:
    {"event": "done", "conversation_id": "...", "reply": "..."}
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any


def read_messages(shelley_bin: str, cid: str, *, full: bool = False) -> list[dict[str, Any]]:
    """Read all messages in `cid` from `shelley client read`."""
    cmd = [shelley_bin, "client", "read"]
    if full:
        cmd.append("-full")
    cmd.append(cid)
    res = subprocess.run(
        cmd,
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


def _content_blocks(msg: dict[str, Any]) -> list[dict[str, Any]]:
    llm_data = msg.get("llm_data")
    if isinstance(llm_data, dict):
        blocks = llm_data.get("Content")
        if isinstance(blocks, list):
            return [b for b in blocks if isinstance(b, dict)]
    content = msg.get("content")
    if isinstance(content, list):
        return [b for b in content if isinstance(b, dict)]
    return []


def _message_text(msg: dict[str, Any]) -> str:
    text = msg.get("text")
    if text:
        return str(text)
    parts = [
        str(b.get("Text"))
        for b in _content_blocks(msg)
        if b.get("Text") and (b.get("Type") == 2 or b.get("type") == "text" or "Type" not in b)
    ]
    return "\n\n".join(parts)


def _collapse_preview(text: str, limit: int = 180) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 3] + "..."


def _summarize_tool_call(tool_name: str, tool_input: Any) -> str:
    if not isinstance(tool_input, dict):
        return tool_name
    if tool_name == "bash":
        cmd = str(tool_input.get("command") or "")
        return f"$ {_collapse_preview(cmd, 160)}"
    if tool_name == "patch":
        path = str(tool_input.get("path") or "")
        patches = tool_input.get("patches")
        count = len(patches) if isinstance(patches, list) else 0
        return f"{path} ({count} edit(s))"
    if tool_name in {"web_search", "google:search"}:
        queries = tool_input.get("queries")
        if isinstance(queries, list):
            return ", ".join(str(q) for q in queries[:3])
    if "path" in tool_input:
        return str(tool_input["path"])
    if "action" in tool_input:
        return str(tool_input["action"])
    return _collapse_preview(json.dumps(tool_input), 140)


def _summarize_tool_result(block: dict[str, Any]) -> tuple[bool, str]:
    is_err = bool(block.get("ToolError"))
    tr = block.get("ToolResult")
    texts: list[str] = []
    if isinstance(tr, list):
        for item in tr:
            if isinstance(item, dict) and item.get("Text"):
                texts.append(str(item["Text"]))
    joined = "\n".join(texts).strip()
    if not joined:
        return is_err, ("error" if is_err else "ok")
    lines = [ln.strip() for ln in joined.splitlines() if ln.strip()]
    if not lines:
        return is_err, ("error" if is_err else "ok")
    preview = _collapse_preview(lines[0], 140)
    if len(lines) > 1:
        last = _collapse_preview(lines[-1], 80)
        if last != preview:
            return is_err, f"{preview} ... ({len(lines)} lines, last: {last})"
        return is_err, f"{preview} ({len(lines)} lines)"
    return is_err, preview


def extract_stream_events(msg: dict[str, Any]) -> list[dict[str, Any]]:
    """Convert a full message record into concise stream events for live display."""
    seq = int(msg.get("sequence_id", 0))
    mtype = msg.get("type")
    events: list[dict[str, Any]] = []

    if mtype == "gitinfo":
        txt = _message_text(msg)
        if txt:
            events.append({"event": "gitinfo", "seq": seq, "text": _collapse_preview(txt, 180)})
        return events

    if mtype == "error":
        err_txt = _message_text(msg) or "Shelley returned an error"
        events.append({"event": "error", "seq": seq, "error": err_txt})
        return events

    blocks = _content_blocks(msg)
    if mtype == "agent":
        if not blocks:
            if msg.get("tool_name"):
                events.append(
                    {
                        "event": "tool_call",
                        "seq": seq,
                        "tool": str(msg["tool_name"]),
                        "summary": str(msg["tool_name"]),
                    }
                )
            elif msg.get("text") and msg.get("end_of_turn") is not True:
                events.append(
                    {
                        "event": "agent_note",
                        "seq": seq,
                        "text": _collapse_preview(str(msg["text"]), 200),
                    }
                )
            return events

        for b in blocks:
            ct = b.get("Type")
            if ct == 3 and b.get("Thinking"):
                events.append(
                    {
                        "event": "thinking",
                        "seq": seq,
                        "text": _collapse_preview(str(b["Thinking"]), 200),
                    }
                )
            elif ct == 5 and b.get("ToolName"):
                tname = str(b["ToolName"])
                events.append(
                    {
                        "event": "tool_call",
                        "seq": seq,
                        "tool": tname,
                        "summary": _summarize_tool_call(tname, b.get("ToolInput")),
                    }
                )
            elif ct == 2 and b.get("Text") and msg.get("end_of_turn") is not True:
                events.append(
                    {
                        "event": "agent_note",
                        "seq": seq,
                        "text": _collapse_preview(str(b["Text"]), 200),
                    }
                )
        return events

    if mtype == "user":
        for b in blocks:
            if b.get("Type") == 6:
                is_err, summary = _summarize_tool_result(b)
                events.append(
                    {
                        "event": "tool_result",
                        "seq": seq,
                        "error": is_err,
                        "summary": summary,
                    }
                )
        return events

    return events


def extract_turn_reply(
    messages: list[dict[str, Any]],
    prev_max_seq: int,
) -> str | None:
    """Return the completed agent reply after `prev_max_seq`, or None if still working."""
    new_msgs = [m for m in messages if m.get("sequence_id", 0) > prev_max_seq]
    errors = [m for m in new_msgs if m.get("type") == "error"]
    if errors:
        raise RuntimeError(_message_text(errors[-1]) or "Shelley returned an error")

    done_agent = [m for m in new_msgs if m.get("type") == "agent" and m.get("end_of_turn") is True]
    if not done_agent:
        return None

    parts = [_message_text(m) for m in new_msgs if m.get("type") == "agent"]
    return "\n\n".join(p for p in parts if p)


def run_request(
    req: dict[str, Any],
    *,
    emit_event: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, str]:
    """Post prompt to Shelley and poll until the agent turn completes."""
    shelley_bin = str(req.get("shelley_bin") or "/home/coder/.local/bin/shelley")
    prompt = str(req["prompt"])
    conv_id = str(req.get("conversation_id") or "").strip()
    cwd = str(req.get("cwd") or "/home/coder/workspace/china-cities-esri")
    timeout = int(req.get("timeout", 180))
    streaming = bool(req.get("stream")) or emit_event is not None

    prev_max = 0
    if conv_id and conv_id.upper() != "NEW":
        existing = read_messages(shelley_bin, conv_id, full=False)
        if existing:
            prev_max = max(int(m.get("sequence_id", 0)) for m in existing)
        cmd = [shelley_bin, "client", "chat", "-c", conv_id, "-p", prompt]
    else:
        cmd = [shelley_bin, "client", "chat", "-cwd", cwd, "-p", prompt]

    chat_res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    cid = str(json.loads(chat_res.stdout)["conversation_id"])

    seen_seq = prev_max
    first_user_seen = False
    poll_interval = 0.5 if streaming else 1.0
    deadline = time.time() + timeout

    while time.time() < deadline:
        msgs = read_messages(shelley_bin, cid, full=streaming)
        if streaming and emit_event is not None:
            for m in msgs:
                seq = int(m.get("sequence_id", 0))
                if seq <= seen_seq:
                    continue
                seen_seq = seq
                # Skip echoing the prompt message we just sent
                if not first_user_seen and m.get("type") == "user":
                    has_tool_res = any(b.get("Type") == 6 for b in _content_blocks(m))
                    if not has_tool_res:
                        first_user_seen = True
                        continue
                for evt in extract_stream_events(m):
                    emit_event(evt)

        reply = extract_turn_reply(msgs, prev_max)
        if reply is not None:
            return {"conversation_id": cid, "reply": reply}
        time.sleep(poll_interval)

    raise TimeoutError(f"Timed out after {timeout}s waiting for Shelley reply (conversation {cid})")


def main() -> int:
    req = json.load(sys.stdin)
    streaming = bool(req.get("stream"))

    if not streaming:
        resp = run_request(req)
        print(json.dumps(resp))
        return 0

    def _emit(evt: dict[str, Any]) -> None:
        print(json.dumps(evt), flush=True)

    try:
        resp = run_request(req, emit_event=_emit)
        _emit({"event": "done", **resp})
        return 0
    except Exception as exc:  # noqa: BLE001 - report remote error cleanly on stream
        _emit({"event": "error", "error": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
