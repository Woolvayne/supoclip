@echo off
setlocal EnableExtensions
title SupoClip - Groq-Key hinterlegen
color 0F

REM ---------------------------------------------------------------------------
REM  Hinterlegt den Groq-Key dauerhaft auf dieser Maschine.
REM
REM  Der Key landet in /var/lib/supoclip/groq.key (WSL, chmod 600, root) und
REM  liegt damit AUSSERHALB des Git-Checkouts: kein Update ueberschreibt ihn,
REM  nichts davon landet in GitHub, und das Backend liest ihn bei jedem Task neu
REM  - ein Neustart ist nicht noetig.
REM
REM  Kein Key steht in dieser Datei. Er kommt aus der Zwischenablage (vorher
REM  kopieren) oder wird auf Nachfrage eingetippt.
REM ---------------------------------------------------------------------------

net session >nul 2>&1
if errorlevel 1 (
  echo Adminrechte werden angefordert ...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs" >nul 2>&1
  exit /b
)

set "RAW=%TEMP%\supoclip_groq_key.ps1.raw"
set "PS1=%TEMP%\supoclip_groq_key.ps1"
findstr /b /c:"rem PS " "%~f0" > "%RAW%" 2>nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "$l = Get-Content -LiteralPath '%RAW%'; $o = foreach ($x in $l) { if ($x.Length -gt 7) { $x.Substring(7) } else { '' } }; Set-Content -LiteralPath '%PS1%' -Value $o -Encoding UTF8" >nul 2>&1
del "%RAW%" >nul 2>&1

powershell -NoProfile -ExecutionPolicy Bypass -File "%PS1%"
set "RC=%ERRORLEVEL%"
del "%PS1%" >nul 2>&1

echo.
if not "%RC%"=="0" (
  echo   Der Key wurde NICHT gespeichert. Grund siehe oben.
) else (
  echo   Fertig. Der Key bleibt bei jedem Update erhalten.
)
echo.
pause
exit /b %RC%

