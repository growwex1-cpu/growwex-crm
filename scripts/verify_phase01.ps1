<#
.SYNOPSIS
  Growwex Phase 01 verification runbook for Windows PowerShell 5.1+ / PowerShell 7.
.DESCRIPTION
  Run from anywhere; it moves to the project root (parent of /scripts). It never touches the production database:
  DATABASE_URL is cleared for this process only, and the run aborts unless the test settings use SQLite
  (override with -AllowNonSqlite only if you have inspected kota_money\settings_test.py yourself).
  An existing .venv is reused when Django imports in it; otherwise a separate .venv-verify is created.
  Existing environments are never deleted or overwritten. Exit code 0 only if every required step passes.
  Logs: verification_logs\*.log  Summary: verification_logs\SUMMARY.txt
  NOTE: this script was written without access to Windows or PowerShell and has NOT been executed by its author.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\verify_phase01.ps1
#>
param([switch]$AllowNonSqlite)

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$LogDir = Join-Path $Root 'verification_logs'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$Settings = '--settings=kota_money.settings_test'
$Results = New-Object System.Collections.ArrayList

function Add-Result($Name, $Status, $Detail) {
    [void]$Results.Add([pscustomobject]@{ Step = $Name; Status = $Status; Detail = $Detail })
    $color = if ($Status -eq 'PASS') { 'Green' } elseif ($Status -eq 'FAIL') { 'Red' } else { 'Yellow' }
    Write-Host ("[{0}] {1} {2}" -f $Status, $Name, $Detail) -ForegroundColor $color
}

function Invoke-Native([string]$Exe, [string[]]$CmdArgs, [string]$LogName) {
    $log = Join-Path $LogDir "$LogName.log"
    $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    & $Exe @CmdArgs 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $log
    $code = $LASTEXITCODE
    $ErrorActionPreference = $prev
    return $code
}

# ---- 1. Environment (informational) ----
Write-Host '== Environment ==' -ForegroundColor Cyan
Write-Host ("Windows : " + [System.Environment]::OSVersion.VersionString)
Write-Host ("Project : " + $Root)
if (-not (Test-Path (Join-Path $Root 'manage.py'))) { Add-Result 'project-root' 'FAIL' 'manage.py not found'; exit 1 }

# ---- 2. Pick a Python environment without overwriting anything ----
$py = $null
$existing = Join-Path $Root '.venv\Scripts\python.exe'
if (Test-Path $existing) {
    & $existing -c "import django" 2>$null
    if ($LASTEXITCODE -eq 0) { $py = $existing; Write-Host 'Reusing existing .venv (Django imports).' }
    else { Write-Host '.venv exists but Django does not import; leaving it untouched and using .venv-verify.' }
}
if (-not $py) {
    $venv = Join-Path $Root '.venv-verify'
    if (-not (Test-Path (Join-Path $venv 'Scripts\python.exe'))) {
        $sys = (Get-Command python -ErrorAction SilentlyContinue)
        if (-not $sys) { Add-Result 'python' 'FAIL' 'python not on PATH'; exit 1 }
        & python -m venv $venv
        if ($LASTEXITCODE -ne 0) { Add-Result 'create-venv' 'FAIL' 'python -m venv failed'; exit 1 }
    }
    $py = Join-Path $venv 'Scripts\python.exe'
}
Write-Host ("Python  : " + (& $py --version 2>&1))
& $py -c "import django" 2>$null
if ($LASTEXITCODE -ne 0) {
    $c = Invoke-Native $py @('-m','pip','install','-r','requirements.txt') 'pip-install'
    if ($c -ne 0) { Add-Result 'pip install -r requirements.txt' 'FAIL' "exit $c (see verification_logs\pip-install.log)"; exit 1 }
    Add-Result 'pip install -r requirements.txt' 'PASS' ''
} else { Add-Result 'dependencies' 'PASS' 'already installed, not reinstalled' }
Write-Host ("Django  : " + (& $py -c "import django;print(django.get_version())" 2>&1))

# ---- 3. Database safety gate ----
$env:DATABASE_URL = $null          # this process only; the machine/user setting is not changed
Remove-Item Env:\DATABASE_URL -ErrorAction SilentlyContinue
$engine = (& $py -c "import os;os.environ['DJANGO_SETTINGS_MODULE']='kota_money.settings_test';import django;django.setup();from django.conf import settings;print(settings.DATABASES['default']['ENGINE'])" 2>&1 | Select-Object -Last 1)
Write-Host ("Test DB engine: " + $engine)
if ($engine -notmatch 'sqlite' -and -not $AllowNonSqlite) {
    Add-Result 'db-safety' 'FAIL' "test settings use '$engine', not SQLite. Inspect kota_money\settings_test.py, then rerun with -AllowNonSqlite if safe."
    exit 1
}
Add-Result 'db-safety' 'PASS' "engine=$engine, DATABASE_URL cleared for this run"

# ---- 4. Django commands ----
$steps = @(
  @{ N='check';                 A=@('manage.py','check',$Settings) },
  @{ N='makemigrations-check';  A=@('manage.py','makemigrations','--check','--dry-run',$Settings) },
  @{ N='migrate-plan';          A=@('manage.py','migrate','--plan',$Settings) },
  @{ N='sqlmigrate-0027';       A=@('manage.py','sqlmigrate','crm','0027',$Settings) },
  @{ N='test-engage';           A=@('manage.py','test','engage','-v','2',$Settings) },
  @{ N='test-full';             A=@('manage.py','test',$Settings) }
)
foreach ($s in $steps) {
    $c = Invoke-Native $py $s.A $s.N
    if ($c -eq 0) { Add-Result $s.N 'PASS' '' } else { Add-Result $s.N 'FAIL' "exit $c (verification_logs\$($s.N).log)" }
}

# ---- 5. Summary ----
$failed = @($Results | Where-Object { $_.Status -eq 'FAIL' }).Count
$Results | Format-Table -AutoSize | Out-String | Set-Content (Join-Path $LogDir 'SUMMARY.txt')
Write-Host ''; Write-Host ("RESULT: " + $(if ($failed -eq 0) { 'ALL REQUIRED STEPS PASSED' } else { "$failed STEP(S) FAILED" })) -ForegroundColor $(if ($failed -eq 0) { 'Green' } else { 'Red' })
Write-Host 'Browser QA and MCP checks are NOT part of this script and remain separate manual steps.'
if ($failed -gt 0) { exit 1 } else { exit 0 }
