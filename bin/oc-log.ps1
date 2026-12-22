$ErrorActionPreference = 'Stop'
$entry = Join-Path (Split-Path -Parent $PSScriptRoot) 'scripts\oc_log.py'
& python $entry @args
exit $LASTEXITCODE
