# Windows PowerShell 5.1. Use -Client all -CatchUp for the daily task.
# Manual examples: .\scripts\run_tracker.ps1 -Client riche
#                  .\scripts\run_tracker.ps1 -Client ongyeol -Extra '--limit','3','--no-notify'
param(
    [ValidatePattern('^[a-z0-9_-]+$')][string]$Client = 'all',
    [switch]$CatchUp,
    [string[]]$Extra = @()
)

$ErrorActionPreference = 'Stop'
$Repo = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path "$Repo\unified_rank_tracker\clients.json")) { $Repo = 'C:\work\erum-marketing' }
$EnvFile = 'C:\work\erum-secrets\tracker.env'
$Python = "$Repo\.venv\Scripts\python.exe"
$Logs = "$Repo\logs"
$Progress = "$Repo\rank-progress"
$Client = $Client.ToLowerInvariant()
$Kst = [TimeZoneInfo]::FindSystemTimeZoneById('Korea Standard Time')
function Get-TrackerTime { [TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $Kst) }
$Start = Get-TrackerTime
$Day = $Start.ToString('yyyy-MM-dd')
$Run = "$Day-$($Start.ToString('HHmmss'))-$PID"
$RunLog = "$Logs\${Day}_$Client.log"
$Done = "$Logs\done-$Day-$Client.txt"
$Blocked = "$Progress\blocked-$Day.txt"
$LastQuery = "$Progress\last-worker.txt"

function Write-TrackerLog([string]$Message) {
    Add-Content -LiteralPath $RunLog -Encoding UTF8 -Value "$((Get-TrackerTime).ToString('s')) [runner] $Message"
}

# Pull before loading credentials. A failed pull leaves the working copy in service.
function Update-TrackerInstallation {
    $ErrorActionPreference = 'Continue'
    $env:GIT_TERMINAL_PROMPT = '0'
    $env:GCM_INTERACTIVE = 'never'
    if (Get-Command git.exe -ErrorAction SilentlyContinue) {
        $dirty = & git.exe -C $Repo status --porcelain --untracked-files=no 2>$null
        if (-not $dirty -and $LASTEXITCODE -eq 0) {
            & git.exe -C $Repo -c http.lowSpeedLimit=100 -c http.lowSpeedTime=60 pull --ff-only *> $null
            Write-TrackerLog "git pull --ff-only exit=$LASTEXITCODE"
        } else { Write-TrackerLog 'Local edits or git error, using installed files.' }
    }
    $requirements = "$Repo\unified_rank_tracker\requirements.txt"
    $stamp = "$Repo\.venv\requirements.sha256"
    $hash = (Get-FileHash -LiteralPath $requirements -Algorithm SHA256 -ErrorAction Stop).Hash
    if (-not (Test-Path $stamp) -or (Get-Content -LiteralPath $stamp) -ne $hash) {
        & $Python -m pip install --no-input --disable-pip-version-check -r $requirements *> $null
        if ($LASTEXITCODE -ne 0) { throw 'pip install failed' }
        Set-Content -LiteralPath $stamp -Value $hash
    }
}

# No cmd.exe expansion. Only child processes receive the service account path and bot settings.
function Invoke-TrackerPython([string]$Arguments, [string]$LogFile) {
    $process = New-Object System.Diagnostics.Process
    $info = $process.StartInfo
    $info.FileName = $Python
    $info.Arguments = $Arguments
    $info.WorkingDirectory = $Repo
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardError = $true
    $info.StandardErrorEncoding = [Text.Encoding]::UTF8
    $info.EnvironmentVariables.Remove('GOOGLE_SERVICE_ACCOUNT_JSON')
    foreach ($key in $settings.Keys) { $info.EnvironmentVariables[$key] = $settings[$key] }
    $writer = [IO.StreamWriter]::new($LogFile, $true, [Text.Encoding]::UTF8)
    try {
        $writer.AutoFlush = $true
        [void]$process.Start()
        while ($null -ne ($line = $process.StandardError.ReadLine())) {
            if ($settings.TELEGRAM_BOT_TOKEN) { $line = $line.Replace($settings.TELEGRAM_BOT_TOKEN, '[redacted]') }
            $writer.WriteLine($line)
        }
        $process.WaitForExit()
        return $process.ExitCode
    } finally {
        $writer.Dispose()
        $process.Dispose()
    }
}

