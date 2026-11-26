# Flash the CYD. Hold BOOT, this script resets the chip for you.
#
# What we learned about this board the hard way:
#
#   RTS -> EN      IS wired   (esptool can reset the chip)
#   DTR -> GPIO0   NOT wired  (esptool cannot select download mode)
#
# So the two halves have to come from different places: esptool supplies the
# reset pulse, you supply GPIO0 by holding BOOT. That means using esptool's
# NORMAL reset (--before=default_reset), not --before=no_reset.
#
# Do NOT use --before=no_reset here: pyserial asserts RTS when it opens the
# port, which pulls EN low and holds the chip in reset. esptool then never
# releases it, and you get "No serial data received".
#
# Also do NOT use `pio run -t upload`: PlatformIO appends its own
# `--before default_reset` after any flag you set, so upload_flags cannot
# override it. That is why it kept reporting "Wrong boot mode (0x13)".
#
# Usage:
#   .\flash.ps1                 # COM7, 460800 baud, 3 attempts
#   .\flash.ps1 -Port COM3
#   .\flash.ps1 -Baud 115200    # if 460800 is unreliable
#   .\flash.ps1 -Attempts 5

param(
  [string]$Port = "COM7",
  [int]$Baud = 460800,
  [int]$Attempts = 3,
  [int]$Countdown = 10
)

$ErrorActionPreference = "Stop"
$here  = Split-Path -Parent $MyInvocation.MyCommand.Path

# COM numbers move around when Windows re-enumerates the CH340. If the requested
# port is not a real serial port, fall back to whatever port the CH340 got.
if (-not ([System.IO.Ports.SerialPort]::GetPortNames() -contains $Port)) {
  $ch = Get-CimInstance Win32_PnPEntity -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match 'CH340.*\((COM\d+)\)' } | Select-Object -First 1
  if ($ch -and $ch.Name -match '\((COM\d+)\)') {
    Write-Host "  COM port $Port not found - using CH340 on $($Matches[1])" -ForegroundColor Yellow
    $Port = $Matches[1]
  }
}

$build = Join-Path $here ".pio\build\cyd"
$esp   = Join-Path $env:USERPROFILE ".platformio\packages\tool-esptoolpy\esptool.py"
$app0  = Join-Path $env:USERPROFILE ".platformio\packages\framework-arduinoespressif32\tools\partitions\boot_app0.bin"
$workspace = Split-Path -Parent $here
$venvPython = Join-Path $workspace ".venv\Scripts\python.exe"
$python = if (Test-Path $venvPython) { $venvPython } elseif (Get-Command python -ErrorAction SilentlyContinue) { (Get-Command python).Source } else { throw "Python was not found." }

& $python -c "import serial" 2>$null
if ($LASTEXITCODE -ne 0) {
  throw "pyserial is missing for $python. Run: & '$python' -m pip install pyserial"
}

foreach ($f in @("$build\bootloader.bin", "$build\partitions.bin", "$build\firmware.bin", $esp, $app0)) {
  if (-not (Test-Path $f)) { throw "Missing: $f`nRun 'python -m platformio build' first." }
}

Write-Host ""
Write-Host "  ============================================" -ForegroundColor Cyan
Write-Host "   HOLD THE BOOT BUTTON DOWN AND KEEP HOLDING" -ForegroundColor Cyan
Write-Host "  ============================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "  Do not tap RST. Do not let go of BOOT." -ForegroundColor Yellow
Write-Host "  Release BOOT only after you see 'Chip is ESP32'." -ForegroundColor Yellow
Write-Host ""

for ($n = $Countdown; $n -gt 0; $n--) {
  Write-Host "`r  connecting in $n s... " -NoNewline
  Start-Sleep -Seconds 1
}
Write-Host "`r  connecting now...        "

$ok = $false
for ($i = 1; $i -le $Attempts; $i++) {
  Write-Host ""
  Write-Host "--- attempt $i of $Attempts (keep holding BOOT) ---" -ForegroundColor DarkGray

  & $python $esp --chip esp32 --port $Port --baud $Baud `
    write_flash -z --flash_mode dio --flash_freq 40m --flash_size 4MB `
    0x1000 "$build\bootloader.bin" `
    0x8000 "$build\partitions.bin" `
    0xe000 "$app0" `
    0x10000 "$build\firmware.bin"

  if ($LASTEXITCODE -eq 0) { $ok = $true; break }

  Write-Host ""
  Write-Host "Failed. Keep holding BOOT - retrying in 5 s." -ForegroundColor Yellow
  Start-Sleep -Seconds 5
}

if ($ok) {
  Write-Host ""
  Write-Host "Flashed OK. You can release BOOT now." -ForegroundColor Green
  Write-Host "esptool hard-resets afterwards, so the app starts on its own." -ForegroundColor Green
} else {
  Write-Host ""
  Write-Host "All attempts failed." -ForegroundColor Red
  Write-Host "If BOOT is being held properly, the switch may be dead:" -ForegroundColor Red
  Write-Host "  short GPIO0 to GND with a jumper, run this again, remove the short." -ForegroundColor Red
  exit 1
}
