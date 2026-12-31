<#
 Growwex CRM verification (Windows PowerShell). Run from anywhere:
   powershell -ExecutionPolicy Bypass -File scripts\verify_growwex.ps1
 - Uses a SEPARATE virtual environment (.venv-verify) inside the project; never touches global Python.
 - Uses kota_money.settings_test only (throw-away SQLite in %TEMP%; DATABASE_URL is ignored). Nothing is applied to production.
 - Installs ONLY what requirements.txt lists. Writes a full log to verification_logs\.
 - Each check ends as PASS, FAIL or BLOCKED. Nothing is reported as PASS unless the command exited with code 0.
#>
$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$LogDir = Join-Path $Root "verification_logs"; New-Item -ItemType Directory -Force $LogDir | Out-Null
$Log = Join-Path $LogDir "verify-$Stamp.log"
$Results = @()
function Log($m) { $m | Out-File -FilePath $Log -Append -Encoding utf8; Write-Host $m }
function Run-Check($name, $exe, $arguments) {
  Log "`n=== $name ==="; Log "> $exe $arguments"
  $out = & $exe @arguments 2>&1 | Out-String
  $code = $LASTEXITCODE
  Log $out; Log "exit code: $code"
  $script:Results += [pscustomobject]@{ Check = $name; Status = $(if ($code -eq 0) { "PASS" } else { "FAIL" }); ExitCode = $code }
  return $code
}
function Block($name, $why) { Log "`n=== $name ===`nBLOCKED: $why"; $script:Results += [pscustomobject]@{ Check = $name; Status = "BLOCKED"; ExitCode = "" } }

Log "Growwex verification started $Stamp  (root: $Root)"
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { $py = Get-Command py -ErrorAction SilentlyContinue }
if (-not $py) { Block "Python available" "python/py not found on PATH. Install Python 3.11+ from python.org and re-run."; Log ($Results | Format-Table | Out-String); exit 2 }
Run-Check "Python version" $py.Source @("--version") | Out-Null

$Venv = Join-Path $Root ".venv-verify"
if (-not (Test-Path (Join-Path $Venv "Scripts\python.exe"))) { Run-Check "Create venv" $py.Source @("-m","venv",$Venv) | Out-Null }
$VPy = Join-Path $Venv "Scripts\python.exe"
if (-not (Test-Path $VPy)) { Block "Virtual environment" "could not create .venv-verify (see log above)."; Log ($Results | Format-Table | Out-String); exit 2 }

$inst = Run-Check "Install requirements.txt" $VPy @("-m","pip","install","-r","requirements.txt")
if ($inst -ne 0) {
  Log "If this failed on psycopg2-binary, or you are offline, the Django checks below are reported BLOCKED."
  Run-Check "Python static checks (no Django)" $VPy @("scripts\static_checks.py") | Out-Null
  foreach ($n in "manage.py check","Migration consistency","manage.py test","collectstatic dry-run") { Block $n "dependencies not installed" }
} else {
  $env:DJANGO_SETTINGS_MODULE = "kota_money.settings_test"
  Run-Check "Python static checks (no Django)" $VPy @("scripts\static_checks.py") | Out-Null
  Run-Check "manage.py check" $VPy @("manage.py","check","--settings=kota_money.settings_test") | Out-Null
  Run-Check "Migration consistency (makemigrations --check --dry-run)" $VPy @("manage.py","makemigrations","--check","--dry-run","--settings=kota_money.settings_test") | Out-Null
  Run-Check "manage.py test (full suite)" $VPy @("manage.py","test","--settings=kota_money.settings_test") | Out-Null
  Run-Check "collectstatic dry-run" $VPy @("manage.py","collectstatic","--noinput","--dry-run","--settings=kota_money.settings_test") | Out-Null
}
Log "`n=== SUMMARY ==="
Log ($Results | Format-Table -AutoSize | Out-String)
Log "Not covered by this script: real-browser checks (see docs\FINAL_VERIFICATION_GUIDE.md, section 'Manual browser pass')."
Log "Full log: $Log"
if ($Results | Where-Object { $_.Status -eq "FAIL" }) { exit 1 } else { exit 0 }
