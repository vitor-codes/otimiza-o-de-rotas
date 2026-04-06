"""
Lê endereços de CSV, geocodifica, resolve TSP (OR-Tools) e opcionalmente gera mapa Folium.
Colunas esperadas: pelo menos uma coluna 'endereco' (ou configure ADDRESS_COLUMN).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from geocode import geocode_address
from ortools_tsp import solve_tsp
from utils import distance_matrix_latlon


ADDRESS_COLUMN = "endereco"


def load_addresses_csv(path: Path) -> list[str]:
    df = pd.read_csv(path)
    if ADDRESS_COLUMN not in df.columns:
        raise ValueError(f"CSV deve ter coluna '{ADDRESS_COLUMN}'. Colunas: {list(df.columns)}")
    return df[ADDRESS_COLUMN].astype(str).str.strip().tolist()


def geocode_all(addresses: list[str]) -> tuple[np.ndarray, list[str]]:
    coords: list[tuple[float, float]] = []
    ok: list[str] = []
    for addr in addresses:
        if not addr:
            continue
        try:
            lat, lon = geocode_address(addr)
            coords.append((lat, lon))
            ok.append(addr)
        except Exception as e:
            print(f"Aviso: ignorando '{addr}': {e}", file=sys.stderr)
    if len(coords) < 2:
        raise RuntimeError("Precisa de pelo menos 2 endereços geocodificados com sucesso.")
    return np.array(coords, dtype=float), ok


def build_folium_map(points: np.ndarray, route: list[int], labels: list[str], out_html: Path) -> None:
    import folium

    center = points.mean(axis=0)
    m = folium.Map(location=[center[0], center[1]], zoom_start=12)
    path_latlon = [[points[i][0], points[i][1]] for i in route if i < len(points)]
    folium.PolyLine(path_latlon, color="blue", weight=4, opacity=0.8).add_to(m)
    for i in range(len(points)):
        folium.Marker(
            [points[i][0], points[i][1]],
            popup=labels[i] if i < len(labels) else str(i),
            tooltip=str(i),
        ).add_to(m)
    m.save(str(out_html))
    print("Mapa salvo em:", out_html.resolve())


def main() -> None:
    parser = argparse.ArgumentParser(description="CSV → geocode → TSP → mapa")
    parser.add_argument("csv", type=Path, help="Arquivo CSV com coluna 'endereco'")
    parser.add_argument("--map", type=Path, default=None, help="Salvar mapa Folium em HTML")
    args = parser.parse_args()

    addresses = load_addresses_csv(args.csv)
    points, labels = geocode_all(addresses)
    dm = distance_matrix_latlon(points)
    route = solve_tsp(dm, depot=0)
    print("Ordem de visita (índices):", route)
    print("Endereços na ordem:")
    for idx in route:
        if idx < len(labels):
            print(f"  {idx}: {labels[idx]}")

    if args.map is not None:
        # Folium usa [lat, lon]; route pode terminar em 0 (depósito)
        unique_order = []
        seen = set()
        for idx in route:
            if idx not in seen and idx < len(points):
                unique_order.append(idx)
                seen.add(idx)
        closed = unique_order + [unique_order[0]]
        build_folium_map(points, closed, labels, args.map)


if __name__ == "__main__":
    main()
