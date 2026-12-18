"""ArcGIS Pro Python Toolbox (.pyt) for chatting with Shelley and pulling repo updates."""

from __future__ import annotations

import importlib
import inspect
import sys
from pathlib import Path

import arcpy  # type: ignore[import-not-found]


def _repo_root() -> Path:
    try:
        anchor = Path(__file__)
    except NameError:
        anchor = Path(inspect.getfile(Toolbox))
    return anchor.resolve().parent.parent


def _ensure_src_on_path() -> Path:
    src_dir = _repo_root() / "src"
    src_str = str(src_dir)
    if src_str not in sys.path:
        sys.path.insert(0, src_str)
    importlib.invalidate_caches()
    return src_dir


_ensure_src_on_path()


def _load_bridge():
    _ensure_src_on_path()
    import china_cities_esri.shelley_bridge as bridge

    return importlib.reload(bridge)


def _load_map_tools():
    _ensure_src_on_path()
    from china_cities_esri import map_tools

    return importlib.reload(map_tools)


class Toolbox:
    """ArcGIS Pro Python Toolbox container."""

    def __init__(self) -> None:
        self.label = "Shelley Tools"
        self.alias = "shelley_tools"
        self.tools = [
            AskShelley,
            GitPullRepo,
            AddGeoreferencedScans,
            SortRastersByExtent,
            CreateRasterBoundingBoxes,
            RenameAndSortLayersByYear,
        ]


