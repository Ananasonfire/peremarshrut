from collections.abc import Callable
from dataclasses import asdict
from time import perf_counter
from typing import Any

from peremarshrut.domain.models import (
    City,
    Incident,
    Order,
    Plan,
    Point,
    Road,
    Shift,
    Strategy,
    Vehicle,
    VehicleState,
)
from peremarshrut.domain.planning import greedy
from peremarshrut.domain.simulation import advance, apply_incident

Solver = Callable[[Shift], Plan]


def demo_shift() -> Shift:
    points = (
        Point("depot", "Склад", 125, 235),
        Point("west_n", "Северный квартал", 175, 83),
        Point("west_s", "Южный квартал", 176, 378),
        Point("west_port", "Западная набережная", 320, 244),
        Point("east_n", "Восточная башня", 548, 83),
        Point("east_s", "Восточный парк", 537, 379),
        Point("east_port", "Речной вокзал", 485, 239),
        Point("market", "Рынок", 693, 228),
    )
    links = (
        ("northern_bridge", "west_n", "east_n", 8, 3200),
        ("southern_bridge", "west_s", "east_s", 13, 4550),
        ("depot_n", "depot", "west_n", 5, 1700),
        ("depot_s", "depot", "west_s", 9, 2900),
        ("depot_port", "depot", "west_port", 5, 2100),
        ("west_port_n", "west_port", "west_n", 6, 2200),
        ("west_port_s", "west_port", "west_s", 6, 2450),
        ("east_port_n", "east_port", "east_n", 4, 1500),
        ("east_port_s", "east_port", "east_s", 6, 2250),
        ("market_n", "market", "east_n", 5, 1800),
        ("market_s", "market", "east_s", 5, 1900),
        ("market_port", "market", "east_port", 5, 2000),
    )
    roads = tuple(
        road
        for name, start, end, minutes, meters in links
        for road in (
            Road(name, start, end, minutes, meters),
            Road(f"{name}_back", end, start, minutes, meters),
        )
    )
    destinations = ["east_n", "west_s", "market", "east_port", "east_s", "west_n", "west_port"]
    orders = {}
    for index in range(30):
        order_id = f"ORD-{index + 1:02}"
        earliest = 6 + (index // 5) * 11
        orders[order_id] = Order(
            order_id,
            destinations[index % len(destinations)],
            18 + index * 7 % 23,
            earliest,
            earliest + 26 + index % 4 * 3,
            3 + index % 3,
            3 if index % 6 == 0 else 1,
        )
    vehicles = {
        spec.id: VehicleState(spec, "depot")
        for spec in (
            Vehicle(f"V-{i + 1}", capacity, start, 125)
            for i, (capacity, start) in enumerate(((230, 0), (215, 8), (230, 24), (210, 36)))
        )
    }
    return Shift("Смена на двух берегах", City("depot", points, roads), orders, vehicles)


def demo_incidents() -> list[Incident]:
    return [
        Incident("close_road", 20, "northern_bridge"),
        Incident("urgent_order", 33, order=Order("ORD-31", "market", 26, 33, 54, 4, 5)),
        Incident("breakdown", 51, "V-2"),
    ]


def calculate(shift: Shift, strategy: Strategy, solver: Solver | None = None) -> Plan:
    if strategy == "optimize":
        if solver is None:
            raise RuntimeError("Оптимизатор не подключён.")
        return solver(shift)
    return greedy(shift, strategy)


def compare(
    source: Shift, events: list[Incident], strategies: list[Strategy], solver: Solver | None = None
) -> dict[str, Any]:
    from copy import deepcopy

    initial = greedy(source)
    runs = {}
    for strategy in strategies:
        shift = deepcopy(source)
        shift.routes = initial.routes
        moves = 0
        elapsed = 0.0
        for incident in events:
            previous = {
                item: vehicle_id for vehicle_id, items in shift.routes.items() for item in items
            }
            apply_incident(shift, incident)
            started = perf_counter()
            plan = calculate(shift, strategy, solver)
            elapsed += perf_counter() - started
            moves += sum(
                1
                for vehicle_id, items in plan.routes.items()
                for item in items
                if item in previous and previous[item] != vehicle_id
            )
            shift.routes = plan.routes
        advance(shift, max(vehicle.spec.end for vehicle in shift.vehicles.values()))
        delivered = shift.deliveries
        on_time = sum(item.arrival <= shift.orders[key].latest for key, item in delivered.items())
        loaded = {
            item: "stranded" if vehicle.broken else "onboard"
            for vehicle in shift.vehicles.values()
            for item in vehicle.onboard
        }
        runs[strategy] = {
            "orders": len(shift.orders),
            "on_time": on_time,
            "late": len(delivered) - on_time,
            "undelivered": len(shift.orders) - len(delivered),
            "meters": sum(vehicle.meters for vehicle in shift.vehicles.values()),
            "reassigned": moves,
            "planning_ms": round(elapsed * 1000, 2),
            "outcomes": {
                order_id: asdict(delivered[order_id])
                if order_id in delivered
                else {"status": loaded.get(order_id, "unserved")}
                for order_id in sorted(shift.orders)
            },
        }
    return {"name": source.name, "events": [asdict(event) for event in events], "runs": runs}
