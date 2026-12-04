param(
    [Parameter(Mandatory)][ValidateSet('codex','claude')][string]$Client,
    [ValidateSet('connect','status','disconnect')][string]$Action = 'connect',
    [int]$Port = 8765,
    # Claude only: register for this one Git project (local scope), so the MCP process starts only in its sessions.
    [string]$Project
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$cli = (Get-Command $Client -ErrorAction Stop).Source
$name = 'agentforge-native'
$scope = if ($Client -ne 'claude') { @() } elseif ($Project) { @('--scope','local') } else { @('--scope','user') }
if ($Project) {
    if ($Client -ne 'claude') { throw '-Project is supported for Claude Code only.' }
    Push-Location -LiteralPath (Resolve-Path -LiteralPath $Project)
}

# Windows PowerShell 5.1 turns native stderr into a terminating error under 'Stop'.
function Invoke-Cli { $ErrorActionPreference = 'Continue'; & $cli @args 2>&1 | Out-Null }

try {
    if ($Action -eq 'status') { & $cli mcp get $name; exit $LASTEXITCODE }
    if ($Action -eq 'disconnect') { & $cli mcp remove $name @scope; exit $LASTEXITCODE }
    $python = (Get-Command python -ErrorAction Stop).Source
    $null = Invoke-Cli mcp get $name
    if ($LASTEXITCODE -ne 0) {
        # Quoted: PowerShell drops a bare -- when $cli is a .ps1 shim (npm installs).
        & $cli mcp add $name @scope --env "PYTHONPATH=$root" '--' $python -X utf8 -m agentforge.cli native-mcp $Client --port $Port
        if ($LASTEXITCODE -ne 0) { throw 'MCP registration failed.' }
    }
    if ($Client -eq 'codex') {
        $clientHome = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $env:USERPROFILE '.codex' }
    } else {
        $clientHome = if ($env:CLAUDE_CONFIG_DIR) { $env:CLAUDE_CONFIG_DIR } else { Join-Path $env:USERPROFILE '.claude' }
    }
    $skill = Join-Path $clientHome 'skills/agentforge-native'
    New-Item -ItemType Directory -Force -Path $skill | Out-Null
    Copy-Item -LiteralPath (Join-Path $root 'skills/agentforge-native/SKILL.md') -Destination (Join-Path $skill 'SKILL.md') -Force
    Write-Output 'Open a new client session after registration. The AgentForge service starts on first use.'
} finally {
    if ($Project) { Pop-Location }
}
