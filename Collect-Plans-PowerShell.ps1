#requires -Version 5.1
[CmdletBinding()]
param(
    [string]$CasesPath,
    [string]$OutputDirectory,
    [string]$PostgresContainer = 'aml-postgres-demo-postgres-1',
    [string]$Neo4jContainer = 'aml-neo4j-demo-neo4j-1'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $CasesPath) { $CasesPath = Join-Path $root 'cases.json' }
$casesCopy = Get-Content -LiteralPath $CasesPath -Raw -Encoding UTF8
$cases = @(($casesCopy | ConvertFrom-Json).cases)
if ($cases.Count -eq 0 -or @($cases.case_id | Sort-Object -Unique).Count -ne $cases.Count) {
    throw 'Expected at least one case and distinct case IDs.'
}
foreach ($case in $cases) {
    if ($case.case_id -notmatch '^[a-zA-Z0-9][a-zA-Z0-9_-]*$' -or $case.query_id -notin @('Q1', 'Q2', 'Q3')) {
        throw "Invalid case: $($case.case_id)"
    }
}
if (-not $OutputDirectory) {
    $OutputDirectory = Join-Path $root ('results\powershell-plans-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
}
$output = [IO.Path]::GetFullPath($OutputDirectory)
New-Item -Path $output -ItemType Directory | Out-Null
$caseDirectory = Join-Path $output 'by-case'
New-Item -Path $caseDirectory -ItemType Directory | Out-Null
$snapshot = Join-Path $output 'cases.json'
$casesCopy | Set-Content -LiteralPath $snapshot -Encoding UTF8

$systems = @(
    @{ Name = 'PostgreSQL'; Mode = 'EXPLAIN (ANALYZE, BUFFERS)'; Container = $PostgresContainer; ScriptSuffix = '-postgres'; ReportName = 'postgres-explain-analyze-buffers.txt' },
    @{ Name = 'Neo4j'; Mode = 'PROFILE'; Container = $Neo4jContainer; ScriptSuffix = ''; ReportName = 'neo4j-profile.txt' }
)
$completed = 0
$total = $cases.Count * $systems.Count
Write-Host "Plan reports: $output"
foreach ($system in $systems) {
    $combined = Join-Path $output $system.ReportName
    @(
        "$($system.Name) $($system.Mode)"
        "Container: $($system.Container)"
        "Started_at: $([DateTimeOffset]::Now.ToString('o'))"
        'One instrumented execution per case. Case parameters are recorded in each section.'
    ) | Set-Content -LiteralPath $combined -Encoding UTF8

    foreach ($case in $cases) {
        $script = Join-Path $root ($case.query_id + $system.ScriptSuffix + '.ps1')
        $caseFile = Join-Path $caseDirectory "$($system.Name)-$($case.query_id)-$($case.case_id).txt"
        ('', ('=' * 72), "$($case.query_id) / $($case.case_id)", ('=' * 72)) |
            Add-Content -LiteralPath $combined -Encoding UTF8
        try {
            & $script -Plan -CaseId $case.case_id -CasesPath $snapshot -ContainerName $system.Container -OutputPath $caseFile
            $content = Get-Content -LiteralPath $caseFile -Raw -Encoding UTF8
            if ($content -notmatch '(?m)^Status: success\r?$') {
                throw "Plan report did not record success for $($case.case_id)."
            }
            $content.TrimEnd() | Add-Content -LiteralPath $combined -Encoding UTF8
            $completed++
            Write-Host "Collected $completed/$total plans."
        }
        catch {
            ('Status: error', "Error: $($_.Exception.Message)") | Add-Content -LiteralPath $combined -Encoding UTF8
            Write-Warning "$($system.Name) / $($case.case_id) failed: $($_.Exception.Message)"
        }
    }
}
if ($completed -ne $total) {
    throw "Collected $completed of $total plans. See $output for errors."
}
Write-Host "Collected all $total plans in $output."