rem PS $ErrorActionPreference = 'Stop'
rem PS function Write-Ok($text)   { Write-Host "   [OK]    $text" -ForegroundColor Green }
rem PS function Write-Bad($text)  { Write-Host "   [FEHLER] $text" -ForegroundColor Red }
rem PS function Write-Note($text) { Write-Host "   [HINWEIS] $text" -ForegroundColor Yellow }
rem PS Write-Host ""
rem PS Write-Host "  SupoClip - Groq-Key hinterlegen" -ForegroundColor Cyan
rem PS Write-Host "  ==============================" -ForegroundColor Cyan
rem PS Write-Host ""
rem PS $key = ''
rem PS try { $key = ([string](Get-Clipboard -Raw)).Trim() } catch { $key = '' }
rem PS if ($key -match 'gsk_[A-Za-z0-9_\-]{20,}') {
rem PS   $key = [regex]::Match($key, 'gsk_[A-Za-z0-9_\-]{20,}').Value
rem PS   Write-Host "   Key aus der Zwischenablage uebernommen ($($key.Length) Zeichen, endet auf ...$($key.Substring($key.Length - 4)))."
rem PS } else {
rem PS   Write-Host "   In der Zwischenablage liegt kein Groq-Key (beginnt mit gsk_)."
rem PS   Write-Host "   Key von https://console.groq.com/keys hier einfuegen und Enter druecken:"
rem PS   Write-Host "   (die Eingabe ist sichtbar - danach das Fenster schliessen)"
rem PS   $key = ([string](Read-Host "   Groq-Key")).Trim()
rem PS }
rem PS if ($key -notmatch '^gsk_[A-Za-z0-9_\-]{20,}$') {
rem PS   Write-Bad "Das ist kein gueltiger Groq-Key. Er beginnt mit gsk_ und ist mindestens 25 Zeichen lang."
rem PS   exit 2
rem PS }
rem PS
rem PS $raw = @()
rem PS try { $raw = @(& wsl.exe -l -q) } catch { $raw = @() }
rem PS $distros = @()
rem PS foreach ($line in $raw) {
rem PS   $name = (([string]$line) -replace "`0", '').Trim()
rem PS   if ($name) { $distros += $name }
rem PS }
rem PS if ($distros.Count -eq 0) {
rem PS   Write-Bad "Keine WSL-Distribution gefunden. Ist SupoClip installiert?"
rem PS   exit 3
rem PS }
rem PS $distro = $null
rem PS foreach ($d in $distros) {
rem PS   & wsl.exe -d $d -u root -- test -f /opt/supoclip/run_supervisor.sh 2>$null
rem PS   if ($LASTEXITCODE -eq 0) { $distro = $d; break }
rem PS }
rem PS if (-not $distro) {
rem PS   foreach ($d in $distros) {
rem PS     & wsl.exe -d $d -u root -- test -d /opt/supoclip 2>$null
rem PS     if ($LASTEXITCODE -eq 0) { $distro = $d; break }
rem PS   }
rem PS }
rem PS if (-not $distro) {
rem PS   Write-Bad "WSL gefunden ($($distros -join ', ')), aber keine SupoClip-Installation unter /opt/supoclip."
rem PS   exit 3
rem PS }
rem PS Write-Ok "WSL-Distribution: $distro"
rem PS
rem PS $writeCmd = "umask 077; mkdir -p /var/lib/supoclip; printf '%s\n' '$key' > /var/lib/supoclip/groq.key; chmod 600 /var/lib/supoclip/groq.key; stat -c 'mode=%a owner=%U size=%s' /var/lib/supoclip/groq.key"
rem PS $written = @(& wsl.exe -d $distro -u root -- bash -lc $writeCmd)
rem PS $writtenText = ($written -join ' ').Trim()
rem PS if ($LASTEXITCODE -ne 0 -or $writtenText -notmatch 'mode=600') {
rem PS   Write-Bad "Schreiben fehlgeschlagen: $writtenText"
rem PS   exit 4
rem PS }
rem PS Write-Ok "Gespeichert: /var/lib/supoclip/groq.key ($writtenText)"
rem PS
rem PS Write-Host ""
rem PS Write-Host "   Pruefe, welchen Dienst SupoClip jetzt benutzt ..."
rem PS $probeCmd = "curl -fsS --max-time 6 http://127.0.0.1:8000/health/transcription || echo NO_BACKEND"
rem PS $probe = @(& wsl.exe -d $distro -u root -- bash -lc $probeCmd)
rem PS $probeText = ($probe -join '').Trim()
rem PS if ($probeText -match 'NO_BACKEND' -or -not $probeText) {
rem PS   Write-Note "Das Backend laeuft gerade nicht."
rem PS   Write-Note "Der Key ist gespeichert und gilt, sobald SupoClip.bat gestartet ist."
rem PS   exit 0
rem PS }
rem PS $info = $null
rem PS try { $info = ConvertFrom-Json -InputObject $probeText } catch { $info = $null }
rem PS if (-not $info) {
rem PS   Write-Note "Antwort des Backends nicht lesbar (alte Version ohne /health/transcription?)."
rem PS   Write-Note "Der Key ist gespeichert; starte SupoClip.bat, damit die neue Version laeuft."
rem PS   exit 0
rem PS }
rem PS Write-Host ""
rem PS if ($info.slow) {
rem PS   Write-Bad "Transkription laeuft weiterhin LOKAL auf der CPU (provider=$($info.provider))."
rem PS   if ($info.groq_key) {
rem PS     Write-Note "Backend ist aelter als dieser Key: SupoClip.bat einmal neu starten."
rem PS   } else {
rem PS     Write-Note "Das Backend sieht die Datei nicht. Laeuft es in Docker statt in WSL? Dann GROQ_API_KEY_FILE setzen."
rem PS   }
rem PS } else {
rem PS   Write-Ok "Transkription: $($info.provider) - schnell, Key-Quelle: $($info.groq_key_source)"
rem PS }
rem PS Write-Host ""
rem PS exit 0
