"""
VRP (Vehicle Routing Problem) com Google OR-Tools.
Variação capacitada (CVRP) opcional. A matriz de distâncias costuma ser produzida pelo OSRM
em Docker antes da otimização (csv_to_route.py).
"""

from __future__ import annotations

from ortools.constraint_solver import pywrapcp, routing_enums_pb2


def solve_vrp(
    distance_matrix: list[list[int]],
    num_vehicles: int,
    depot: int = 0,
    demands: list[int] | None = None,
    vehicle_capacities: list[int] | None = None,
) -> tuple[list[list[int]], int]:
    """
    Resolve VRP minimizando a soma das distâncias percorridas por todos os veículos.

    Retorna:
      - lista de rotas (uma por veículo); cada rota é [depot, ..., depot] em índices de nó.
      - custo total (mesma unidade da matriz, tipicamente metros inteiros na origem).
    """
    n = len(distance_matrix)
    if num_vehicles < 1:
        raise ValueError("num_vehicles deve ser >= 1")
    if num_vehicles > n:
        raise ValueError("num_vehicles não pode exceder o número de paradas")
    if depot < 0 or depot >= n:
        raise ValueError("depot inválido")

    manager = pywrapcp.RoutingIndexManager(n, num_vehicles, depot)
    routing = pywrapcp.RoutingModel(manager)

    def distance_callback(from_index: int, to_index: int) -> int:
        f = manager.IndexToNode(from_index)
        t = manager.IndexToNode(to_index)
        return int(distance_matrix[f][t])

    transit_index = routing.RegisterTransitCallback(distance_callback)
    routing.SetArcCostEvaluatorOfAllVehicles(transit_index)

    use_capacity = (
        demands is not None
        and vehicle_capacities is not None
        and len(demands) == n
        and len(vehicle_capacities) == num_vehicles
        and sum(demands) > 0
    )
    if use_capacity:

        def demand_callback(from_index: int) -> int:
            node = manager.IndexToNode(from_index)
            return int(demands[node])

        demand_index = routing.RegisterUnaryTransitCallback(demand_callback)
        routing.AddDimensionWithVehicleCapacity(
            demand_index,
            0,
            vehicle_capacities,
            True,
            "Capacity",
        )

    params = pywrapcp.DefaultRoutingSearchParameters()
    params.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
    params.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    # Limite curto: a metaheurística usa o tempo máximo; instâncias pequenas não precisam de 45s.
    params.time_limit.FromSeconds(min(30, 5 + n * num_vehicles))

    solution = routing.SolveWithParameters(params)
    if solution is None:
        raise RuntimeError("OR-Tools VRP: nenhuma solução encontrada (tente mais veículos ou maior capacidade).")

    routes: list[list[int]] = []
    for vehicle_id in range(num_vehicles):
        index = routing.Start(vehicle_id)
        route: list[int] = []
        while not routing.IsEnd(index):
            route.append(manager.IndexToNode(index))
            index = solution.Value(routing.NextVar(index))
        route.append(manager.IndexToNode(index))
        routes.append(route)

    total_cost = int(solution.ObjectiveValue())
    return routes, total_cost


def main() -> None:
    # Exemplo 4 clientes + depósito 0, 2 veículos, sem capacidade
    dist = [
        [0, 10, 12, 8, 15],
        [10, 0, 6, 20, 18],
        [12, 6, 0, 14, 10],
        [8, 20, 14, 0, 9],
        [15, 18, 10, 9, 0],
    ]
    routes, cost = solve_vrp(dist, num_vehicles=2, depot=0)
    print("Custo total:", cost)
    for i, r in enumerate(routes):
        print(f"Veículo {i + 1}:", r)


if __name__ == "__main__":
    main()
