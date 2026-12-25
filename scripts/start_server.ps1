param(
  [string]$BindHost = "127.0.0.1",
  [int]$Port = 8765
)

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

Write-Host "Starting Google Flow Studio API on http://${BindHost}:${Port} (docs: /docs)..."
& $VenvPython -m google_flow_studio.cli serve --host $BindHost --port $Port
