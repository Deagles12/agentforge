param(
    [string]$RepoRoot = (Split-Path -Parent $PSScriptRoot)
)
$ErrorActionPreference = 'Stop'
$RepoRoot = (Resolve-Path -LiteralPath $RepoRoot).Path
$CodexHome = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $env:USERPROFILE '.codex' }
$SkillSource = Join-Path $RepoRoot 'skills\agent-swarm\SKILL.md'
$SkillTarget = Join-Path $CodexHome 'skills\agent-swarm\SKILL.md'
if (-not (Test-Path -LiteralPath $SkillSource)) { throw "Skill missing: $SkillSource" }
if (Test-Path -LiteralPath $SkillTarget) {
    Write-Output "Global skill already exists; leaving it unchanged: $SkillTarget"
} else {
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $SkillTarget) | Out-Null
    Copy-Item -LiteralPath $SkillSource -Destination $SkillTarget
}

$existing = (& codex mcp list 2>$null | Out-String)
if ($LASTEXITCODE -ne 0) { throw 'Could not inspect Codex MCP registrations.' }
if ($existing -match '(?m)^agentforge(?:\s|$)') {
    Write-Output 'Codex MCP server "agentforge" already exists; leaving its configuration unchanged.'
} else {
    $python = (Get-Command python -ErrorAction Stop).Source
    $appHome = Join-Path $env:USERPROFILE 'Documents\Codex\AgentForge'
    & codex mcp add agentforge --env "PYTHONPATH=$RepoRoot" --env "AGENTFORGE_HOME=$appHome" -- $python -m agentforge.cli mcp
    if ($LASTEXITCODE -ne 0) { throw 'Could not register the AgentForge MCP server with Codex.' }
}
Write-Output "Installed global skill: $SkillTarget"
Write-Output 'Codex MCP configuration preserved; AgentForge was added only if absent.'