class AskShelley:
    """Send a prompt (and optional live CURRENT project context) to Shelley via `coder ssh`."""

    def __init__(self) -> None:
        self.label = "Ask Shelley"
        self.description = (
            "Send a question or instruction to the Shelley agent in your Coder workspace "
            "via `coder ssh` and print the reply in Geoprocessing Messages."
        )
        self.canRunInBackground = False

    def getParameterInfo(self) -> list[arcpy.Parameter]:
        p_prompt = arcpy.Parameter(
            displayName="Prompt",
            name="prompt",
            datatype="GPString",
            parameterType="Required",
            direction="Input",
        )

        p_conv = arcpy.Parameter(
            displayName="Conversation ID (or NEW)",
            name="conversation_id",
            datatype="GPString",
            parameterType="Optional",
            direction="Input",
        )
        p_conv.value = "c42GDDY"

        p_context = arcpy.Parameter(
            displayName="Include Active Map & Layer Context",
            name="include_context",
            datatype="GPBoolean",
            parameterType="Optional",
            direction="Input",
        )
        p_context.value = True

        p_workspace = arcpy.Parameter(
            displayName="Coder Workspace",
            name="workspace",
            datatype="GPString",
            parameterType="Optional",
            direction="Input",
        )
        p_workspace.value = "shelley-holiday-spice"

        p_timeout = arcpy.Parameter(
            displayName="Timeout (seconds)",
            name="timeout_seconds",
            datatype="GPLong",
            parameterType="Optional",
            direction="Input",
        )
        p_timeout.value = 180

        p_save_log = arcpy.Parameter(
            displayName="Append Reply to project/shelley_chat_log.md",
            name="save_to_log",
            datatype="GPBoolean",
            parameterType="Optional",
            direction="Input",
        )
        p_save_log.value = True

        p_auto_pull = arcpy.Parameter(
            displayName="Auto-Pull Updates from GitHub After Reply",
            name="auto_pull",
            datatype="GPBoolean",
            parameterType="Optional",
            direction="Input",
        )
        p_auto_pull.value = True

        p_stream = arcpy.Parameter(
            displayName="Show Live Shelley Activity Stream",
            name="stream_progress",
            datatype="GPBoolean",
            parameterType="Optional",
            direction="Input",
        )
        p_stream.value = True

        p_reply = arcpy.Parameter(
            displayName="Reply Text",
            name="reply_text",
            datatype="GPString",
            parameterType="Derived",
            direction="Output",
        )

        return [
            p_prompt,
            p_conv,
            p_context,
            p_workspace,
            p_timeout,
            p_save_log,
            p_auto_pull,
            p_stream,
            p_reply,
        ]

    def isLicensed(self) -> bool:
        return True

    def updateParameters(self, parameters: list[arcpy.Parameter]) -> None:
        return

    def updateMessages(self, parameters: list[arcpy.Parameter]) -> None:
        return

    def execute(self, parameters: list[arcpy.Parameter], messages) -> None:
        bridge = _load_bridge()

        raw_prompt = parameters[0].valueAsText or ""
        conv_id = (parameters[1].valueAsText or "").strip()
        include_ctx = bool(parameters[2].value)
        workspace = bridge.resolve_default_workspace(parameters[3].valueAsText)
        timeout = int(parameters[4].value or 180)
        save_to_log = bool(parameters[5].value)
        auto_pull = bool(parameters[6].value)
        stream_progress = bool(parameters[7].value)

        pro_ctx = None
        if include_ctx:
            messages.addMessage("Collecting active ArcGIS Pro project context...")
            pro_ctx = bridge.collect_current_pro_context(arcpy)

        full_prompt = bridge.build_prompt(raw_prompt, pro_ctx)
        target_label = conv_id if conv_id else "NEW"
        messages.addMessage(
            f"Sending prompt to Shelley (`{workspace}`, conversation `{target_label}`)..."
        )

        def _on_stream_event(evt: dict) -> None:
            formatted = bridge.format_stream_event_for_pro(evt)
            if formatted is None:
                return
            level, text = formatted
            if level == "warning":
                messages.addWarningMessage(text)
            else:
                messages.addMessage(text)
            if hasattr(arcpy, "SetProgressorLabel"):
                arcpy.SetProgressorLabel(text.strip()[:120])

        progressor_active = False
        if stream_progress and hasattr(arcpy, "SetProgressor"):
            arcpy.SetProgressor("default", "Waiting for Shelley...")
            progressor_active = True

        try:
            resp = bridge.ask_shelley_via_coder(
                prompt=full_prompt,
                conversation_id=conv_id,
                workspace=workspace,
                timeout=timeout,
                on_event=_on_stream_event if stream_progress else None,
            )
        finally:
            if progressor_active and hasattr(arcpy, "ResetProgressor"):
                arcpy.ResetProgressor()

        messages.addMessage(f"--- Shelley ({resp.conversation_id}) ---")
        for line in resp.reply.splitlines():
            messages.addMessage(line)
        messages.addMessage("--- End Reply ---")

        repo_root = _repo_root()
        if save_to_log:
            log_path = repo_root / "project" / "shelley_chat_log.md"
            bridge.append_chat_log(log_path, prompt=raw_prompt, response=resp)
            messages.addMessage(f"Saved exchange to: {log_path}")

        if auto_pull:
            try:
                pull_res = bridge.git_pull_repo_detailed(repo_root)
                if pull_res.updated:
                    messages.addMessage(
                        f"Auto-pulled updates from GitHub ({len(pull_res.changed_files)} file(s)):"
                    )
                    for rel_f in pull_res.changed_files:
                        messages.addMessage(f"  - {rel_f}")
                    if "toolboxes/shelley_tools.pyt" in pull_res.changed_files:
                        _try_refresh_toolbox(messages)
                else:
                    messages.addMessage("GitHub check: repository is already up to date.")
            except (RuntimeError, OSError) as exc:
                messages.addWarningMessage(f"Auto-pull skipped/failed: {exc}")

        parameters[8].value = resp.reply

    def postExecute(self, parameters: list[arcpy.Parameter]) -> None:
        return


def _try_refresh_toolbox(messages) -> None:
    """Best-effort refresh when `shelley_tools.pyt` itself changed on disk."""
    pyt_path = _repo_root() / "toolboxes" / "shelley_tools.pyt"
    try:
        arcpy.ImportToolbox(str(pyt_path))
    except (AttributeError, RuntimeError, OSError):
        pass

    try:
        aprx = arcpy.mp.ArcGISProject("CURRENT")
        if hasattr(aprx, "updateToolboxes") and hasattr(aprx, "toolboxes"):
            aprx.updateToolboxes(list(aprx.toolboxes), True)
    except (AttributeError, RuntimeError, OSError):
        pass

    messages.addWarningMessage(
        "toolboxes/shelley_tools.pyt was updated. ArcGIS Pro does not expose an ArcPy "
        "RefreshCatalog() API for the Catalog pane—if you added/renamed tools or parameters, "
        "right-click shelley_tools.pyt -> Refresh in Catalog to update the tool list."
    )


