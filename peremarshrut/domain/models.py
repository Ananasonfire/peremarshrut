from dataclasses import dataclass, field
from typing import Literal

Strategy = Literal["keep", "local", "global", "optimize"]
EventKind = Literal["close_road", "breakdown", "urgent_order"]


class RuleViolation(ValueError):
    """The requested transition would violate shift rules."""


@dataclass(frozen=True)
class Point:
    id: str
    name: str
    x: int
    y: int


@dataclass(frozen=True)
class Road:
    id: str
    start: str
    end: str
    minutes: int
    meters: int


@dataclass(frozen=True)
class City:
    depot: str
    points: tuple[Point, ...]
    roads: tuple[Road, ...]


@dataclass(frozen=True)
class Order:
    id: str
    destination: str
    weight: int
    earliest: int
    latest: int
    service: int
    priority: int


@dataclass(frozen=True)
class Vehicle:
    id: str
    capacity: int
    start: int
    end: int


@dataclass(frozen=True)
class Activity:
    end: int
    destination: str
    road_id: str | None = None
    order_id: str | None = None
    meters: int = 0


@dataclass
class VehicleState:
    spec: Vehicle
    position: str
    onboard: list[str] = field(default_factory=list)
    activity: Activity | None = None
    broken: bool = False
    meters: int = 0


@dataclass(frozen=True)
class Delivery:
    order_id: str
    vehicle_id: str
    arrival: int
    completed: int


@dataclass(frozen=True)
class Incident:
    kind: EventKind
    minute: int
    target: str | None = None
    order: Order | None = None


@dataclass(frozen=True)
class Stop:
    order_id: str
    arrival: int
    late_by: int
    roads: tuple[str, ...]


@dataclass(frozen=True)
class Plan:
    routes: dict[str, list[str]]
    stops: dict[str, list[Stop]]
    unassigned: dict[str, str]
    projected_meters: int


@dataclass
class Shift:
    name: str
    city: City
    orders: dict[str, Order]
    vehicles: dict[str, VehicleState]
    minute: int = 0
    closed: list[str] = field(default_factory=list)
    deliveries: dict[str, Delivery] = field(default_factory=dict)
    routes: dict[str, list[str]] = field(default_factory=dict)
    affected: list[str] = field(default_factory=list)
