param(
    [Parameter(Mandatory)][ValidateSet('codex','claude')][string]$Client,
    [ValidateSet('connect','status','disconnect')][string]$Action = 'connect',
    [int]$Port = 8765
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$cli = (Get-Command $Client -ErrorAction Stop).Source
$name = 'agentforge-native'
$scope = if ($Client -eq 'claude') { @('--scope','user') } else { @() }
if ($Action -eq 'status') {
    & $cli mcp get $name
    exit $LASTEXITCODE
}
if ($Action -eq 'disconnect') {
    & $cli mcp remove $name @scope
    exit $LASTEXITCODE
}
$python = (Get-Command python -ErrorAction Stop).Source
& $cli mcp get $name 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    & $cli mcp add $name @scope --env "PYTHONPATH=$root" -- $python -X utf8 -m agentforge.cli native-mcp $Client --port $Port
    if ($LASTEXITCODE -ne 0) { throw 'MCP registration failed.' }
}
if ($Client -eq 'codex') {
    $clientHome = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $env:USERPROFILE '.codex' }
} else {
    $clientHome = if ($env:CLAUDE_CONFIG_DIR) { $env:CLAUDE_CONFIG_DIR } else { Join-Path $env:USERPROFILE '.claude' }
}
$skill = Join-Path $clientHome 'skills/agentforge-native'
New-Item -ItemType Directory -Force -Path $skill | Out-Null
$destination = Join-Path $skill 'SKILL.md'
if (!(Test-Path -LiteralPath $destination)) {
    Copy-Item -LiteralPath (Join-Path $root 'skills/agentforge-native/SKILL.md') -Destination $destination
}
Write-Output 'Open a new client session after registration.'
