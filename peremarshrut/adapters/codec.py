from dataclasses import asdict
from typing import Any

from peremarshrut.domain.models import (
    Activity,
    City,
    Delivery,
    Incident,
    Order,
    Plan,
    Point,
    Road,
    Shift,
    Stop,
    Vehicle,
    VehicleState,
)


def unpack_shift(data: dict[str, Any]) -> Shift:
    city = data["city"]
    return Shift(
        name=data["name"],
        city=City(
            city["depot"],
            tuple(Point(**item) for item in city["points"]),
            tuple(Road(**item) for item in city["roads"]),
        ),
        orders={key: Order(**value) for key, value in data["orders"].items()},
        vehicles={
            key: VehicleState(
                spec=Vehicle(**value["spec"]),
                position=value["position"],
                onboard=list(value["onboard"]),
                activity=Activity(**value["activity"]) if value["activity"] else None,
                broken=value["broken"],
                meters=value["meters"],
            )
            for key, value in data["vehicles"].items()
        },
        minute=data["minute"],
        closed=list(data["closed"]),
        deliveries={key: Delivery(**value) for key, value in data["deliveries"].items()},
        routes={key: list(value) for key, value in data["routes"].items()},
        affected=list(data["affected"]),
    )


def unpack_plan(data: dict[str, Any]) -> Plan:
    return Plan(
        routes={key: list(value) for key, value in data["routes"].items()},
        stops={
            key: [
                Stop(item["order_id"], item["arrival"], item["late_by"], tuple(item["roads"]))
                for item in value
            ]
            for key, value in data["stops"].items()
        },
        unassigned=dict(data["unassigned"]),
        projected_meters=data["projected_meters"],
    )


def unpack_incident(data: dict[str, Any]) -> Incident:
    return Incident(
        data["kind"],
        data["minute"],
        data["target"],
        Order(**data["order"]) if data["order"] else None,
    )


def pack(value: Shift | Plan) -> dict[str, Any]:
    return asdict(value)
