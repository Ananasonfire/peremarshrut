from copy import deepcopy

import pytest

from peremarshrut.adapters.optimizer import optimize
from peremarshrut.application.scenario import compare, demo_incidents, demo_shift
from peremarshrut.domain.graph import path_for
from peremarshrut.domain.models import Incident, RuleViolation
from peremarshrut.domain.planning import greedy, validate_plan
from peremarshrut.domain.simulation import advance, apply_incident


def test_bridge_closes_both_directions_and_changes_travel_time():
    shift = demo_shift()
    before = path_for(shift.city, shift.closed, "west_n", "east_n")
    assert before and before.minutes == 8
    apply_incident(shift, Incident("close_road", 0, "northern_bridge"))
    assert set(shift.closed) == {"northern_bridge", "northern_bridge_back"}
    after = path_for(shift.city, shift.closed, "west_n", "east_n")
    assert after and after.minutes > before.minutes
    assert "southern_bridge" in {road.id for road in after.roads}


def test_closure_does_not_instantly_move_vehicle_off_a_bridge():
    shift = demo_shift()
    vehicle = shift.vehicles["V-1"]
    shift.routes = {"V-1": ["ORD-01"]}
    advance(shift, 7)
    assert vehicle.activity and vehicle.activity.road_id == "northern_bridge"
    apply_incident(shift, Incident("close_road", 7, "northern_bridge"))
    assert vehicle.position == "west_n"
    advance(shift, 13)
    assert vehicle.position == "east_n"
    assert "ORD-01" not in shift.deliveries


def test_underway_cargo_cannot_be_reassigned_after_breakdown():
    shift = demo_shift()
    shift.routes = greedy(shift).routes
    advance(shift, 8)
    cargo = shift.vehicles["V-1"].onboard.copy()
    assert cargo
    apply_incident(shift, Incident("breakdown", 8, "V-1"))
    replacement = greedy(shift)
    assert all(replacement.unassigned[item] == "stranded_cargo" for item in cargo)
    for route in replacement.routes.values():
        assert not set(route).intersection(cargo)
    with pytest.raises(RuleViolation):
        validate_plan(shift, {"V-2": [cargo[0]]})


def test_shared_validator_rejects_duplicate_and_overweight_batch():
    shift = demo_shift()
    with pytest.raises(RuleViolation):
        validate_plan(shift, {"V-1": ["ORD-01"], "V-2": ["ORD-01"]})
    with pytest.raises(RuleViolation):
        validate_plan(shift, {"V-1": list(shift.orders)})


def test_first_route_projection_agrees_with_simulated_arrivals():
    shift = demo_shift()
    plan = greedy(shift)
    shift.routes = plan.routes
    advance(shift, 125)
    expected = {stop.order_id: stop.arrival for stops in plan.stops.values() for stop in stops}
    assert {item: delivery.arrival for item, delivery in shift.deliveries.items()} == expected
    assert sum(vehicle.meters for vehicle in shift.vehicles.values()) == plan.projected_meters


def test_fixed_replay_is_reproducible_without_clock_benchmarks():
    source = demo_shift()
    original = deepcopy(source)

    def replay():
        runs = compare(source, demo_incidents(), ["keep", "local", "global"])["runs"]
        return {
            key: {k: v for k, v in run.items() if k != "planning_ms"} for key, run in runs.items()
        }

    first = replay()
    assert first == replay()
    assert source == original
    assert all(run["orders"] == 31 for run in first.values())
    assert first["keep"]["reassigned"] == 0
    assert first["global"]["reassigned"] > 0


@pytest.mark.solver
def test_real_optimizer_returns_valid_plan_with_loaded_cargo():
    pytest.importorskip("ortools")
    shift = demo_shift()
    shift.routes = greedy(shift).routes
    apply_incident(shift, Incident("close_road", 20, "northern_bridge"))
    plan = optimize(shift, time_limit_ms=500)
    assert set(plan.routes).issubset(shift.vehicles)
    assert plan == validate_plan(shift, plan.routes)
    assert any(plan.stops.values())
