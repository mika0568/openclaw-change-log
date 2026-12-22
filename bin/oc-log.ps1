$ErrorActionPreference = 'Stop'
$entry = Join-Path (Split-Path -Parent $PSScriptRoot) 'scripts/oc_log.py'
$python = $env:OC_LOG_PYTHON
if (-not $python) {
  foreach ($name in @('python', 'python3', 'py')) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source) { $python = $cmd.Source; break }
  }
}
if (-not $python) {
  Write-Error 'Python 3.9+ not found. Install Python or set OC_LOG_PYTHON.'
  exit 1
}
& $python $entry @args
exit $LASTEXITCODE