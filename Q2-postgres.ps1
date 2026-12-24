#requires -Version 5.1
<#
Run Q2 once against the current PostgreSQL container.
Read parameters from cases.json and save psql's query timing to a text file.
#>
[CmdletBinding()]
param(
    [string]$ContainerName = 'aml-postgres-demo-postgres-1',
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
    $name = if ($Plan) { 'Q2-explain.txt' } else { 'Q2-time.txt' }
    $OutputPath = Join-Path $projectRoot "results\postgres-powershell\$name"
}

function ConvertTo-SqlString {
    param([string]$Value)
    return "E'" + $Value.Replace('\', '\\').Replace("'", "''").Replace([string][char]13, '\r').Replace([string][char]10, '\n') + "'"
}

function Invoke-PostgresPsql {
    param(
        [string]$Sql,
        [switch]$Measure,
        [int]$Repeat = 1
    )

    $lf = [string][char]10
    $sqlInput = 'BEGIN READ ONLY;' + $lf
    if ($Measure) {
        # Discard result text after libpq receives it; preserve timing and row count.
        $sqlInput += '\o /dev/null' + $lf + '\timing on' + $lf
    }
    $sqlInput += $Sql.Trim().TrimEnd(';') + ';' + $lf
    if ($Measure) {
        $sqlInput += '\timing off' + $lf + '\o' + $lf + '\echo __RESULT_ROWS__ :ROW_COUNT' + $lf
    }
    $sqlInput += 'COMMIT;' + $lf
    $sqlInput *= $Repeat

    $previousEncoding = $OutputEncoding
    try {
        $OutputEncoding = New-Object System.Text.UTF8Encoding($false)
        # Use the container's local socket; no host-side password is required.
        $lines = @($sqlInput | & docker exec -i -e PGCLIENTENCODING=UTF8 -e LC_ALL=C $ContainerName psql -X -w -q -A -t -U aml -d aml -v ON_ERROR_STOP=1 -P pager=off 2>&1)
        $code = $LASTEXITCODE
    }
    finally {
        $OutputEncoding = $previousEncoding
    }
    $text = ($lines | ForEach-Object { [string]$_ }) -join [string][char]10
    if ($code -ne 0) {
        throw "PostgreSQL command failed (exit $code): $text"
    }
    return $text
}

$OutputPath = [System.IO.Path]::GetFullPath($OutputPath)
[System.IO.Directory]::CreateDirectory([System.IO.Path]::GetDirectoryName($OutputPath)) | Out-Null
$report = New-Object 'System.Collections.Generic.List[string]'
$report.Add('Query: Q2')
$report.Add("Case: $CaseId")
$report.Add("Container: $ContainerName")
$report.Add('Database: aml')
$report.Add("Started_at: $([DateTimeOffset]::Now.ToString('o'))")
if ($Plan) {
    $report.Add('Mode: EXPLAIN (ANALYZE, BUFFERS)')
}
else {
    $report.Add("Measured_runs: $MeasuredRuns")
    $report.Add("Warmup_runs: $WarmupRuns")
    $report.Add('Timing_source: psql \timing for the original SELECT and complete result transfer.')
    $report.Add('Timing_scope: excludes Docker/CLI startup, transaction setup and Q2 seed lookup.')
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
    $statement = Get-Content -LiteralPath (Join-Path $projectRoot 'queries\Q2.sql') -Raw -Encoding UTF8
    $statement = $statement.Replace('%(t0)s', ((ConvertTo-SqlString $case.t0) + '::timestamp'))
    $statement = $statement.Replace('%(t1)s', ((ConvertTo-SqlString $case.t1) + '::timestamp'))
    if ($case.k -isnot [int] -or $case.k -lt 1 -or $case.k -gt $config.max_k -or $case.seed.Count -ne 2) {
        throw 'Q2 requires integer k within max_k and seed [bank_id, account_id].'
    }
    $bank = ConvertTo-SqlString ([string]$case.seed[0])
    $account = ConvertTo-SqlString ([string]$case.seed[1])
    # Resolve bank/account IDs before timing the original recursive query.
    $lookup = 'SELECT acc_key FROM accounts WHERE bank_id = ' + $bank + ' AND account_id = ' + $account + ';'
    $seedOutput = Invoke-PostgresPsql -Sql $lookup
    $seedRows = [regex]::Matches($seedOutput, '(?m)^\s*(-?\d+)\s*$')
    if ($seedRows.Count -ne 1) {
        throw "Expected one seed account; PostgreSQL returned: $seedOutput"
    }
    $seedKey = [long]::Parse($seedRows[0].Groups[1].Value, [Globalization.CultureInfo]::InvariantCulture)
    $report.Add("Resolved_seed_acc_key: $seedKey")
    $statement = $statement.Replace('%(seed)s', $seedKey.ToString([Globalization.CultureInfo]::InvariantCulture))
    $statement = $statement.Replace('%(k)s', [string]$case.k)
    if ($statement -match '%\([a-z_]+\)s') {
        throw 'The query still contains an unresolved SQL parameter.'
    }
    if ($Plan) {
        Write-Host "Explaining PostgreSQL Q2 ($CaseId) ..."
        $planText = Invoke-PostgresPsql -Sql ('EXPLAIN (ANALYZE, BUFFERS) ' + $statement)
        if ($planText -notmatch '(?m)^Execution Time:' -or $planText -notmatch 'Buffers:') {
            throw "PostgreSQL EXPLAIN output is incomplete: $planText"
        }
        $report.Add('Status: success')
        $report.Add("Finished_at: $([DateTimeOffset]::Now.ToString('o'))")
        ($report.ToArray() + '' + $planText) | Set-Content -LiteralPath $OutputPath -Encoding UTF8
        return
    }
    Write-Host "Running PostgreSQL Q2 ($CaseId) on $ContainerName ..."
    $runCount = $WarmupRuns + $MeasuredRuns
    $footer = Invoke-PostgresPsql -Sql $statement -Measure -Repeat $runCount
    $runs = [regex]::Matches($footer, '(?m)^Time:\s+(\d+(?:\.\d+)?)\s+ms[^\r\n]*\r?\n__RESULT_ROWS__\s+(\d+)[ \t]*$')
    if ($runs.Count -ne $runCount) {
        throw "PostgreSQL completed, but its timing/row summary was not found: $footer"
    }
    $report.Add('Status: success')
    for ($i = 0; $i -lt $runs.Count; $i++) {
        $totalText = $runs[$i].Groups[1].Value
        $rows = [long]$runs[$i].Groups[2].Value
        if ($runCount -eq 1) {
            $report.Add("Result_rows: $rows")
            $report.Add("Query_time_ms: $totalText")
        }
        else {
            $report.Add("Run: $($i + 1) $totalText $rows")
        }
    }
    $report.Add("Finished_at: $([DateTimeOffset]::Now.ToString('o'))")
    $report | Set-Content -LiteralPath $OutputPath -Encoding UTF8
    Write-Host "PostgreSQL Q2: $runCount run(s), last $totalText ms and $rows rows. Saved to $OutputPath"
}
catch {
    $report.Add('Status: error')
    $report.Add("Error: $($_.Exception.Message)")
    $report.Add("Finished_at: $([DateTimeOffset]::Now.ToString('o'))")
    $report | Set-Content -LiteralPath $OutputPath -Encoding UTF8
    throw
}