class GitPullRepo:
    """Run `git pull --ff-only` in this repository from inside ArcGIS Pro."""

    def __init__(self) -> None:
        self.label = "Pull Latest Scripts from GitHub"
        self.description = "Run `git pull --ff-only` in the china-cities-esri repository."
        self.canRunInBackground = False

    def getParameterInfo(self) -> list[arcpy.Parameter]:
        p_out = arcpy.Parameter(
            displayName="Git Output",
            name="git_output",
            datatype="GPString",
            parameterType="Derived",
            direction="Output",
        )
        return [p_out]

    def isLicensed(self) -> bool:
        return True

    def updateParameters(self, parameters: list[arcpy.Parameter]) -> None:
        return

    def updateMessages(self, parameters: list[arcpy.Parameter]) -> None:
        return

    def execute(self, parameters: list[arcpy.Parameter], messages) -> None:
        bridge = _load_bridge()
        repo_root = _repo_root()
        messages.addMessage(f"Running git pull in {repo_root}...")
        out = bridge.git_pull_repo(repo_root)
        for line in out.splitlines():
            messages.addMessage(line)
        parameters[0].value = out

    def postExecute(self, parameters: list[arcpy.Parameter]) -> None:
        return


class AddGeoreferencedScans:
    """Discover georeferenced rasters in `agsl_scans` and add them to a map in CURRENT."""

    def __init__(self) -> None:
        self.label = "Add Georeferenced Scans to Map"
        self.description = (
            "Find all georeferenced rasters under urban_form/agsl_scans and add them "
            "to a new (or existing) map in the open ArcGIS Pro project."
        )
        self.canRunInBackground = False

    def getParameterInfo(self) -> list[arcpy.Parameter]:
        p_map = arcpy.Parameter(
            displayName="Target Map Name",
            name="map_name",
            datatype="GPString",
            parameterType="Required",
            direction="Input",
        )
        p_map.value = "agsl_scans_georeferenced"

        p_dir = arcpy.Parameter(
            displayName="Scans Folder (optional, defaults to urban_form/agsl_scans)",
            name="scan_dir",
            datatype="DEFolder",
            parameterType="Optional",
            direction="Input",
        )

        p_open = arcpy.Parameter(
            displayName="Open Map View When Finished",
            name="open_view",
            datatype="GPBoolean",
            parameterType="Optional",
            direction="Input",
        )
        p_open.value = True

        p_save = arcpy.Parameter(
            displayName="Save Project (.aprx) Afterward",
            name="save_project",
            datatype="GPBoolean",
            parameterType="Optional",
            direction="Input",
        )
        p_save.value = True

        p_count = arcpy.Parameter(
            displayName="Layers Added",
            name="added_count",
            datatype="GPLong",
            parameterType="Derived",
            direction="Output",
        )

        return [p_map, p_dir, p_open, p_save, p_count]

    def isLicensed(self) -> bool:
        return True

    def updateParameters(self, parameters: list[arcpy.Parameter]) -> None:
        return

    def updateMessages(self, parameters: list[arcpy.Parameter]) -> None:
        return

    def execute(self, parameters: list[arcpy.Parameter], messages) -> None:
        map_tools = _load_map_tools()
        map_name = (parameters[0].valueAsText or "agsl_scans_georeferenced").strip()
        explicit_dir_str = (parameters[1].valueAsText or "").strip()
        open_view = bool(parameters[2].value)
        save_project = bool(parameters[3].value)

        aprx = arcpy.mp.ArcGISProject("CURRENT")
        aprx_path = Path(aprx.filePath)
        scan_dir = map_tools.resolve_agsl_scans_dir(
            aprx_path,
            explicit_dir=Path(explicit_dir_str) if explicit_dir_str else None,
        )
        if not scan_dir.is_dir():
            raise NotADirectoryError(f"Scans folder not found: {scan_dir}")

        messages.addMessage(f"Scanning for georeferenced rasters in: {scan_dir}")
        rasters = map_tools.find_georeferenced_rasters(scan_dir, arcpy)
        messages.addMessage(f"Found {len(rasters)} georeferenced raster(s).")

        result = map_tools.add_rasters_to_map(
            aprx,
            rasters,
            map_name=map_name,
            open_view=open_view,
            save_if_disk=save_project,
            arcpy=arcpy,
        )

        action = "Created" if result.created_map else "Updated"
        messages.addMessage(
            f"{action} map '{result.map_name}': added {len(result.added)}, "
            f"already present {len(result.skipped_existing)}, failed {len(result.failed)}."
        )
        for raster, err in result.failed:
            messages.addWarningMessage(f"Failed to add {raster.rel_path}: {err}")
        for warn in result.warnings:
            messages.addWarningMessage(warn)

        parameters[4].value = len(result.added)

    def postExecute(self, parameters: list[arcpy.Parameter]) -> None:
        return


