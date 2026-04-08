#!/usr/bin/env bash
# Gera dados OSRM a partir de um PBF em osrm-data/. Requer Docker.
# Uso: na raiz do projeto: bash scripts/build-osrm.sh [ficheiro.pbf]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DATA="$ROOT/osrm-data"
PBF_NAME="${1:-rio-de-janeiro.pbf}"
mkdir -p "$DATA"
if [[ ! -f "$DATA/$PBF_NAME" ]]; then
  if [[ -f "$ROOT/$PBF_NAME" ]]; then
    cp "$ROOT/$PBF_NAME" "$DATA/"
  else
    echo "Ficheiro nao encontrado: $DATA/$PBF_NAME" >&2
    exit 1
  fi
fi
STEM="${PBF_NAME%.pbf}"
STEM="${STEM%.osm}"
echo "1/3 osrm-extract..."
docker run --rm -t -v "$DATA:/data" osrm/osrm-backend:latest osrm-extract -p /opt/car.lua "/data/$PBF_NAME"
echo "2/3 osrm-partition..."
docker run --rm -t -v "$DATA:/data" osrm/osrm-backend:latest osrm-partition "/data/${STEM}.osrm"
echo "3/3 osrm-customize..."
docker run --rm -t -v "$DATA:/data" osrm/osrm-backend:latest osrm-customize "/data/${STEM}.osrm"
echo "Feito. docker compose up -d"
