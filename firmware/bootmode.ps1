# Tell you which boot mode the chip came up in.
#
# This is the definitive test for "is it in download mode?". It opens the port,
# resets nothing, and prints whatever the chip emits.
#
# IMPORTANT: start this script FIRST, then do the full sequence while it is
# listening:
#     hold BOOT -> tap RST -> release RST -> release BOOT
# Tapping RST on its own always gives 0x13, because GPIO0 is only low during
# the reset itself.
#
#   boot:0x3  (DOWNLOAD_BOOT)  -> in the loader, safe to flash
#   boot:0x13 (SPI_FAST_FLASH) -> running the app, BOOT was not held
#
# Usage:
#   .\bootmode.ps1            # COM7
#   .\bootmode.ps1 -Port COM3

param(
  [string]$Port = "COM7",
  [int]$Seconds = 20
)

$sp = New-Object System.IO.Ports.SerialPort($Port, 115200, "None", 8, "One")
$sp.ReadTimeout = 500
$sp.DtrEnable = $false
$sp.RtsEnable = $false

Write-Host "Listening on $Port for $Seconds s." -ForegroundColor Yellow
Write-Host "Now do the sequence: hold BOOT -> tap RST -> release RST -> release BOOT" -ForegroundColor Yellow

try {
  $sp.Open()
} catch {
  Write-Host "Cannot open ${Port}: $($_.Exception.Message)" -ForegroundColor Red
  Write-Host "Close any serial monitor (PlatformIO monitor, Arduino IDE, PuTTY) and retry."
  exit 1
}

$deadline = (Get-Date).AddSeconds($Seconds)
$buf = ""
$sawBoot = $false

while ((Get-Date) -lt $deadline) {
  try {
    $chunk = $sp.ReadExisting()
    if ($chunk) {
      $buf += $chunk
      if ($buf -match "boot:0x[0-9a-fA-F]+") {
        $sawBoot = $true
        break
      }
      if ($buf.Length -gt 8192) { $buf = $buf.Substring($buf.Length - 4096) }
    }
  } catch { }
  Start-Sleep -Milliseconds 100
}

$sp.Close()

if (-not $sawBoot) {
  Write-Host ""
  Write-Host "No boot line seen. Either nothing reset, or the port is busy." -ForegroundColor Red
  exit 1
}

$line = ($buf -split "`r?`n" | Where-Object { $_ -match "boot:0x" } | Select-Object -First 1)
Write-Host ""
Write-Host $line

if ($line -match "boot:0x3\b") {
  Write-Host "DOWNLOAD MODE - good, run .\flash.ps1 now." -ForegroundColor Green
} else {
  Write-Host "NORMAL BOOT - BOOT/GPIO0 was not low at reset. Redo the button sequence." -ForegroundColor Red
}
