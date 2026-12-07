from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from peremarshrut.application.scenario import demo_shift
from peremarshrut.domain.models import Incident, Order, Shift, Strategy, Vehicle, VehicleState

Identifier = Annotated[str, Field(min_length=1, max_length=32, pattern=r"^[a-zA-Z0-9_-]+$")]
Minute = Annotated[int, Field(ge=0, le=720, strict=True)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class OrderInput(Input):
    id: Identifier
    destination: Identifier
    weight: Annotated[int, Field(ge=1, le=2000, strict=True)]
    earliest: Minute
    latest: Minute
    service: Annotated[int, Field(ge=1, le=60, strict=True)]
    priority: Annotated[int, Field(ge=1, le=5, strict=True)] = 1

    @model_validator(mode="after")
    def window(self):
        if self.latest < self.earliest:
            raise ValueError("Начало окна должно предшествовать его концу.")
        return self

    def domain(self) -> Order:
        return Order(**self.model_dump())


class VehicleInput(Input):
    id: Identifier
    capacity: Annotated[int, Field(ge=1, le=4000, strict=True)]
    start: Minute = 0
    end: Minute = 125

    @model_validator(mode="after")
    def window(self):
        if self.end <= self.start:
            raise ValueError("Рабочая смена машины должна иметь положительную длительность.")
        return self

    def domain(self) -> Vehicle:
        return Vehicle(**self.model_dump())


class CreateInput(Input):
    name: Annotated[str, Field(min_length=1, max_length=80)]
    orders: Annotated[list[OrderInput], Field(min_length=1, max_length=60)]
    vehicles: Annotated[list[VehicleInput], Field(min_length=1, max_length=12)]

    @model_validator(mode="after")
    def references(self):
        points = {point.id for point in demo_shift().city.points}
        if any(order.destination not in points for order in self.orders):
            raise ValueError("Укажите идентификатор точки с карты.")
        if len({item.id for item in self.orders}) != len(self.orders) or len(
            {item.id for item in self.vehicles}
        ) != len(self.vehicles):
            raise ValueError("Идентификаторы должны быть уникальными внутри списка.")
        return self

    def domain(self) -> Shift:
        city = demo_shift().city
        return Shift(
            self.name,
            city,
            {item.id: item.domain() for item in self.orders},
            {item.id: VehicleState(item.domain(), city.depot) for item in self.vehicles},
        )


class RevisionInput(Input):
    revision: Annotated[int, Field(ge=1, le=1_000_000, strict=True)]


class ClockInput(RevisionInput):
    minute: Minute


class IncidentInput(ClockInput):
    kind: Literal["close_road", "breakdown", "urgent_order"]
    target: Identifier | None = None
    order: OrderInput | None = None

    @model_validator(mode="after")
    def payload(self):
        if self.kind == "urgent_order":
            if self.order is None or self.target is not None:
                raise ValueError("Для срочного заказа передайте только данные заказа.")
        elif self.target is None or self.order is not None:
            raise ValueError("Укажите только идентификатор дороги или машины.")
        return self

    def domain(self) -> Incident:
        return Incident(
            self.kind, self.minute, self.target, self.order.domain() if self.order else None
        )


class PlanInput(RevisionInput):
    strategy: Strategy


class DecisionInput(RevisionInput):
    accept: Annotated[bool, Field(strict=True)]
