# SPDX-License-Identifier: AGPL-3.0-or-later
#Requires -Version 5.1
<#
  Score the model LM Studio serves on Pantheon's own jobs, and get one zip back.

    powershell -ExecutionPolicy Bypass -File .\scripts\score-local-model.ps1 -Model qwen3.8-27b

  Before: load the model in LM Studio with a context length of 32768 or more, and
  start its server (Developer tab). Docker Desktop has to be running.

  It runs in a container of its own made from Pantheon's image, reads this folder,
  and writes only to .\scores\. Your running Pantheon, its data and its .env are
  not touched. Stop it with Ctrl+C whenever you like: what is done is kept, and
  the same command goes on from there. scripts\score_local_model.py says what is asked.
#>
param(
    [string]$Model = "",
    [double]$Hours = 8,
    [string]$Parts = "ops,map,agents",
    [int]$Port = 1234,
    [string]$Image = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

function Stop-With($text) { Write-Host ""; Write-Host $text -ForegroundColor Red; exit 1 }

try { $served = (Invoke-RestMethod -Uri "http://127.0.0.1:$Port/v1/models" -TimeoutSec 15).data.id }
catch { Stop-With "Nothing answers on port $Port. In LM Studio, open Developer and start the server, then run this again. ($($_.Exception.Message))" }
if (-not $Model) { Stop-With ("Say which model with -Model. LM Studio has:`n  " + ($served -join "`n  ")) }
if ($served -notcontains $Model) { Stop-With ("LM Studio has no model called $Model. It has:`n  " + ($served -join "`n  ")) }

if (-not $Image) {
    # The newest Pantheon image on this machine, whichever version it was built as.
    $Image = docker image ls "ghcr.io/impanick/pantheon" --format "{{.Repository}}:{{.Tag}}" | Where-Object { $_ -notlike "*<none>*" } | Select-Object -First 1
}
if (-not $Image) { Stop-With "Docker isn't running, or there is no Pantheon image yet. Start Docker Desktop, run: docker compose build pantheon" }

$ErrorActionPreference = "Continue"    # Windows PowerShell 5.1 ends on a word git says to stderr
$commit = (git -C $root rev-parse HEAD 2>$null)
if (-not $commit) { $commit = "unknown" }
elseif (git -C $root status --porcelain --untracked-files=no 2>$null) { $commit = "$commit with changes" }
$ErrorActionPreference = "Stop"
$gpu = ""; $cpu = ""
if (Get-Command Get-CimInstance -ErrorAction SilentlyContinue) {
    $gpu = (Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name }) -join ", "
    $cpu = (Get-CimInstance Win32_Processor | Select-Object -First 1).Name.Trim()
}

$name = ($Model -replace '[^A-Za-z0-9._-]', '-') + "-" + $commit.Substring(0, 7)
$out = Join-Path (Join-Path $root "scores") $name
New-Item -ItemType Directory -Force -Path $out | Out-Null
Write-Host "Scoring $Model for up to $Hours hours, in $Image. Results go to $out"

docker run --rm --name pantheon-score --add-host "host.docker.internal:host-gateway" `
    --mount "type=bind,source=$root,target=/bench,readonly" --mount "type=bind,source=$out,target=/out" `
    --workdir /bench --entrypoint python $Image scripts/score_local_model.py `
    --url "http://host.docker.internal:$Port/v1" --model $Model --out /out --hours $Hours --parts $Parts `
    --commit $commit --machine "$gpu; $cpu; LM Studio"
if ($LASTEXITCODE -ne 0) { Stop-With "The run stopped early. The lines above say why; what was done is in $out" }

$zip = "$out.zip"
Compress-Archive -Path (Join-Path $out "*") -DestinationPath $zip -Force
Write-Host ""
Write-Host "Done. Attach this file: $zip" -ForegroundColor Green
