"""
Compara Nearest Neighbor e OR-Tools nas mesmas coordenadas (matriz euclidiana inteira).
"""

from __future__ import annotations

import numpy as np

from nearest_neighbor import tsp_nearest_neighbor
from ortools_tsp import solve_tsp
from utils import distance_matrix_from_points, route_length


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

    nn_route, nn_dist = tsp_nearest_neighbor(points)
    # Rota NN inclui retorno ao 0 no final: [... , 0]
    nn_order = nn_route[:-1]

    dm = distance_matrix_from_points(points)
    ot_route = solve_tsp(dm, depot=0)
    # OR-Tools retorna [0, ..., 0] — comprimento com mesma convenção que NN
    ot_closed = ot_route if ot_route[0] == ot_route[-1] else ot_route + [ot_route[0]]
    ot_dist_euclid = route_length(points, ot_closed, closed=False)

    print("Pontos:", len(points))
    print("Nearest Neighbor — rota:", nn_route, "| distância euclidiana:", round(nn_dist, 4))
    print("OR-Tools — rota (nós):", ot_route, "| distância euclidiana (reconstruída):", round(ot_dist_euclid, 4))
    print("Custo na matriz OR-Tools (soma arcos inteiros):", sum(dm[ot_route[i]][ot_route[i + 1]] for i in range(len(ot_route) - 1)))


if __name__ == "__main__":
    main()
