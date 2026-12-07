from copy import deepcopy
from dataclasses import dataclass

from .graph import path_for
from .models import Plan, RuleViolation, Shift, Stop, Strategy, VehicleState


@dataclass(frozen=True)
class RouteProjection:
    stops: list[Stop]
    meters: int
    finish: int
    position: str
    load: int


def projection_start(shift: Shift, vehicle: VehicleState) -> tuple[VehicleState, int, str | None]:
    state = deepcopy(vehicle)
    active_order = None
    minute = max(shift.minute, vehicle.spec.start)
    if state.activity:
        minute = max(minute, state.activity.end)
        active_order = state.activity.order_id
        state.position = state.activity.destination
        if active_order:
            state.onboard.remove(active_order)
        state.activity = None
    return state, minute, active_order


def project_route(shift: Shift, vehicle: VehicleState, route: list[str]) -> RouteProjection | None:
    if vehicle.broken:
        return None
    state, minute, active_order = projection_start(shift, vehicle)
    position = state.position
    onboard = set(state.onboard)
    stops: list[Stop] = []
    meters = 0
    if active_order:
        order = shift.orders[active_order]
        arrival = minute - order.service
        stops.append(Stop(order.id, arrival, max(0, arrival - order.latest), ()))
    for order_id in route:
        if order_id == active_order:
            continue
        order = shift.orders[order_id]
        leg = path_for(shift.city, shift.closed, position, order.destination)
        if order_id not in onboard:
            pickup = path_for(shift.city, shift.closed, position, shift.city.depot)
            leg = path_for(shift.city, shift.closed, shift.city.depot, order.destination)
            if pickup is None:
                return None
            batch = {item for item in route if item != active_order and item not in vehicle.onboard}
            onboard.update(batch)
            if sum(shift.orders[item].weight for item in onboard) > vehicle.spec.capacity:
                return None
            minute += pickup.minutes
            meters += pickup.meters
            pickup_roads = tuple(road.id for road in pickup.roads)
        else:
            pickup_roads = ()
        if leg is None:
            return None
        arrival = max(minute + leg.minutes, order.earliest)
        minute = arrival + order.service
        if minute > vehicle.spec.end:
            return None
        stops.append(
            Stop(
                order.id,
                arrival,
                max(0, arrival - order.latest),
                (*pickup_roads, *(road.id for road in leg.roads)),
            )
        )
        meters += leg.meters
        position = order.destination
        onboard.remove(order_id)
    return RouteProjection(
        stops, meters, minute, position, sum(shift.orders[i].weight for i in onboard)
    )


def onboard_owners(shift: Shift) -> dict[str, str]:
    return {
        order_id: vehicle_id
        for vehicle_id, vehicle in shift.vehicles.items()
        for order_id in vehicle.onboard
    }


def validate_plan(shift: Shift, routes: dict[str, list[str]]) -> Plan:
    assigned: set[str] = set()
    owners = onboard_owners(shift)
    stops = {}
    meters = 0
    for vehicle_id, route in routes.items():
        vehicle = shift.vehicles.get(vehicle_id)
        if (
            vehicle is None
            or any(
                item in assigned
                or item in shift.deliveries
                or item not in shift.orders
                or owners.get(item, vehicle_id) != vehicle_id
                for item in route
            )
            or len(route) != len(set(route))
        ):
            raise RuleViolation("Маршрут содержит недопустимое назначение.")
        if vehicle.broken and not route:
            continue
        projection = project_route(shift, vehicle, route)
        if projection is None:
            raise RuleViolation("Маршрут нарушает ограничение транспорта или смены.")
        assigned.update(stop.order_id for stop in projection.stops)
        stops[vehicle_id] = projection.stops
        meters += projection.meters
    unassigned = {}
    for item in shift.orders.keys() - shift.deliveries.keys() - assigned:
        owner = owners.get(item)
        if owner and shift.vehicles[owner].broken:
            unassigned[item] = "stranded_cargo"
        elif owner:
            unassigned[item] = "onboard_no_feasible_stop"
        else:
            unassigned[item] = "unassigned"
    return Plan(routes, stops, dict(sorted(unassigned.items())), meters)


def score(shift: Shift, projection: RouteProjection) -> int:
    travel = projection.meters // 35
    delay = sum(
        stop.late_by * shift.orders[stop.order_id].priority * 8 for stop in projection.stops
    )
    return travel + delay


def greedy(shift: Shift, strategy: Strategy = "global", *, onboard_only: bool = False) -> Plan:
    active = {key: value for key, value in shift.vehicles.items() if not value.broken}
    routes: dict[str, list[str]] = {vehicle_id: [] for vehicle_id in active}
    owners = onboard_owners(shift)
    previous = {order_id: key for key, items in shift.routes.items() for order_id in items}
    pending = set(shift.orders) - set(shift.deliveries)
    frozen = (set(active) - set(shift.affected)) if strategy == "local" and previous else set()

    def insert(item: str, choices: list[str], *, append_only: bool = False) -> None:
        candidates = []
        for key in choices:
            current = routes[key]
            old = project_route(shift, active[key], current)
            if old is None:
                continue
            start = sum(order_id in owners for order_id in current) if item not in owners else 0
            activity = active[key].activity
            if activity and activity.order_id in current:
                start = max(start, 1)
            positions = [len(current)] if append_only else range(start, len(current) + 1)
            for index in positions:
                proposed = [*current[:index], item, *current[index:]]
                projection = project_route(shift, active[key], proposed)
                if projection is not None:
                    penalty = 35 if item in previous and previous[item] != key else 0
                    delta = score(shift, projection) - score(shift, old) + penalty
                    candidates.append((delta, key, index, proposed))
        if candidates:
            _, key, _, proposed = min(candidates)
            routes[key] = proposed

    # Keep the physical cargo on its vehicle, even if a stop cannot be scheduled.
    if strategy == "keep" and shift.routes and not onboard_only:
        for key in active:
            for item in shift.routes.get(key, []):
                if item in pending:
                    insert(item, [key], append_only=True)
        return validate_plan(shift, routes)

    ordered = sorted(
        pending, key=lambda item: (-shift.orders[item].priority, shift.orders[item].latest, item)
    )
    for key, vehicle in active.items():
        if vehicle.activity and vehicle.activity.order_id:
            insert(vehicle.activity.order_id, [key])
        if key in frozen and not onboard_only:
            for item in shift.routes.get(key, []):
                if item in pending and item not in routes[key]:
                    insert(item, [key], append_only=True)
    retained = {item for items in routes.values() for item in items}
    for item in ordered:
        if item in owners and owners[item] in active and item not in routes[owners[item]]:
            insert(item, [owners[item]])
    if onboard_only:
        return validate_plan(shift, routes)
    for item in ordered:
        if item in owners or item in retained:
            continue
        old_owner = previous.get(item)
        if strategy == "local" and old_owner is not None and old_owner in frozen:
            continue
        choices = [key for key in active if key not in frozen]
        insert(item, choices)
    return validate_plan(shift, routes)
