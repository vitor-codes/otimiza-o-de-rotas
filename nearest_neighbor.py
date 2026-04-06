"""
Projeto 1 — TSP heurístico: vizinho mais próximo (Nearest Neighbor).
Complexidade baixa; solução não é garantidamente ótima.
"""

from __future__ import annotations

from pathlib import Path

import matplotlib
import numpy as np
import matplotlib.pyplot as plt

from utils import euclidean


def tsp_nearest_neighbor(points: np.ndarray) -> tuple[list[int], float]:
    n = len(points)
    visited = [0]
    total_distance = 0.0

    while len(visited) < n:
        last = visited[-1]
        candidates = [i for i in range(n) if i not in visited]
        next_city = min(candidates, key=lambda x: euclidean(points[last], points[x]))
        total_distance += euclidean(points[last], points[next_city])
        visited.append(next_city)

    total_distance += euclidean(points[visited[-1]], points[0])
    route = visited + [0]
    return route, total_distance


def plot_route(
    points: np.ndarray,
    route: list[int],
    title: str = "Rota (Nearest Neighbor)",
    save_path: Path | None = None,
) -> None:
    ordered = points[route]
    plt.figure(figsize=(8, 6))
    plt.plot(ordered[:, 0], ordered[:, 1], marker="o", linewidth=2, markersize=8)
    for idx, (x, y) in enumerate(ordered):
        plt.annotate(str(route[idx]), (x, y), textcoords="offset points", xytext=(5, 5), fontsize=9)
    plt.title(title)
    plt.xlabel("X")
    plt.ylabel("Y")
    plt.axis("equal")
    plt.grid(True, alpha=0.3)
    plt.tight_layout()
    if save_path is not None:
        plt.savefig(save_path, dpi=120, bbox_inches="tight")
        print("Gráfico salvo em:", save_path.resolve())
    if "agg" not in matplotlib.get_backend().lower():
        plt.show()
    plt.close()


def main() -> None:
    points = np.array(
        [
            [0, 0],
            [1, 5],
            [5, 2],
            [6, 6],
            [8, 3],
        ],
        dtype=float,
    )

    route, dist = tsp_nearest_neighbor(points)
    print("Rota (NN):", route)
    print("Distância total (euclidiana):", round(dist, 4))
    out = Path(__file__).resolve().parent / "rota_nn.png"
    plot_route(points, route, save_path=out)


if __name__ == "__main__":
    main()
