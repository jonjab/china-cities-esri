"""Bridge between ArcGIS Pro (.pyt toolbox / Python window) and Shelley via `coder ssh`."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_WORKSPACE = "shelley-holiday-spice"
DEFAULT_CONVERSATION_ID = "c42GDDY"
DEFAULT_REMOTE_CWD = "/home/coder/workspace/china-cities-esri"
DEFAULT_SHELLEY_BIN = "/home/coder/.local/bin/shelley"


@dataclass(frozen=True)
class ShelleyResponse:
    conversation_id: str
    reply: str


@dataclass(frozen=True)
class GitPullResult:
    output: str
    before_head: str
    after_head: str
    changed_files: list[str]

    @property
    def updated(self) -> bool:
        return bool(self.before_head and self.after_head and self.before_head != self.after_head)


def collect_current_pro_context(arcpy: Any) -> str:
    """Summarize the open ArcGIS Pro project (`CURRENT`) into plain text."""
    lines: list[str] = []
    try:
        aprx = arcpy.mp.ArcGISProject("CURRENT")
    except Exception as exc:  # noqa: BLE001 - arcpy raises custom OSError/RuntimeError
        return f"(Could not read CURRENT ArcGIS Pro project: {exc})"

    lines.append(f"Project: {getattr(aprx, 'filePath', 'unknown')}")
    default_gdb = getattr(aprx, "defaultGeodatabase", None)
    if default_gdb:
        lines.append(f"Default GDB: {default_gdb}")

    active_map = getattr(aprx, "activeMap", None)
    if active_map is not None:
        sr = getattr(active_map, "spatialReference", None)
        sr_name = getattr(sr, "name", "") if sr else ""
        lines.append(f"Active Map: {active_map.name}" + (f" ({sr_name})" if sr_name else ""))
        lines.append("Active Map Layers:")
        for lyr in active_map.listLayers():
            broken = " [BROKEN]" if getattr(lyr, "isBroken", False) else ""
            ds = ""
            try:
                if lyr.supports("DATASOURCE"):
                    ds = f" -> {lyr.dataSource}"
            except (AttributeError, RuntimeError, OSError, ValueError):
                ds = " (datasource unavailable)"
            lines.append(f"  - {lyr.name}{broken}{ds}")

    maps = list(aprx.listMaps() or [])
    if maps:
        lines.append(f"All Maps ({len(maps)}): " + ", ".join(m.name for m in maps))

    dbs = list(getattr(aprx, "databases", None) or [])
    lines.append(f"Connected Databases: {len(dbs)}")
    folders = list(getattr(aprx, "folderConnections", None) or [])
    lines.append(f"Connected Folders: {len(folders)}")
    return "\n".join(lines)


def build_prompt(user_prompt: str, pro_context: str | None = None) -> str:
    """Combine a user prompt with optional ArcGIS Pro live context."""
    cleaned = user_prompt.strip()
    if not cleaned:
        raise ValueError("Prompt cannot be empty.")
    if not pro_context:
        return cleaned
    return f"{cleaned}\n\n<arcgis_pro_context>\n{pro_context}\n</arcgis_pro_context>"


def find_coder_exe(coder_exe: str = "coder") -> str:
    """Locate the `coder` CLI executable across PATH and common Windows install paths."""
    found = shutil.which(coder_exe)
    if found:
        return found
    explicit = Path(coder_exe)
    if explicit.exists():
        return str(explicit)

    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "")
        prog_files = os.environ.get("ProgramFiles", "")
        user_prof = os.environ.get("USERPROFILE", "")
        candidates = [
            Path(local_app) / "Programs" / "Coder" / "coder.exe" if local_app else None,
            Path(local_app) / "Coder" / "coder.exe" if local_app else None,
            Path(local_app) / "Microsoft" / "WinGet" / "Links" / "coder.exe" if local_app else None,
            Path(prog_files) / "Coder" / "coder.exe" if prog_files else None,
            Path(user_prof) / "scoop" / "shims" / "coder.exe" if user_prof else None,
            Path(user_prof) / ".local" / "bin" / "coder.exe" if user_prof else None,
        ]
        for cand in candidates:
            if cand is not None and cand.exists():
                return str(cand)

    raise FileNotFoundError(
        f"Could not find `{coder_exe}` on PATH. Install Coder CLI and run `coder login`."
    )


def _subprocess_kwargs() -> dict[str, Any]:
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def format_stream_event_for_pro(evt: dict[str, Any]) -> tuple[str, str] | None:
    """Format a streaming event into `(level, line)` for ArcGIS Pro messages."""
    kind = evt.get("event")
    if kind == "thinking":
        txt = str(evt.get("text") or "").strip()
        return ("info", f"  [thinking] {txt}") if txt else None
    if kind == "tool_call":
        tool = str(evt.get("tool") or "tool")
        summary = str(evt.get("summary") or tool)
        return ("info", f"  [tool: {tool}] {summary}")
    if kind == "tool_result":
        is_err = bool(evt.get("error"))
        summary = str(evt.get("summary") or "")
        tag = "result: ERROR" if is_err else "result: ok"
        level = "warning" if is_err else "info"
        return (level, f"  [{tag}] {summary}" if summary else f"  [{tag}]")
    if kind == "agent_note":
        txt = str(evt.get("text") or "").strip()
        return ("info", f"  [note] {txt}") if txt else None
    if kind == "gitinfo":
        txt = str(evt.get("text") or "").strip()
        return ("info", f"  [git] {txt}") if txt else None
    return None


def ask_shelley_via_coder(
    *,
    prompt: str,
    conversation_id: str | None = DEFAULT_CONVERSATION_ID,
    workspace: str = DEFAULT_WORKSPACE,
    remote_cwd: str = DEFAULT_REMOTE_CWD,
    shelley_bin: str = DEFAULT_SHELLEY_BIN,
    timeout: int = 180,
    coder_exe: str = "coder",
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> ShelleyResponse:
    """Send a prompt to Shelley via `coder ssh` and wait for the reply."""
    resolved_coder = find_coder_exe(coder_exe)
    streaming = on_event is not None
    payload = json.dumps(
        {
            "prompt": prompt,
            "conversation_id": (conversation_id or "").strip(),
            "cwd": remote_cwd,
            "shelley_bin": shelley_bin,
            "timeout": timeout,
            "stream": streaming,
        }
    )

    cmd = [
        resolved_coder,
        "ssh",
        workspace,
        "--",
        "env",
        f"PYTHONPATH={remote_cwd.rstrip('/')}/src",
        "python3",
        "-m",
        "china_cities_esri.remote_runner",
    ]

    if not streaming:
        proc = subprocess.run(
            cmd,
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout + 30,
            check=False,
            **_subprocess_kwargs(),
        )
        if proc.returncode != 0:
            detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
            raise RuntimeError(f"`coder ssh {workspace}` failed: {detail}")

        stdout_lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        if not stdout_lines:
            raise RuntimeError("No output returned from remote Shelley runner.")

        data = json.loads(stdout_lines[-1])
        return ShelleyResponse(
            conversation_id=str(data["conversation_id"]),
            reply=str(data["reply"]),
        )

    proc_p = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
        **_subprocess_kwargs(),
    )
    stderr_lines: list[str] = []

    def _drain_stderr() -> None:
        if proc_p.stderr is None:
            return
        stderr_lines.extend(proc_p.stderr)

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_thread.start()

    timed_out = threading.Event()

    def _kill_on_timeout() -> None:
        timed_out.set()
        proc_p.kill()

    timer = threading.Timer(timeout + 30, _kill_on_timeout)
    timer.start()

    done_data: dict[str, Any] | None = None
    last_json: dict[str, Any] | None = None
    stream_error: str | None = None

    try:
        if proc_p.stdin is not None:
            proc_p.stdin.write(payload)
            proc_p.stdin.close()

        if proc_p.stdout is not None:
            for raw_line in proc_p.stdout:
                stripped = raw_line.strip()
                if not stripped:
                    continue
                evt = json.loads(stripped)
                last_json = evt
                kind = evt.get("event")
                if kind == "done":
                    done_data = evt
                elif kind == "error":
                    stream_error = str(evt.get("error") or "Shelley returned an error")
                elif kind is not None and on_event is not None:
                    on_event(evt)

        rc = proc_p.wait(timeout=10)
    finally:
        timer.cancel()
        stderr_thread.join(timeout=2)

    if timed_out.is_set():
        raise TimeoutError(f"Timed out after {timeout + 30}s waiting for `{workspace}`")
    if stream_error:
        raise RuntimeError(stream_error)
    if rc != 0:
        detail = "".join(stderr_lines).strip() or f"exit code {rc}"
        raise RuntimeError(f"`coder ssh {workspace}` failed: {detail}")

    final_data = done_data or last_json
    if not final_data or "reply" not in final_data:
        raise RuntimeError("No final reply returned from remote Shelley runner.")

    return ShelleyResponse(
        conversation_id=str(final_data["conversation_id"]),
        reply=str(final_data["reply"]),
    )


def append_chat_log(
    log_path: Path,
    *,
    prompt: str,
    response: ShelleyResponse,
    timestamp: datetime | None = None,
) -> None:
    """Append a Q&A turn to a Markdown transcript file."""
    now = timestamp or datetime.now()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    entry = (
        f"## {now.strftime('%Y-%m-%d %H:%M:%S')} (`{response.conversation_id}`)\n\n"
        f"**Prompt:**\n\n{prompt}\n\n"
        f"**Shelley:**\n\n{response.reply}\n\n---\n\n"
    )
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(entry)


def _run_git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        **_subprocess_kwargs(),
    )


def git_pull_repo_detailed(repo_root: Path) -> GitPullResult:
    """Run `git pull --ff-only` and report changed files between before/after HEAD."""
    before_proc = _run_git(repo_root, "rev-parse", "HEAD")
    before_head = before_proc.stdout.strip() if before_proc.returncode == 0 else ""

    pull_proc = _run_git(repo_root, "pull", "--ff-only")
    out = (pull_proc.stdout + "\n" + pull_proc.stderr).strip() or "Already up to date."
    if pull_proc.returncode != 0:
        raise RuntimeError(f"git pull failed: {out}")

    after_proc = _run_git(repo_root, "rev-parse", "HEAD")
    after_head = after_proc.stdout.strip() if after_proc.returncode == 0 else ""

    changed_files: list[str] = []
    if before_head and after_head and before_head != after_head:
        diff_proc = _run_git(repo_root, "diff", "--name-only", before_head, after_head)
        if diff_proc.returncode == 0:
            changed_files = [line.strip() for line in diff_proc.stdout.splitlines() if line.strip()]

    return GitPullResult(
        output=out,
        before_head=before_head,
        after_head=after_head,
        changed_files=changed_files,
    )


def git_pull_repo(repo_root: Path) -> str:
    """Run `git pull --ff-only` in `repo_root` and return combined output."""
    return git_pull_repo_detailed(repo_root).output


def resolve_default_workspace(param_value: str | None) -> str:
    if param_value and param_value.strip():
        return param_value.strip()
    return os.environ.get("SHELLEY_CODER_WORKSPACE", DEFAULT_WORKSPACE)