if ($CatchUp -and $Start.TimeOfDay -lt [TimeSpan]'09:15:00') { exit 0 }
foreach ($arg in $Extra) {
    if ($arg -cnotmatch '^(--(dry-run|skip-collect|no-notify|no-master|seed-history|force|limit|max-new-posts|replay-only)|[0-9]+)$') {
        throw 'Invalid -Extra argument. The runner controls the date, mode, output and request interval.'
    }
}
$search = $Client -ne 'links' -and '--skip-collect' -notin $Extra -and '--seed-history' -notin $Extra
$live = $search -and '--replay-only' -notin $Extra
$full = $search -and '--dry-run' -notin $Extra -and '--limit' -notin $Extra
New-Item -ItemType Directory -Force -Path $Logs, $Progress | Out-Null

# Shared by scheduled, all-client and individual runs. Windows releases the handle on process exit.
try { $lock = [IO.File]::Open("$Progress\runner.lock", 'OpenOrCreate', 'ReadWrite', 'None') }
catch [IO.IOException] {
    if (($_.Exception.HResult -band 0xffff) -ne 32) { throw }
    Write-Warning 'A tracker run is already active.'
    exit 3
}

try {
    if ($CatchUp -and (Test-Path $Done)) { exit 0 }
    if ($CatchUp -and (Test-Path $Blocked)) { Write-TrackerLog 'Blocked today. No automatic retry.'; exit 2 }
    Write-TrackerLog "Start $Run client=$Client catchup=$CatchUp"
    if (-not ('Erum.Power' -as [type])) {
        Add-Type -Namespace Erum -Name Power -MemberDefinition @'
[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint flags);
'@
    }
    [void][Erum.Power]::SetThreadExecutionState([uint32]'0x80000001')
    if (-not (Test-Path $Python)) { throw 'Missing .venv interpreter' }
    if ($CatchUp) {
        for ($i = 0; $i -lt 36; $i++) {
            try { [void][Net.Dns]::GetHostAddresses('search.naver.com'); break }
            catch { Start-Sleep -Seconds 5 }
        }
        Update-TrackerInstallation
    }
    $settings = @{ PYTHONUTF8 = '1'; PYTHONIOENCODING = 'utf-8' }
    foreach ($line in Get-Content -LiteralPath $EnvFile -Encoding UTF8) {
        if ($line -cmatch '^\s*(GOOGLE_SERVICE_ACCOUNT_FILE|TELEGRAM_BOT_TOKEN|TELEGRAM_CHAT_ID)\s*=\s*(.+?)\s*$') {
            $settings[$Matches[1]] = $Matches[2].Trim('"', "'")
        }
    }
    if (('--no-notify' -notin $Extra -and '--dry-run' -notin $Extra) -and
        (-not $settings.TELEGRAM_BOT_TOKEN -or -not $settings.TELEGRAM_CHAT_ID)) {
        throw 'Missing Telegram settings'
    }
    if ($Client -eq 'links') {
        $status = Invoke-TrackerPython '-m unified_rank_tracker.main --client links' $RunLog
        exit $status
    }
    if (-not $settings.GOOGLE_SERVICE_ACCOUNT_FILE -or -not (Test-Path -LiteralPath $settings.GOOGLE_SERVICE_ACCOUNT_FILE)) {
        throw 'Missing service account key'
    }
    $config = Get-Content -LiteralPath "$Repo\unified_rank_tracker\clients.json" -Raw -Encoding UTF8 | ConvertFrom-Json
    $clients = @($config.clients | Where-Object { $Client -eq 'all' -or $_.key -eq $Client })
    if (-not $clients.Count) { throw 'Unknown client' }
    $results = @()
    $stopReason = ''
    $status = 0
    foreach ($item in $clients) {
        $key = $item.key
        if ($key -cnotmatch '^[a-z0-9_-]+$') { throw 'Invalid client key' }
        if ($live -and -not $stopReason -and (Test-Path $LastQuery)) {
            $elapsed = ([DateTime]::UtcNow - (Get-Item -LiteralPath $LastQuery).LastWriteTimeUtc).TotalSeconds
            $delay = (Get-Random -Minimum 50 -Maximum 66) - [Math]::Max(0.0, $elapsed)
            if ($delay -gt 0) { Start-Sleep -Seconds ([Math]::Ceiling($delay)) }
        }
        if ((Get-TrackerTime).Date -ne $Start.Date) { $stopReason = '기준일 종료' }
        if ($stopReason) {
            $results += @{ client = $item.name; sheet_id = $item.sheet_id; error = "$stopReason - 미실행" }
            $status = 1
            continue
        }
        $summary = "logs/$Run-$key.json"
        $arguments = "-u -m unified_rank_tracker.main --client $key --date $Day --only-errors --published-only --live-today --backend google " +
            "--delay-min 50 --delay-max 65 --progress-dir rank-progress --no-notify --summary-out $summary " +
            ($Extra -join ' ')
        Write-TrackerLog "Start $key"
        try {
            $code = Invoke-TrackerPython $arguments "$Logs\${Day}_$key.log"
            $row = Get-Content -LiteralPath "$Repo\$summary" -Raw -Encoding UTF8 | ConvertFrom-Json
            if (@($row).Count -ne 1 -or $row.sheet_id -ne $item.sheet_id) { throw 'Invalid summary' }
            $row = @($row)[0]
            if ($row.blocked) {
                $stopReason = '네이버 검색 차단'
                Set-Content -LiteralPath $Blocked -Value $Run
            }
            if ($code -ne 0 -or $row.error -or $row.blocked -or ($full -and $row.complete -ne $true)) {
                $status = 1
                if (-not $row.error) {
                    $row | Add-Member -Force NoteProperty error "수집 미완료 (노출 $($row.ranked), 미노출 $($row.미노출), 오류 $($row.오류), 미수집 $($row.pending))"
                }
            }
            $results += $row
            Write-TrackerLog "End $key exit=$code complete=$($row.complete) blocked=$($row.blocked)"
        } catch {
            $status = 1
            Write-TrackerLog "Failure $key $($_.Exception.GetType().Name)"
            $results += @{ client = $item.name; sheet_id = $item.sheet_id; error = '실행 또는 결과 파일 오류' }
        } finally {
            if ($live) { Set-Content -LiteralPath $LastQuery -Value $Run }
        }
    }
    $report = "logs/$Run-$Client-report.json"
    ConvertTo-Json -InputObject $results -Depth 12 | Set-Content -LiteralPath "$Repo\$report" -Encoding UTF8
    if ($search -and '--dry-run' -notin $Extra -and '--no-notify' -notin $Extra) {
        $send = "import json,sys,datetime; from unified_rank_tracker.notify import run_finished; " +
            "rows=json.load(open(sys.argv[1],encoding='utf-8-sig')); " +
            "sys.exit(0 if run_finished(rows,datetime.date.fromisoformat(sys.argv[2])) else 1)"
        $sent = Invoke-TrackerPython "-c `"$send`" $report $Day" $RunLog
        Write-TrackerLog "Telegram sent=$($sent -eq 0)"
        if ($sent -ne 0) { $status = 1 }
    }
    if ($status -eq 0 -and $full -and $live -and '--no-notify' -notin $Extra) {
        Set-Content -LiteralPath $Done -Value $Run
    }
    Write-TrackerLog "End $Run exit=$status report=$report"
    exit $status
} catch {
    Write-TrackerLog "Runner error at line $($_.InvocationInfo.ScriptLineNumber): $($_.Exception.GetType().Name)"
    exit 1
} finally {
    if ('Erum.Power' -as [type]) { [void][Erum.Power]::SetThreadExecutionState([uint32]'0x80000000') }
    $lock.Dispose()
}
