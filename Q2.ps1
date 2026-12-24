#requires -Version 5.1
<#
Run Q2 once against the current Neo4j container.
Read parameters from cases.json and save Neo4j's query timing to a text file.
#>
[CmdletBinding()]
param(
    [string]$ContainerName = 'aml-neo4j-demo-neo4j-1',
    [string]$CaseId = 'q2-24h-k3',
    [string]$CasesPath = '',
    [string]$OutputPath = '',
    [ValidateRange(0, 100)][int]$WarmupRuns = 0,
    [ValidateRange(1, 100)][int]$MeasuredRuns = 1,
    [switch]$Plan
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $CasesPath) { $CasesPath = Join-Path $projectRoot 'cases.json' }
if (-not $OutputPath) {
    $name = if ($Plan) { 'Q2-profile.txt' } else { 'Q2-time.txt' }
    $OutputPath = Join-Path $projectRoot "results\neo4j-powershell\$name"
}

function ConvertTo-CypherString {
    param([string]$Value)
    return "'" + $Value.Replace('\', '\\').Replace("'", "\'").Replace([string][char]13, '\r').Replace([string][char]10, '\n') + "'"
}

function Invoke-Neo4jShell {
    param(
        [string]$Cypher,
        [ValidateSet('plain', 'verbose')][string]$Format = 'verbose',
        [switch]$TimingOnly,
        [switch]$PlanOnly
    )

    # Credentials stay inside the container. Strip CR from Windows stdin for sh.
    $shellInput = @'
set -eu
if [ -z "${NEO4J_AUTH:-}" ] || [ "$NEO4J_AUTH" = "none" ]; then
    echo 'Expected NEO4J_AUTH=user/password in the Neo4j container.' >&2
    exit 1
fi
export NEO4J_USERNAME="${NEO4J_AUTH%%/*}"
export NEO4J_PASSWORD="${NEO4J_AUTH#*/}"
exec cypher-shell -a bolt://127.0.0.1:7687 -d neo4j --access-mode read --format __FORMAT__ --non-interactive --history in-memory --fail-fast <<'NEO4J_QUERY_INPUT'
__CYPHER_TEXT__
NEO4J_QUERY_INPUT
'@
    $shellInput = $shellInput.Replace('__FORMAT__', $Format).Replace('__CYPHER_TEXT__', $Cypher)
    $previousEncoding = $OutputEncoding
    try {
        $OutputEncoding = New-Object System.Text.UTF8Encoding($false)
        # Drain all rows from cypher-shell. For PROFILE, retain the plan and footer.
        $lines = @($shellInput | & docker exec -i $ContainerName sh -c "tr -d '\r' | sh" 2>&1 | ForEach-Object -Begin {
            $keepPlan = $false
            $previousLine = ''
        } -Process {
            if ($PlanOnly -and $_ -match '^\|\s+Plan\s+\|\s+Statement\s+\|') {
                $keepPlan = $true
                if ($previousLine -match '^\+[-+]+\+$') { $previousLine }
            }
            if ($_ -is [System.Management.Automation.ErrorRecord] -or
                ($PlanOnly -and $keepPlan) -or
                ($TimingOnly -and $_ -match '^(?:\d+ rows?\s*$|ready to start consuming query after)') -or
                (-not $PlanOnly -and -not $TimingOnly)) {
                $_
            }
            $previousLine = $_
        })
        $code = $LASTEXITCODE
    }
    finally {
        $OutputEncoding = $previousEncoding
    }
    $text = ($lines | ForEach-Object { [string]$_ }) -join [string][char]10
    if ($code -ne 0) {
        throw "Neo4j command failed (exit $code): $text"
    }
    return $text
}

$OutputPath = [System.IO.Path]::GetFullPath($OutputPath)
[System.IO.Directory]::CreateDirectory([System.IO.Path]::GetDirectoryName($OutputPath)) | Out-Null
$report = New-Object 'System.Collections.Generic.List[string]'
$report.Add('Query: Q2')
$report.Add("Case: $CaseId")
$report.Add("Container: $ContainerName")
$report.Add('Database: neo4j')
$report.Add("Started_at: $([DateTimeOffset]::Now.ToString('o'))")
if ($Plan) {
    $report.Add('Mode: PROFILE')
}
else {
    $report.Add("Measured_runs: $MeasuredRuns")
    $report.Add("Warmup_runs: $WarmupRuns")
    $report.Add('Timing_source: Neo4j cypher-shell summary; available_ms + consumed_ms.')
    $report.Add('Timing_scope: excludes Docker/CLI startup, parameter setup and Q2 seed lookup.')
}
# Replace an older success report immediately, including when this run fails.
($report.ToArray() + 'Status: running') | Set-Content -LiteralPath $OutputPath -Encoding UTF8

try {
    Get-Command docker -ErrorAction Stop | Out-Null
    $config = Get-Content -LiteralPath $CasesPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $selected = @($config.cases | Where-Object { $_.case_id -eq $CaseId -and $_.query_id -eq 'Q2' })
    if ($selected.Count -ne 1) {
        throw "Expected exactly one Q2 case named '$CaseId' in $CasesPath."
    }
    $case = $selected[0]
    if ([datetime]$case.t0 -ge [datetime]$case.t1) {
        throw 'The time window must have t0 < t1.'
    }
    $report.Add("Case_parameters: $($case | ConvertTo-Json -Compress)")
    $statement = Get-Content -LiteralPath (Join-Path $projectRoot 'queries\Q2.cypher') -Raw -Encoding UTF8
    $parameters = @(
        ':param t0 => ' + (ConvertTo-CypherString $case.t0)
        ':param t1 => ' + (ConvertTo-CypherString $case.t1)
    )
    if ($case.k -isnot [int] -or $case.k -lt 1 -or $case.k -gt $config.max_k -or $case.seed.Count -ne 2) {
        throw 'Q2 requires integer k within max_k and seed [bank_id, account_id].'
    }
    $bank = ConvertTo-CypherString ([string]$case.seed[0])
    $account = ConvertTo-CypherString ([string]$case.seed[1])
    # Resolve bank/account IDs before timing the original traversal query.
    $lookup = 'MATCH (a:Account {bank_id: ' + $bank + ', account_id: ' + $account + '}) RETURN a.acc_key AS seed;'
    $seedOutput = Invoke-Neo4jShell -Cypher $lookup -Format plain
    $seedRows = [regex]::Matches($seedOutput, '(?m)^\s*(-?\d+)\s*$')
    if ($seedRows.Count -ne 1) {
        throw "Expected one seed account; Neo4j returned: $seedOutput"
    }
    $seedKey = [long]::Parse($seedRows[0].Groups[1].Value, [Globalization.CultureInfo]::InvariantCulture)
    $report.Add("Resolved_seed_acc_key: $seedKey")
    $parameters += ':param seed => ' + $seedKey.ToString([Globalization.CultureInfo]::InvariantCulture)
    $statement = $statement.Replace('{K}', [string]$case.k)
    if ($Plan) {
        $cypher = ($parameters + 'PROFILE' + ($statement.Trim().TrimEnd(';') + ';')) -join [string][char]10
        Write-Host "Profiling Neo4j Q2 ($CaseId) ..."
        $planText = Invoke-Neo4jShell -Cypher $cypher -PlanOnly
        if ($planText -notmatch '(?m)^\|\s+"PROFILE"\s+\|' -or $planText -notmatch 'results consumed after another') {
            throw "Neo4j PROFILE output is incomplete: $planText"
        }
        $report.Add('Status: success')
        $report.Add("Finished_at: $([DateTimeOffset]::Now.ToString('o'))")
        ($report.ToArray() + '' + $planText) | Set-Content -LiteralPath $OutputPath -Encoding UTF8
        return
    }
    $runCount = $WarmupRuns + $MeasuredRuns
    $queryLine = $statement.Trim().TrimEnd(';') + ';'
    $cypher = ($parameters + (@($queryLine) * $runCount)) -join [string][char]10
    Write-Host "Running Q2 ($CaseId) on $ContainerName ..."
    $footer = Invoke-Neo4jShell -Cypher $cypher -TimingOnly
    $runs = [regex]::Matches($footer, '(?m)^(\d+) rows?[ \t]*\r?\nready to start consuming query after (\d+) ms, results consumed after another (\d+) ms')
    if ($runs.Count -ne $runCount) {
        throw "Neo4j completed, but its timing/row summary was not found: $footer"
    }
    $report.Add('Status: success')
    for ($i = 0; $i -lt $runs.Count; $i++) {
        $rows = [long]$runs[$i].Groups[1].Value
        $availableMs = [long]$runs[$i].Groups[2].Value
        $consumedMs = [long]$runs[$i].Groups[3].Value
        $totalMs = $availableMs + $consumedMs
        if ($runCount -eq 1) {
            $report.Add("Result_rows: $rows")
            $report.Add("Result_available_after_ms: $availableMs")
            $report.Add("Result_consumed_after_ms: $consumedMs")
            $report.Add("Query_time_ms: $totalMs")
        }
        else {
            $report.Add("Run: $($i + 1) $totalMs $rows $availableMs $consumedMs")
        }
    }
    $report.Add("Finished_at: $([DateTimeOffset]::Now.ToString('o'))")
    $report | Set-Content -LiteralPath $OutputPath -Encoding UTF8
    Write-Host "Q2: $runCount run(s), last $totalMs ms and $rows rows. Saved to $OutputPath"
}
catch {
    $report.Add('Status: error')
    $report.Add("Error: $($_.Exception.Message)")
    $report.Add("Finished_at: $([DateTimeOffset]::Now.ToString('o'))")
    $report | Set-Content -LiteralPath $OutputPath -Encoding UTF8
    throw
}

