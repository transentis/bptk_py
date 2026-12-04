from types import SimpleNamespace

import pytest

from BPTK_Py.scenariomanager.run_context import RunContext, build_run_context


def _scenario():
    return SimpleNamespace(model=None, name="base", starttime=0.0, stoptime=10.0, dt=1.0,
                           constants={"c": 1.0, "d": 2.0}, points={"tbl": [[0, 1]]})


def test_without_settings_the_context_holds_the_scenario():
    context = build_run_context(_scenario())
    assert context.runspecs == (0.0, 10.0, 1.0)
    assert context.constants == {"c": 1.0, "d": 2.0}
    assert context.points == {"tbl": [[0, 1]]}
    assert context.scenario_name == "base"


def test_settings_win_over_the_scenario():
    context = build_run_context(_scenario(), {"constants": {"c": 5.0}, "points": {"tbl": [[0, 7]]},
                                              "runspecs": {"stoptime": 3.0}})
    assert context.constants == {"c": 5.0, "d": 2.0}
    assert context.points == {"tbl": [[0, 7]]}
    assert context.runspecs == (0.0, 3.0, 1.0)


def test_neither_the_scenario_nor_the_settings_change():
    scenario = _scenario()
    settings = {"constants": {"c": 5.0}}
    context = build_run_context(scenario, settings)
    context.constants["e"] = 9.0
    assert scenario.constants == {"c": 1.0, "d": 2.0}
    assert settings == {"constants": {"c": 5.0}}


def test_a_context_cannot_be_reassigned():
    with pytest.raises(AttributeError):
        RunContext(0.0, 1.0, 1.0).dt = 2.0


def _timed_model():
    from BPTK_Py import Model
    model = Model(starttime=0.0, stoptime=3.0, dt=1.0, name="timed")
    model.constant("orders").equation = 1.0
    return model


def _step_settings(value):
    return {"sm": {"base": {"constants": {"orders": value}}}}


def _orders_at(model, context, times):
    with model.running(context):
        return [model.memoize("orders", t) for t in times]


def test_a_constant_a_step_sets_answers_for_the_time_asked_about():
    """What a delay needs: asking about a past step gives the value in effect then."""
    from BPTK_Py.scenariomanager.run_context import scenario_snapshot, session_context
    model = _timed_model()
    snapshot = scenario_snapshot(SimpleNamespace(model=None, name="base", constants={}, points={}, starttime=0.0, stoptime=3.0, dt=1.0))
    log = {"0.0": _step_settings(8.0), "2.0": _step_settings(20.0)}
    context = session_context(snapshot, log, "sm", "base", 3.0)
    assert _orders_at(model, context, [0.0, 1.0, 2.0, 3.0]) == [8.0, 8.0, 20.0, 20.0]


def test_before_the_first_step_that_sets_it_a_constant_is_what_the_session_began_with():
    from BPTK_Py.scenariomanager.run_context import scenario_snapshot, session_context
    model = _timed_model()
    snapshot = scenario_snapshot(SimpleNamespace(model=None, name="base", constants={}, points={}, starttime=0.0, stoptime=3.0, dt=1.0))
    context = session_context(snapshot, {"2.0": _step_settings(20.0)}, "sm", "base", 3.0)
    assert _orders_at(model, context, [1.0, 2.0]) == [1.0, 20.0]
    began = scenario_snapshot(SimpleNamespace(model=None, name="base", constants={"orders": 4.0}, points={}, starttime=0.0, stoptime=3.0, dt=1.0))
    context = session_context(began, {"2.0": _step_settings(20.0)}, "sm", "base", 3.0)
    assert _orders_at(model, context, [1.0, 2.0]) == [4.0, 20.0]


def test_the_same_step_set_twice_is_a_correction():
    from BPTK_Py.scenariomanager.run_context import scenario_snapshot, session_context
    snapshot = scenario_snapshot(SimpleNamespace(model=None, name="base", constants={}, points={}, starttime=0.0, stoptime=3.0, dt=1.0))
    context = session_context(snapshot, {"1.0": _step_settings(8.0), 1.0: _step_settings(9.0)}, "sm", "base", 3.0)
    assert context.timed_constants == {"orders": [(1.0, 9.0)]}
