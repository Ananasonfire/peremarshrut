from .graph import path_for
from .models import Activity, Delivery, Incident, RuleViolation, Shift, VehicleState
from .planning import project_route

MAX_MINUTE = 720
MAX_ORDERS = 80


def _finish(shift: Shift, vehicle: VehicleState, minute: int) -> None:
    activity = vehicle.activity
    if activity is None or activity.end > minute:
        return
    vehicle.position = activity.destination
    vehicle.meters += activity.meters
    if activity.order_id is not None:
        order = shift.orders[activity.order_id]
        shift.deliveries[order.id] = Delivery(
            order.id, vehicle.spec.id, activity.end - order.service, activity.end
        )
        vehicle.onboard.remove(order.id)
    vehicle.activity = None


def _start(shift: Shift, vehicle: VehicleState, minute: int) -> None:
    if vehicle.broken or vehicle.activity or not vehicle.spec.start <= minute < vehicle.spec.end:
        return
    remaining = [
        order_id
        for order_id in shift.routes.get(vehicle.spec.id, [])
        if order_id not in shift.deliveries
    ]
    if not remaining:
        return
    order = shift.orders[remaining[0]]
    if order.id not in vehicle.onboard and vehicle.position == shift.city.depot:
        batch = [order_id for order_id in remaining if order_id not in vehicle.onboard]
        if (
            sum(shift.orders[item].weight for item in [*vehicle.onboard, *batch])
            > vehicle.spec.capacity
        ):
            return
        vehicle.onboard.extend(batch)
    destination = order.destination if order.id in vehicle.onboard else shift.city.depot
    if vehicle.position != destination:
        path = path_for(shift.city, shift.closed, vehicle.position, destination)
        if path is not None and minute + path.minutes <= vehicle.spec.end:
            road = path.roads[0]
            vehicle.activity = Activity(
                minute + road.minutes, road.end, road.id, meters=road.meters
            )
    elif minute >= order.earliest and minute + order.service <= vehicle.spec.end:
        vehicle.activity = Activity(minute + order.service, destination, order_id=order.id)


def advance(shift: Shift, until: int) -> None:
    if not shift.minute <= until <= MAX_MINUTE:
        raise RuleViolation("Время должно двигаться вперёд в пределах смены.")
    for minute in range(shift.minute, until):
        for vehicle in shift.vehicles.values():
            _finish(shift, vehicle, minute)
            _start(shift, vehicle, minute)
    for vehicle in shift.vehicles.values():
        _finish(shift, vehicle, until)
    shift.minute = until


def apply_incident(shift: Shift, incident: Incident) -> None:
    if incident.kind == "close_road":
        roads = [road for road in shift.city.roads if road.id == incident.target]
        if not roads or incident.target in shift.closed:
            raise RuleViolation("Дорога неизвестна или уже перекрыта.")
        road = roads[0]
        # A bridge closure affects both directions.
        closing = {
            edge.id for edge in shift.city.roads if {edge.start, edge.end} == {road.start, road.end}
        }
        advance(shift, incident.minute)
        affected = []
        for vehicle_id, vehicle in shift.vehicles.items():
            remaining = [
                order_id
                for order_id in shift.routes.get(vehicle_id, [])
                if order_id not in shift.deliveries
            ]
            projection = project_route(shift, vehicle, remaining)
            if projection and any(closing.intersection(stop.roads) for stop in projection.stops):
                affected.append(vehicle_id)
            elif vehicle.activity and vehicle.activity.road_id in closing:
                affected.append(vehicle_id)
        shift.affected = sorted(affected)
        shift.closed = sorted(set(shift.closed) | closing)
    elif incident.kind == "breakdown":
        broken_vehicle = shift.vehicles.get(incident.target or "")
        if (
            broken_vehicle is None
            or broken_vehicle.broken
            or incident.minute >= broken_vehicle.spec.end
        ):
            raise RuleViolation("Машина неизвестна или уже недоступна.")
        advance(shift, incident.minute)
        if broken_vehicle.activity and broken_vehicle.activity.order_id:
            broken_vehicle.activity = None
        broken_vehicle.broken = True
        shift.affected = sorted(
            vehicle_id for vehicle_id, candidate in shift.vehicles.items() if not candidate.broken
        )
    else:
        order = incident.order
        if (
            order is None
            or order.id in shift.orders
            or len(shift.orders) >= MAX_ORDERS
            or order.destination not in {point.id for point in shift.city.points}
            or order.latest < incident.minute
        ):
            raise RuleViolation("Срочный заказ не подходит для этой смены.")
        advance(shift, incident.minute)
        shift.orders[order.id] = order
        distances = []
        for vehicle_id, candidate in shift.vehicles.items():
            if candidate.broken:
                continue
            path = path_for(shift.city, shift.closed, candidate.position, shift.city.depot)
            if path is not None:
                distances.append((path.minutes, vehicle_id))
        shift.affected = [vehicle_id for _, vehicle_id in sorted(distances)[:2]]
