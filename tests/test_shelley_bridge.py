from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import sys
import types
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from china_cities_esri.remote_runner import (
    extract_stream_events,
    extract_turn_reply,
    run_request,
)
from china_cities_esri.shelley_bridge import (
    ShelleyResponse,
    append_chat_log,
    ask_shelley_via_coder,
    build_prompt,
    collect_current_pro_context,
    format_stream_event_for_pro,
    git_pull_repo_detailed,
)


def test_build_prompt_with_and_without_context() -> None:
    assert build_prompt("  hi shelley  ") == "hi shelley"
    combined = build_prompt("check layers", "Project: test.aprx")
    assert combined.startswith("check layers\n\n<arcgis_pro_context>")
    assert "Project: test.aprx" in combined

    with pytest.raises(ValueError, match="empty"):
        build_prompt("   ")


def test_collect_current_pro_context_with_fake_arcpy() -> None:
    class _Layer:
        def __init__(self, name: str, broken: bool, ds: str) -> None:
            self.name = name
            self.isBroken = broken
            self.dataSource = ds

        def supports(self, prop: str) -> bool:
            return prop == "DATASOURCE"

    class _SR:
        name = "WGS_1984"

    class _Map:
        name = "MainMap"
        spatialReference = _SR()

        def listLayers(self):
            return [
                _Layer("cities", False, "C:/data/cities.shp"),
                _Layer("bad", True, "C:/missing"),
            ]

    class _Aprx:
        filePath = "C:/urban_form/project/hello_world.aprx"
        defaultGeodatabase = "C:/urban_form/project/hello_world.gdb"

        def __init__(self) -> None:
            self.activeMap = _Map()
            self.databases = [{"databasePath": "a.gdb"}]
            self.folderConnections = [{"connectionString": "C:/urban_form"}]

        def listMaps(self):
            return [self.activeMap]

    class _FakeMP:
        @staticmethod
        def ArcGISProject(arg: str):
            assert arg == "CURRENT"
            return _Aprx()

    fake_arcpy = types.SimpleNamespace(mp=_FakeMP())
    ctx = collect_current_pro_context(fake_arcpy)
    assert "hello_world.aprx" in ctx
    assert "MainMap (WGS_1984)" in ctx
    assert "bad [BROKEN] -> C:/missing" in ctx
    assert "Connected Databases: 1" in ctx


def test_extract_turn_reply_waits_until_end_of_turn() -> None:
    msgs_old = [
        {"sequence_id": 1, "type": "user", "text": "old", "end_of_turn": False},
        {"sequence_id": 2, "type": "agent", "text": "old reply", "end_of_turn": True},
    ]
    assert extract_turn_reply(msgs_old, prev_max_seq=2) is None

    msgs_working = [
        *msgs_old,
        {"sequence_id": 3, "type": "user", "text": "new", "end_of_turn": False},
        {"sequence_id": 4, "type": "agent", "text": "thinking...", "end_of_turn": False},
    ]
    assert extract_turn_reply(msgs_working, prev_max_seq=2) is None

    msgs_done = [
        *msgs_working,
        {"sequence_id": 5, "type": "agent", "text": "final answer", "end_of_turn": True},
    ]
    assert extract_turn_reply(msgs_done, prev_max_seq=2) == "thinking...\n\nfinal answer"


