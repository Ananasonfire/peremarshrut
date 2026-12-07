from peremarshrut.domain.graph import path_for
from peremarshrut.domain.models import Plan, Shift
from peremarshrut.domain.planning import greedy, onboard_owners, project_route, validate_plan


def optimize(shift: Shift, time_limit_ms: int = 1200) -> Plan:
    from ortools.constraint_solver import pywrapcp, routing_enums_pb2

    base = greedy(shift, onboard_only=True)
    owners = onboard_owners(shift)
    jobs = [
        order
        for order in shift.orders.values()
        if order.id not in owners and order.id not in shift.deliveries
    ]
    jobs.sort(key=lambda order: order.id)
    starts = []
    for vehicle_id, route in base.routes.items():
        vehicle = shift.vehicles[vehicle_id]
        projection = project_route(shift, vehicle, route)
        if projection is None:
            continue
        pickup = path_for(shift.city, shift.closed, projection.position, shift.city.depot)
        if pickup and projection.finish + pickup.minutes < vehicle.spec.end:
            starts.append(
                (
                    vehicle,
                    projection.finish + pickup.minutes,
                    vehicle.spec.capacity - projection.load,
                )
            )
    if not starts or not jobs:
        return base

    depot, sink = len(jobs), len(jobs) + 1
    manager = pywrapcp.RoutingIndexManager(
        len(jobs) + 2, len(starts), [depot] * len(starts), [sink] * len(starts)
    )
    router = pywrapcp.RoutingModel(manager)
    points = [job.destination for job in jobs] + [shift.city.depot, shift.city.depot]
    matrix = [
        [path_for(shift.city, shift.closed, start, end) for end in points] for start in points
    ]
    previous = {item: vehicle for vehicle, items in shift.routes.items() for item in items}

    def transit(origin: int, destination: int) -> int:
        start, end = manager.IndexToNode(origin), manager.IndexToNode(destination)
        service = jobs[start].service if start < depot else 0
        if end == sink:
            return service
        path = matrix[start][end]
        return service + (path.minutes if path else 10_000)

    def cost_for(vehicle_id: str):
        def cost(origin: int, destination: int) -> int:
            start, end = manager.IndexToNode(origin), manager.IndexToNode(destination)
            if end == sink:
                return 0
            path = matrix[start][end]
            penalty = 35 if jobs[end].id in previous and previous[jobs[end].id] != vehicle_id else 0
            return (path.meters // 35 if path else 10_000) + penalty

        return cost

    router.AddDimension(router.RegisterTransitCallback(transit), 720, 720, False, "Time")
    time = router.GetDimensionOrDie("Time")
    demand = router.RegisterUnaryTransitCallback(
        lambda index: (
            jobs[manager.IndexToNode(index)].weight if manager.IndexToNode(index) < depot else 0
        )
    )
    router.AddDimensionWithVehicleCapacity(
        demand, 0, [item[2] for item in starts], True, "Capacity"
    )
    for index, (vehicle, minute, _) in enumerate(starts):
        time.CumulVar(router.Start(index)).SetValue(minute)
        time.CumulVar(router.End(index)).SetMax(vehicle.spec.end)
        router.SetArcCostEvaluatorOfVehicle(
            router.RegisterTransitCallback(cost_for(vehicle.spec.id)), index
        )
    for index, job in enumerate(jobs):
        route_index = manager.NodeToIndex(index)
        time.CumulVar(route_index).SetMin(job.earliest)
        time.SetCumulVarSoftUpperBound(route_index, job.latest, job.priority * 8)
        router.AddDisjunction([route_index], 1800 * job.priority)
    parameters = pywrapcp.DefaultRoutingSearchParameters()
    parameters.first_solution_strategy = (
        routing_enums_pb2.FirstSolutionStrategy.PARALLEL_CHEAPEST_INSERTION
    )
    parameters.local_search_metaheuristic = (
        routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    )
    parameters.time_limit.FromMilliseconds(time_limit_ms)
    solution = router.SolveWithParameters(parameters)
    if solution is None:
        return greedy(shift)
    routes = {key: items.copy() for key, items in base.routes.items()}
    for index, (vehicle, _, _) in enumerate(starts):
        cursor = solution.Value(router.NextVar(router.Start(index)))
        while not router.IsEnd(cursor):
            routes[vehicle.spec.id].append(jobs[manager.IndexToNode(cursor)].id)
            cursor = solution.Value(router.NextVar(cursor))
    return validate_plan(shift, routes)
