#Requires -Version 5.1
<#
  Gera os ficheiros OSRM (extract -> partition -> customize) a partir de um .pbf em osrm-data/.
  Requisitos: Docker Desktop a correr.

  Uso (na pasta do projeto):
    .\build-osrm.ps1
    .\build-osrm.ps1 -PbfFile "outro-map.osm.pbf"
#>
param(
    [string]$PbfFile = "rio-de-janeiro.pbf"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = $PSScriptRoot
if (-not $ProjectRoot) { $ProjectRoot = (Get-Location).Path }

$OsrmData = Join-Path $ProjectRoot "osrm-data"
if (-not (Test-Path $OsrmData)) {
    New-Item -ItemType Directory -Path $OsrmData | Out-Null
}

$DestPbf = Join-Path $OsrmData $PbfFile
if (-not (Test-Path $DestPbf)) {
    $SrcRoot = Join-Path $ProjectRoot $PbfFile
    if (Test-Path $SrcRoot) {
        Write-Host "A copiar para osrm-data\..."
        Copy-Item -LiteralPath $SrcRoot -Destination $DestPbf -Force
    }
    else {
        throw "Ficheiro nao encontrado: $DestPbf (nem na raiz: $SrcRoot)"
    }
}

docker info *> $null
if ($LASTEXITCODE -ne 0) {
    throw "Docker nao esta a correr. Abra o Docker Desktop e tente de novo."
}

$Vol = "${OsrmData}:/data"
$PbfInData = "/data/$PbfFile"
$Stem = [System.IO.Path]::GetFileNameWithoutExtension($PbfFile)
$OsrmPath = "/data/${Stem}.osrm"

Write-Host "1/3 osrm-extract (pode demorar varios minutos)..."
docker run --rm -t -v $Vol osrm/osrm-backend:latest osrm-extract -p /opt/car.lua $PbfInData

Write-Host "2/3 osrm-partition..."
docker run --rm -t -v $Vol osrm/osrm-backend:latest osrm-partition $OsrmPath

Write-Host "3/3 osrm-customize..."
docker run --rm -t -v $Vol osrm/osrm-backend:latest osrm-customize $OsrmPath

Write-Host ""
Write-Host "Feito. Grafo: $OsrmPath (ficheiros ${Stem}.* em osrm-data\)"
Write-Host "Subir API: docker compose up -d"
