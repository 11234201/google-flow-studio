$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"

$env:FLOW_STUDIO_ROOT = $RepoRoot
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $RepoRoot ".cache\ms-playwright"
$env:PIP_CACHE_DIR = Join-Path $RepoRoot ".cache\pip"
$env:GFLOW_CLI_HOME = Join-Path $RepoRoot ".runtime\gflow-home"
$env:GFLOW_CLI_OUTPUT_DIR = Join-Path $RepoRoot "outputs\gflow-raw"
$env:GFLOW_CLI_DB_PATH = Join-Path $RepoRoot ".runtime\gflow-home\gflow.db"
$env:TEMP = Join-Path $RepoRoot ".cache\tmp"
$env:TMP = Join-Path $RepoRoot ".cache\tmp"
New-Item -ItemType Directory -Force -Path $env:TEMP | Out-Null

Write-Host "Opening visible Chrome (isolated local profile under $RepoRoot\.runtime\chrome-profile)..."
& $VenvPython -m google_flow_studio.cli auth chrome
Write-Host "Tip: Also run `.venv\Scripts\flow-studio.exe auth gflow` once so gflow-cli caches your Flow session under $RepoRoot\.runtime\gflow-home."