def test_run_request_uses_previous_max_seq() -> None:
    calls: list[list[str]] = []

    def _fake_run(cmd, capture_output=True, text=True, check=True):
        calls.append(cmd)
        if cmd[1:3] == ["client", "read"]:
            if len(calls) == 1:
                stdout = json.dumps({"sequence_id": 3, "type": "agent", "end_of_turn": True})
            else:
                stdout = "\n".join(
                    [
                        json.dumps({"sequence_id": 3, "type": "agent", "end_of_turn": True}),
                        json.dumps({"sequence_id": 4, "type": "user", "text": "hi"}),
                        json.dumps(
                            {
                                "sequence_id": 5,
                                "type": "agent",
                                "text": "hello back",
                                "end_of_turn": True,
                            }
                        ),
                    ]
                )
            return types.SimpleNamespace(returncode=0, stdout=stdout, stderr="")
        if cmd[1:3] == ["client", "chat"]:
            return types.SimpleNamespace(
                returncode=0, stdout=json.dumps({"conversation_id": "c42GDDY"}), stderr=""
            )
        raise AssertionError(f"Unexpected cmd: {cmd}")

    with patch("china_cities_esri.remote_runner.subprocess.run", side_effect=_fake_run):
        resp = run_request({"prompt": "hi", "conversation_id": "c42GDDY", "timeout": 5})

    assert resp == {"conversation_id": "c42GDDY", "reply": "hello back"}
    assert calls[1][1:5] == ["client", "chat", "-c", "c42GDDY"]


def test_ask_shelley_via_coder_parses_response(tmp_path: Path) -> None:
    fake_coder = tmp_path / "coder"
    fake_coder.write_text("#!/bin/sh\n", encoding="utf-8")

    fake_proc = types.SimpleNamespace(
        returncode=0,
        stdout=json.dumps({"conversation_id": "c42GDDY", "reply": "Done!"}),
        stderr="",
    )
    with patch("china_cities_esri.shelley_bridge.subprocess.run", return_value=fake_proc) as m:
        resp = ask_shelley_via_coder(
            prompt="hello",
            conversation_id="c42GDDY",
            workspace="shelley-holiday-spice",
            coder_exe=str(fake_coder),
        )

    assert resp == ShelleyResponse(conversation_id="c42GDDY", reply="Done!")
    sent_cmd = m.call_args.args[0]
    assert sent_cmd[:4] == [str(fake_coder), "ssh", "shelley-holiday-spice", "--"]
    assert "china_cities_esri.remote_runner" in sent_cmd


def test_append_chat_log(tmp_path: Path) -> None:
    log_file = tmp_path / "shelley_chat_log.md"
    append_chat_log(
        log_file,
        prompt="what is in urban_form?",
        response=ShelleyResponse(conversation_id="c42GDDY", reply="50 gdbs"),
        timestamp=datetime(2026, 12, 18, 2, 0, 0),
    )
    text = log_file.read_text(encoding="utf-8")
    assert "## 2026-12-18 02:00:00 (`c42GDDY`)" in text
    assert "what is in urban_form?" in text
    assert "50 gdbs" in text


