# Start the local installation manager from this reviewed source tree.
# Never change the user's execution policy or load settings from an .env file.
$ErrorActionPreference = 'Stop'
$uv = (Get-Command uv.exe -CommandType Application -ErrorAction Stop).Source
$python = & $uv python find --no-python-downloads --managed-python 3.12.13
if ($LASTEXITCODE -ne 0 -or -not $python) {
    throw 'Install managed CPython 3.12.13 with uv, then reopen NexaWeave.'
}
& $python -IBS (Join-Path $PSScriptRoot 'tools\personal\launch.py')
if ($LASTEXITCODE -ne 0) { throw 'The personal installation manager could not start.' }
