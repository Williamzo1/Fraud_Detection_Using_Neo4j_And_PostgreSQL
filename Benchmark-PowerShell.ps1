#requires -Version 5.1
[CmdletBinding()]
param(
    [string]$OutputDirectory,
    [string]$CasesPath,
    [string]$PostgresContainer = 'aml-postgres-demo-postgres-1',
    [string]$Neo4jContainer = 'aml-neo4j-demo-neo4j-1'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$culture = [Globalization.CultureInfo]::InvariantCulture
$warmups = 2
$measurements = 5
$runsPerCase = $warmups + $measurements
$systems = [ordered]@{ postgres = $PostgresContainer; neo4j = $Neo4jContainer }

if (-not $CasesPath) { $CasesPath = Join-Path $root 'cases.json' }
$config = Get-Content -LiteralPath $CasesPath -Raw -Encoding UTF8 | ConvertFrom-Json
$cases = @($config.cases)
if (-not $cases.Count -or @($cases.case_id | Sort-Object -Unique).Count -ne $cases.Count) {
    throw 'Expected at least one case and distinct case IDs.'
}
foreach ($case in $cases) {
    if ($case.case_id -notmatch '^[a-zA-Z0-9][a-zA-Z0-9_-]*$' -or $case.query_id -notin @('Q1', 'Q2', 'Q3')) {
        throw "Invalid benchmark case: $($case.case_id)"
    }
}
if (-not $OutputDirectory) {
    $OutputDirectory = Join-Path $root ('results\powershell-benchmark-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
}
$output = [IO.Path]::GetFullPath($OutputDirectory)
New-Item -ItemType Directory -Path $output -ErrorAction Stop | Out-Null
$caseReports = Join-Path $output 'case-reports'
New-Item -ItemType Directory -Path $caseReports | Out-Null
Copy-Item -LiteralPath $CasesPath -Destination (Join-Path $output 'cases.json')
# Use the same case snapshot throughout the benchmark.
$CasesPath = Join-Path $output 'cases.json'
$runsPath = Join-Path $output 'runs.jsonl'
$summaryPath = Join-Path $output 'summary.txt'
$started = [DateTimeOffset]::Now
$runs = New-Object 'System.Collections.Generic.List[object]'
$errorsByCase = @{}

function Get-Percentile([double[]]$sorted, [double]$percentile) {
    $position = ($sorted.Count - 1) * $percentile
    $lower = [int][math]::Floor($position)
    $upper = [int][math]::Ceiling($position)
    return $sorted[$lower] + ($sorted[$upper] - $sorted[$lower]) * ($position - $lower)
}

function Format-Milliseconds([double]$value) {
    return $value.ToString('0.000', $culture)
}

function Write-Summary([string]$status) {
    $summary = New-Object 'System.Collections.Generic.List[string]'
    $summary.Add('PostgreSQL and Neo4j | PowerShell benchmark')
    $summary.Add("Status: $status")
    $summary.Add("Started_at: $($started.ToString('o'))")
    $summary.Add("Updated_at: $([DateTimeOffset]::Now.ToString('o'))")
    $summary.Add("Cases: $($cases.Count) | Engines: $($systems.Count) | Warm-ups per case/engine: $warmups | Measurements per case/engine: $measurements")
    $summary.Add("Recorded runs: $($runs.Count)/$($cases.Count * $systems.Count * $runsPerCase) | Failed case/engine batches: $($errorsByCase.Count)")
    $summary.Add("Containers: PostgreSQL=$PostgresContainer; Neo4j=$Neo4jContainer")
    $summary.Add('Order: PostgreSQL then Neo4j, cases in cases.json order, all seven queries in one CLI session per case and engine.')
    $summary.Add('Timing: PostgreSQL uses psql \timing. Neo4j uses available_ms + consumed_ms from cypher-shell.')
    $summary.Add('The CLI timing methods differ. Ratios describe these recorded measurements.')
    $summary.Add('Statistics use measured runs only. Percentiles use linear interpolation at (n-1)*p. SD is sample standard deviation.')
    $summary.Add('Rows lists distinct row counts from the measured runs. Cross-engine row-count equality alone does not verify result IDs.')
    $summary.Add('')
    $summary.Add('engine | query | case | n | rows | min_ms | median_p50_ms | mean_ms | p95_ms | max_ms | sd_ms | iqr_ms')
    $stats = @{}
    foreach ($system in $systems.Keys) {
        foreach ($case in $cases) {
            $key = "$system/$($case.case_id)"
            $group = @($runs | Where-Object { $_.engine -eq $system -and $_.case -eq $case.case_id -and $_.phase -eq 'measure' })
            if ($group.Count -eq 0) {
                if ($errorsByCase.ContainsKey($key)) {
                    $summary.Add("$system | $($case.query_id) | $($case.case_id) | ERROR | $($errorsByCase[$key])")
                }
                continue
            }
            [double[]]$values = @($group | ForEach-Object { $_.time_ms } | Sort-Object)
            $rowCounts = @($group | ForEach-Object { $_.rows } | Sort-Object -Unique) -join ','
            $mean = ($values | Measure-Object -Average).Average
            $median = Get-Percentile $values 0.5
            $p95 = Get-Percentile $values 0.95
            $iqr = (Get-Percentile $values 0.75) - (Get-Percentile $values 0.25)
            $varianceSum = 0.0
            foreach ($value in $values) { $varianceSum += [math]::Pow($value - $mean, 2) }
            $sd = [math]::Sqrt($varianceSum / ($values.Count - 1))
            $stats[$key] = @{ Median = $median; Rows = $rowCounts }
            $numbers = @($values[0], $median, $mean, $p95, $values[-1], $sd, $iqr)
            $formatted = ($numbers | ForEach-Object { Format-Milliseconds $_ }) -join ' | '
            $summary.Add("$system | $($case.query_id) | $($case.case_id) | $($values.Count) | $rowCounts | $formatted")
        }
    }
    $summary.Add('')
    $summary.Add('query | case | PostgreSQL median_ms | Neo4j median_ms | PostgreSQL/Neo4j median ratio | row counts')
    foreach ($case in $cases) {
        $pg = $stats["postgres/$($case.case_id)"]
        $neo = $stats["neo4j/$($case.case_id)"]
        if ($null -eq $pg -or $null -eq $neo) { continue }
        $ratio = if ($neo.Median -gt 0) { Format-Milliseconds ($pg.Median / $neo.Median) } else { 'N/A' }
        $agreement = if ($pg.Rows -eq $neo.Rows -and $pg.Rows -notmatch ',') { 'match' } else { "check (PG=$($pg.Rows), Neo4j=$($neo.Rows))" }
        $summary.Add("$($case.query_id) | $($case.case_id) | $(Format-Milliseconds $pg.Median) | $(Format-Milliseconds $neo.Median) | $ratio | $agreement")
    }
    $summary.Add('')
    $summary.Add('runs.jsonl contains every warm-up and measured run. case-reports contains the original PowerShell text reports.')
    $summary | Set-Content -LiteralPath $summaryPath -Encoding UTF8
}

Write-Host "Benchmark output: $output"
Write-Summary 'running'
foreach ($system in $systems.Keys) {
    foreach ($case in $cases) {
        $scriptSuffix = if ($system -eq 'postgres') { '-postgres' } else { '' }
        $script = Join-Path $root ($case.query_id + $scriptSuffix + '.ps1')
        $reportPath = Join-Path $caseReports "$system-$($case.case_id).txt"
        $batchKey = "$system/$($case.case_id)"
        try {
            & $script -ContainerName $systems[$system] -CaseId $case.case_id -CasesPath $CasesPath -OutputPath $reportPath -WarmupRuns $warmups -MeasuredRuns $measurements
            $report = Get-Content -LiteralPath $reportPath -Raw -Encoding UTF8
            $entries = [regex]::Matches($report, '(?m)^Run: (\d+) (\d+(?:\.\d+)?) (\d+)(?: (\d+) (\d+))?\r?$')
            if ($entries.Count -ne $runsPerCase) { throw "Expected $runsPerCase result lines in $reportPath." }
            for ($i = 0; $i -lt $entries.Count; $i++) {
                $entry = $entries[$i].Groups
                if ([int]$entry[1].Value -ne ($i + 1)) { throw "Invalid run sequence in $reportPath." }
            }
            for ($i = 0; $i -lt $entries.Count; $i++) {
                $entry = $entries[$i].Groups
                $phase = if ($i -lt $warmups) { 'warmup' } else { 'measure' }
                $iteration = if ($phase -eq 'warmup') { $i + 1 } else { $i - $warmups + 1 }
                $record = [ordered]@{
                    engine = $system
                    query = $case.query_id
                    case = $case.case_id
                    phase = $phase
                    iteration = $iteration
                    time_ms = [decimal]::Parse($entry[2].Value, $culture)
                    rows = [long]$entry[3].Value
                }
                if ($system -eq 'neo4j') {
                    $record['available_ms'] = [long]$entry[4].Value
                    $record['consumed_ms'] = [long]$entry[5].Value
                }
                $runs.Add([pscustomobject]$record)
                $record | ConvertTo-Json -Compress | Add-Content -LiteralPath $runsPath -Encoding ASCII
            }
            Write-Host "Progress: $($runs.Count)/$($cases.Count * $systems.Count * $runsPerCase) recorded runs."
        }
        catch {
            $errorsByCase[$batchKey] = $_.Exception.Message
            Write-Warning "$batchKey failed: $($_.Exception.Message)"
        }
        Write-Summary 'running'
    }
}
if ($errorsByCase.Count -gt 0) {
    Write-Summary 'incomplete'
    throw "Benchmark completed with $($errorsByCase.Count) failed case/engine batches. See $summaryPath."
}
Write-Summary 'complete'
Write-Host "Summary saved to $summaryPath"