class SortRastersByExtent:
    """Sort raster layers in a map so smallest extents are on top and largest on bottom."""

    def __init__(self) -> None:
        self.label = "Sort Raster Layers by Extent"
        self.description = (
            "Order raster layers in the active (or named) map from smallest extent on top "
            "to largest extent on bottom so all rasters remain visible."
        )
        self.canRunInBackground = False

    def getParameterInfo(self) -> list[arcpy.Parameter]:
        p_map = arcpy.Parameter(
            displayName="Map Name (optional, defaults to active map)",
            name="map_name",
            datatype="GPString",
            parameterType="Optional",
            direction="Input",
        )

        p_save = arcpy.Parameter(
            displayName="Save Project (.aprx) Afterward",
            name="save_project",
            datatype="GPBoolean",
            parameterType="Optional",
            direction="Input",
        )
        p_save.value = True

        p_count = arcpy.Parameter(
            displayName="Sorted Layer Count",
            name="sorted_count",
            datatype="GPLong",
            parameterType="Derived",
            direction="Output",
        )

        return [p_map, p_save, p_count]

    def isLicensed(self) -> bool:
        return True

    def updateParameters(self, parameters: list[arcpy.Parameter]) -> None:
        return

    def updateMessages(self, parameters: list[arcpy.Parameter]) -> None:
        return

    def execute(self, parameters: list[arcpy.Parameter], messages) -> None:
        map_tools = _load_map_tools()
        map_name = (parameters[0].valueAsText or "").strip() or None
        save_project = bool(parameters[1].value)

        aprx = arcpy.mp.ArcGISProject("CURRENT")
        res = map_tools.sort_map_rasters_by_extent(
            aprx,
            map_name=map_name,
            save_if_disk=save_project,
            arcpy=arcpy,
        )

        messages.addMessage(
            f"Sorted {len(res.sorted_layers)} raster layer(s) in '{res.map_name}' "
            "(smallest on top -> largest on bottom)."
        )
        if res.sorted_layers:
            messages.addMessage(f"  Top (smallest): {res.sorted_layers[0][0]}")
            messages.addMessage(f"  Bottom (largest): {res.sorted_layers[-1][0]}")
        for skipped in res.skipped_layers:
            messages.addMessage(f"  Left unchanged (non-raster/no extent): {skipped}")
        for warn in res.warnings:
            messages.addWarningMessage(warn)

        parameters[2].value = len(res.sorted_layers)

    def postExecute(self, parameters: list[arcpy.Parameter]) -> None:
        return


