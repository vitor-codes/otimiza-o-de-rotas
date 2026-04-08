"""
TSP com Google OR-Tools (RoutingModel).
Aceita matriz de custos (assimétrica ou simétrica) — no fluxo principal ela vem do OSRM local
(ruas) ou de fallback Haversine em csv_to_route.py.
"""

from __future__ import annotations

from ortools.constraint_solver import pywrapcp, routing_enums_pb2


def solve_tsp(distance_matrix: list[list[int]], depot: int = 0) -> list[int]:
    manager = pywrapcp.RoutingIndexManager(len(distance_matrix), 1, depot)
    routing = pywrapcp.RoutingModel(manager)

    def distance_callback(from_index: int, to_index: int) -> int:
        f = manager.IndexToNode(from_index)
        t = manager.IndexToNode(to_index)
        return int(distance_matrix[f][t])

    transit_callback_index = routing.RegisterTransitCallback(distance_callback)
    routing.SetArcCostEvaluatorOfAllVehicles(transit_callback_index)

    search_parameters = pywrapcp.DefaultRoutingSearchParameters()
    search_parameters.first_solution_strategy = (
        routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
    )
    search_parameters.local_search_metaheuristic = (
        routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    )
    search_parameters.time_limit.FromSeconds(5)

    solution = routing.SolveWithParameters(search_parameters)
    if solution is None:
        raise RuntimeError("OR-Tools não encontrou solução.")

    index = routing.Start(0)
    route: list[int] = []
    while not routing.IsEnd(index):
        route.append(manager.IndexToNode(index))
        index = solution.Value(routing.NextVar(index))
    route.append(manager.IndexToNode(index))
    return route


def main() -> None:
    # Exemplo assimétrico do enunciado
    distance_matrix = [
        [0, 2, 9, 10],
        [1, 0, 6, 4],
        [15, 7, 0, 8],
        [6, 3, 12, 0],
    ]
    route = solve_tsp(distance_matrix)
    print("Rota OR-Tools (índices, retorno ao depósito):", route)


if __name__ == "__main__":
    main()