def test_pyt_toolbox_parses_and_builds_parameters(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeParameter:
        def __init__(self, **kwargs) -> None:
            self.__dict__.update(kwargs)
            self.value = None
            self.valueAsText = ""

    fake_arcpy = types.ModuleType("arcpy")
    fake_arcpy.Parameter = _FakeParameter  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "arcpy", fake_arcpy)

    pyt_path = Path(__file__).resolve().parent.parent / "toolboxes" / "shelley_tools.pyt"
    loader = importlib.machinery.SourceFileLoader("shelley_tools_pyt", str(pyt_path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)

    tb = mod.Toolbox()
    assert tb.label == "Shelley Tools"
    assert len(tb.tools) == 6

    ask_tool = mod.AskShelley()
    params = ask_tool.getParameterInfo()
    assert len(params) == 9
    assert params[0].name == "prompt"
    assert params[1].value == "c42GDDY"
    assert params[6].name == "auto_pull"
    assert params[6].value is True
    assert params[7].name == "stream_progress"
    assert params[7].value is True

    # Simulate ArcGIS Pro clearing custom sys.path entries before execute()
    src_dir = str(pyt_path.resolve().parent.parent / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    monkeypatch.delitem(sys.modules, "china_cities_esri.shelley_bridge", raising=False)
    monkeypatch.delitem(sys.modules, "china_cities_esri", raising=False)

    reloaded = mod._load_bridge()
    assert hasattr(reloaded, "ask_shelley_via_coder")


def test_git_pull_repo_detailed_detects_changed_files(tmp_path: Path) -> None:
    responses = [
        types.SimpleNamespace(returncode=0, stdout="aaa111\n", stderr=""),
        types.SimpleNamespace(returncode=0, stdout="Updating aaa111..bbb222\n", stderr=""),
        types.SimpleNamespace(returncode=0, stdout="bbb222\n", stderr=""),
        types.SimpleNamespace(
            returncode=0,
            stdout="src/china_cities_esri/map_tools.py\ntoolboxes/shelley_tools.pyt\n",
            stderr="",
        ),
    ]
    with patch("china_cities_esri.shelley_bridge.subprocess.run", side_effect=responses):
        res = git_pull_repo_detailed(tmp_path)

    assert res.updated is True
    assert res.before_head == "aaa111"
    assert res.after_head == "bbb222"
    assert res.changed_files == [
        "src/china_cities_esri/map_tools.py",
        "toolboxes/shelley_tools.pyt",
    ]


def test_extract_stream_events_and_format_for_pro() -> None:
    agent_msg = {
        "sequence_id": 10,
        "type": "agent",
        "end_of_turn": False,
        "llm_data": {
            "Content": [
                {"Type": 3, "Thinking": "**Checking tests**\nRunning pytest now."},
                {
                    "Type": 5,
                    "ToolName": "bash",
                    "ToolInput": {"command": "uv run pytest -v"},
                },
            ]
        },
    }
    tool_res_msg = {
        "sequence_id": 11,
        "type": "user",
        "llm_data": {
            "Content": [
                {
                    "Type": 6,
                    "ToolError": False,
                    "ToolResult": [{"Text": "31 passed in 0.12s"}],
                }
            ]
        },
    }
    git_msg = {
        "sequence_id": 12,
        "type": "gitinfo",
        "content": [{"Text": "~/workspace/china-cities-esri (main) now at abc1234"}],
    }

    evts = (
        extract_stream_events(agent_msg)
        + extract_stream_events(tool_res_msg)
        + extract_stream_events(git_msg)
    )
    assert [e["event"] for e in evts] == ["thinking", "tool_call", "tool_result", "gitinfo"]

    formatted = [format_stream_event_for_pro(e) for e in evts]
    assert formatted[0] == ("info", "  [thinking] **Checking tests** Running pytest now.")
    assert formatted[1] == ("info", "  [tool: bash] $ uv run pytest -v")
    assert formatted[2] == ("info", "  [result: ok] 31 passed in 0.12s")
    assert formatted[3] == ("info", "  [git] ~/workspace/china-cities-esri (main) now at abc1234")


def test_ask_shelley_via_coder_streams_events_live(tmp_path: Path) -> None:
    import io

    fake_coder = tmp_path / "coder"
    fake_coder.write_text("#!/bin/sh\n", encoding="utf-8")

    stream_lines = "\n".join(
        [
            json.dumps({"event": "thinking", "seq": 10, "text": "Inspecting repo"}),
            json.dumps({"event": "tool_call", "seq": 10, "tool": "bash", "summary": "$ pytest"}),
            json.dumps({"event": "done", "conversation_id": "c42GDDY", "reply": "All good!"}),
        ]
    )

    class _FakePopen:
        def __init__(self, *args, **kwargs) -> None:
            self.stdin = io.StringIO()
            self.stdout = io.StringIO(stream_lines + "\n")
            self.stderr = io.StringIO("")
            self.returncode = 0

        def wait(self, timeout=None) -> int:
            return 0

        def kill(self) -> None:
            return None

    seen: list[dict] = []
    with patch("china_cities_esri.shelley_bridge.subprocess.Popen", _FakePopen):
        resp = ask_shelley_via_coder(
            prompt="status?",
            conversation_id="c42GDDY",
            coder_exe=str(fake_coder),
            on_event=seen.append,
        )

    assert resp == ShelleyResponse(conversation_id="c42GDDY", reply="All good!")
    assert [e["event"] for e in seen] == ["thinking", "tool_call"]
