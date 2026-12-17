# china-cities-esri

Python scripts and helpers for working with ArcGIS Pro (`.aprx` / `arcpy`) projects.

**Workflow:** Develop, lint, and test pure-Python logic in this repo from Linux (e.g. a Coder workstation), push to GitHub, then pull and execute against local `.aprx` projects on Windows inside ArcGIS Pro's Python environment.

## Structure

```text
├── config.example.json          # Copy to config.local.json (gitignored) on Windows
├── pyproject.toml               # uv / pytest / ruff configuration (zero runtime deps)
├── scripts/
│   ├── explore_urban_form.py  # Connects `urban_form` folder to .aprx & writes Markdown report
│   └── inspect_aprx.py        # Starter ArcPy script: lists maps, layers, broken links, layouts
├── src/china_cities_esri/
│   ├── config.py                # Cross-platform JSON config loader
│   ├── explore.py               # Folder/database connections, filesystem scan & report renderer
│   ├── gdb_audit.py             # File Geodatabase dataset inventory & exact duplicate checker
│   └── pro_env.py               # Safe arcpy import wrapper
├── tests/                       # Pure-Python unit tests runnable on Linux or Windows
└── windows/
    ├── run_pro.bat              # Windows Batch launcher using ArcGIS Pro's Python
    └── run_pro.ps1              # Windows PowerShell launcher using ArcGIS Pro's Python
```

## 1. Developing on Linux (Coder Workstation)

```bash
uv sync
uv run pytest
uv run ruff check .
```

Keep scripts compatible with Python 3.9+ and standard-library-only runtime imports (plus `arcpy`) so they run directly in ArcGIS Pro's default `arcgispro-py3` conda environment without extra package installs.

## 2. Running on Windows (ArcGIS Pro Machine)

1. Clone the repository on Windows:
   ```bat
   git clone https://github.com/jonjab/china-cities-esri.git
   cd china-cities-esri
   ```
2. Create your local Windows path config (gitignored):
   ```bat
   copy config.example.json config.local.json
   ```
   Edit `config.local.json` and set `aprx_path` to your `.aprx` file (use forward slashes `C:/GIS/...` or escaped backslashes `C:\\GIS\\...`).
3. Run the starter inspection script:
   ```bat
   windows\run_pro.bat scripts\inspect_aprx.py
   ```
   Or in PowerShell:
   ```powershell
   .\windows\run_pro.ps1 scripts\inspect_aprx.py
   ```
4. Connect `urban_form` (`../`) and all discovered File Geodatabases to the `.aprx`, check for exact duplicate datasets, and generate `project/urban_form_report.md` (run from `project/`):
   ```bat
   cd project
   ..\windows\run_pro.bat ..\scripts\explore_urban_form.py
   ```
   *(Close ArcGIS Pro first if you want the script to save the new folder/database connections into the `.aprx`, or pass `--target` / `--output` to customize paths.)*

## Daily Loop

1. Write/update scripts here in Coder, run `uv run pytest`, commit, and `git push`.
2. On Windows: `git pull` and run `windows\run_pro.bat scripts\<your_script>.py` (or automate over SSH if OpenSSH Server is enabled on Windows).