class CreateRasterBoundingBoxes:
    """Create bounding boxes for all raster layers in default GDB and symbolize 10 pt green."""

    def __init__(self) -> None:
        self.label = "Create Raster Bounding Boxes"
        self.description = (
            "Create a polygon feature class in the default geodatabase with a bounding box "
            "for each raster layer in the map, add it on top, and symbolize with a 10 pt "
            "bright green border."
        )
        self.canRunInBackground = False

    def getParameterInfo(self) -> list[arcpy.Parameter]:
        p_map = arcpy.Parameter(
            displayName="Map Name (optional, defaults to active/first map)",
            name="map_name",
            datatype="GPString",
            parameterType="Optional",
            direction="Input",
        )

        p_fc = arcpy.Parameter(
            displayName="Output Feature Class Name (in Default GDB)",
            name="fc_name",
            datatype="GPString",
            parameterType="Required",
            direction="Input",
        )
        p_fc.value = "agsl_scans_bboxes"

        p_width = arcpy.Parameter(
            displayName="Border Width (pt)",
            name="outline_width_pt",
            datatype="GPDouble",
            parameterType="Optional",
            direction="Input",
        )
        p_width.value = 10.0

        p_save = arcpy.Parameter(
            displayName="Save Project (.aprx) Afterward",
            name="save_project",
            datatype="GPBoolean",
            parameterType="Optional",
            direction="Input",
        )
        p_save.value = True

        p_out = arcpy.Parameter(
            displayName="Output Feature Class",
            name="output_fc",
            datatype="DEFeatureClass",
            parameterType="Derived",
            direction="Output",
        )

        return [p_map, p_fc, p_width, p_save, p_out]

    def isLicensed(self) -> bool:
        return True

    def updateParameters(self, parameters: list[arcpy.Parameter]) -> None:
        return

    def updateMessages(self, parameters: list[arcpy.Parameter]) -> None:
        return

    def execute(self, parameters: list[arcpy.Parameter], messages) -> None:
        map_tools = _load_map_tools()
        map_name = (parameters[0].valueAsText or "").strip() or None
        fc_name = (parameters[1].valueAsText or "agsl_scans_bboxes").strip()
        outline_width = float(parameters[2].value if parameters[2].value is not None else 10.0)
        save_project = bool(parameters[3].value)

        aprx = arcpy.mp.ArcGISProject("CURRENT")
        res = map_tools.create_raster_bounding_boxes(
            aprx,
            map_name=map_name,
            fc_name=fc_name,
            outline_width_pt=outline_width,
            save_if_disk=save_project,
            arcpy=arcpy,
        )

        messages.addMessage(
            f"Created {res.feature_count} bounding box(es) in {res.fc_path} "
            f"and added '{res.layer_name}' on top of '{res.map_name}'."
        )
        for skipped in res.skipped_layers:
            messages.addMessage(f"  Skipped non-raster/no-extent layer: {skipped}")
        for warn in res.warnings:
            messages.addWarningMessage(warn)

        parameters[4].value = res.fc_path

    def postExecute(self, parameters: list[arcpy.Parameter]) -> None:
        return


class RenameAndSortLayersByYear:
    """Prefix layers with their year and sort no-year on top, then latest-to-earliest."""

    def __init__(self) -> None:
        self.label = "Rename and Sort Layers by Year"
        self.description = (
            "Prefix each map layer name with the year it already contains, move layers "
            "without a year to the top, and sort dated layers from latest to earliest."
        )
        self.canRunInBackground = False

    def getParameterInfo(self) -> list[arcpy.Parameter]:
        p_map = arcpy.Parameter(
            displayName="Map Name (optional, defaults to active/first map)",
            name="map_name",
            datatype="GPString",
            parameterType="Optional",
            direction="Input",
        )

        p_save = arcpy.Parameter(
            displayName="Save Project (.aprx) Afterward",
            name="save_project",
            datatype="GPBoolean",
            parameterType="Optional",
            direction="Input",
        )
        p_save.value = True

        p_count = arcpy.Parameter(
            displayName="Renamed Layer Count",
            name="renamed_count",
            datatype="GPLong",
            parameterType="Derived",
            direction="Output",
        )

        return [p_map, p_save, p_count]

    def isLicensed(self) -> bool:
        return True

    def updateParameters(self, parameters: list[arcpy.Parameter]) -> None:
        return

    def updateMessages(self, parameters: list[arcpy.Parameter]) -> None:
        return

    def execute(self, parameters: list[arcpy.Parameter], messages) -> None:
        map_tools = _load_map_tools()
        map_name = (parameters[0].valueAsText or "").strip() or None
        save_project = bool(parameters[1].value)

        aprx = arcpy.mp.ArcGISProject("CURRENT")
        res = map_tools.rename_and_sort_layers_by_year(
            aprx,
            map_name=map_name,
            save_if_disk=save_project,
            arcpy=arcpy,
        )

        messages.addMessage(
            f"Map '{res.map_name}': renamed {len(res.renamed)} layer(s); "
            f"{len(res.no_year_layers)} layer(s) without a year moved to top; "
            f"{len(res.dated_layers)} dated layer(s) sorted latest -> earliest."
        )
        for old, new in res.renamed[:10]:
            messages.addMessage(f"  {old} -> {new}")
        if len(res.renamed) > 10:
            messages.addMessage(f"  ... and {len(res.renamed) - 10} more renamed.")
        for warn in res.warnings:
            messages.addWarningMessage(warn)

        parameters[2].value = len(res.renamed)

    def postExecute(self, parameters: list[arcpy.Parameter]) -> None:
        return
