"""The values a run uses, and where each comes from.

A value comes from the model - the modeller's default -, from a base value of the scenario
manager, from the scenario, from a session or from one step of it. Every way into a run is
checked on both engines: the value the run used, and that the scenario and the model still
hold what they held before - a run reads them and never writes them.

A cell that is wrong today is marked `xfail(strict=True)` with what is wrong in it, so that
the fix turns it into a failure until the mark is taken away.
"""

import json

import numpy as np
import pytest

import BPTK_Py
from BPTK_Py import sd_functions as sd
from BPTK_Py.exceptions import ScenarioValueError

SM = "sm"
SERVER = pytest.mark.requires_extra("server")
EQUATIONS = ["c", "out", "s"]

# The model's defaults
CONSTANT, TABLE, RUNSPECS = 1.0, 100.0, {"starttime": 0.0, "stoptime": 5.0, "dt": 1.0}

MODEL_SOURCE = '''
from BPTK_Py import Model
from BPTK_Py import sd_functions as sd


class simulation_model(Model):
    def __init__(self):
        super().__init__(starttime=0.0, stoptime=5.0, dt=1.0, name="values")
        self.constant("c").equation = 1.0
        self.points["tbl"] = [[0.0, 100.0], [10.0, 100.0]]
        self.converter("out").equation = sd.lookup(sd.time(), "tbl")
        stock, flow = self.stock("s"), self.flow("f")
        stock.initial_value = 0.0
        flow.equation = self.constants["c"]
        stock.equation = flow
'''


def _model():
    """`c` a constant, `out` reads the table `tbl`, `s` sums `c`."""
    namespace = {}
    exec(MODEL_SOURCE, namespace)
    return namespace["simulation_model"]()


def _table(value):
    return [[0.0, value], [10.0, value]]


def _registered(registration, tmp_path, scenario, base_constants=None, base_points=None, configuration=None):
    """A bptk with one scenario, `base`, registered with the SD DSL or from a scenario file."""
    configuration = dict(configuration or {})
    base_constants, base_points = base_constants or {}, base_points or {}
    if registration == "dsl":
        configuration.setdefault("scenario_storage", str(tmp_path / "no_scenarios"))
        bptk = BPTK_Py.bptk(configuration=configuration)
        bptk.register_scenario_manager(
            {SM: {"model": _model(), "base_constants": base_constants, "base_points": base_points}})
        bptk.register_scenarios({"base": scenario}, SM)
        return bptk
    storage = tmp_path / "scenarios"
    storage.mkdir()
    models = tmp_path / "value_models"
    models.mkdir()
    (models / "values_model.py").write_text(MODEL_SOURCE)
    (storage / "values.json").write_text(json.dumps(
        {SM: {"model": "value_models/values_model", "base_constants": base_constants,
              "base_points": base_points, "scenarios": {"base": scenario}}}))
    configuration["scenario_storage"] = str(storage)
    return BPTK_Py.bptk(configuration=configuration)


def _model_holds_its_defaults(model):
    assert model.equations["c"](0.0) == CONSTANT, "the model's constant was overwritten"
    assert model.points["tbl"] == _table(TABLE), "the model's table was overwritten"
    assert {spec: getattr(model, spec) for spec in RUNSPECS} == RUNSPECS, "the model's runspecs were overwritten"


def _scenario_holds(scenario, constants, points, runspecs):
    assert dict(scenario.constants) == constants, "the scenario's constants were overwritten"
    assert dict(scenario.points) == points, "the scenario's tables were overwritten"
    assert {spec: getattr(scenario, spec) for spec in runspecs} == runspecs, "the scenario's runspecs were overwritten"


# ── run_scenarios ───────────────────────────────────────────────────────────────────

def _value(df, kind):
    """What a run used for `kind`, read off its results."""
    return {"constant": lambda: df["c"].iloc[-1], "table": lambda: df["out"].iloc[-1],
            "starttime": lambda: df.index[0], "stoptime": lambda: df.index[-1],
            "dt": lambda: df.index[1] - df.index[0]}[kind]()


# kind, source: (scenario, base constants, base points), the value the run has to use
RUN_CELLS = {
    ("constant", "model"): (({}, {}, {}), CONSTANT),
    ("constant", "base"): (({}, {"c": 2.0}, {}), 2.0),
    ("constant", "scenario"): (({"constants": {"c": 3.0}}, {"c": 2.0}, {}), 3.0),
    ("table", "model"): (({}, {}, {}), TABLE),
    ("table", "base"): (({}, {}, {"tbl": _table(200.0)}), 200.0),
    ("table", "scenario"): (({"points": {"tbl": _table(300.0)}}, {}, {"tbl": _table(200.0)}), 300.0),
    ("starttime", "model"): (({}, {}, {}), 0.0),
    ("starttime", "scenario"): (({"runspecs": {"starttime": 2.0}}, {}, {}), 2.0),
    ("stoptime", "model"): (({}, {}, {}), 5.0),
    ("stoptime", "scenario"): (({"runspecs": {"stoptime": 3.0}}, {}, {}), 3.0),
    ("dt", "model"): (({}, {}, {}), 1.0),
    ("dt", "scenario"): (({"runspecs": {"dt": 0.5}}, {}, {}), 0.5),
}

def _run_params():
    params = []
    for registration in ("dsl", "file"):
        for backend in ("python", "rust"):
            for kind, source in RUN_CELLS:
                cell = (registration, backend, kind, source)
                marks = [pytest.mark.requires_rust] if backend == "rust" else []
                params.append(pytest.param(*cell, marks=marks, id="-".join(cell)))
    return params


@pytest.mark.parametrize("registration, backend, kind, source", _run_params())
def test_a_run_uses_the_value_of_its_source(tmp_path, registration, backend, kind, source):
    (scenario, base_constants, base_points), expected = RUN_CELLS[(kind, source)]
    bptk = _registered(registration, tmp_path, scenario, base_constants, base_points)
    df = bptk.run_scenarios(scenarios=["base"], scenario_managers=[SM], equations=EQUATIONS, backend=backend)
    assert _value(df, kind) == expected


@pytest.mark.parametrize("registration, backend, kind, source", _run_params())
def test_a_run_leaves_scenario_and_model_as_they_were(tmp_path, registration, backend, kind, source):
    (scenario, base_constants, base_points), _ = RUN_CELLS[(kind, source)]
    bptk = _registered(registration, tmp_path, scenario, base_constants, base_points)
    bptk.run_scenarios(scenarios=["base"], scenario_managers=[SM], equations=EQUATIONS, backend=backend)
    registered = bptk.get_scenario(SM, "base")
    runspecs = {**RUNSPECS, **scenario.get("runspecs", {})}
    _scenario_holds(registered, {**base_constants, **scenario.get("constants", {})},
                    {**base_points, **scenario.get("points", {})}, runspecs)
    _model_holds_its_defaults(registered.model)


# ── Sessions ────────────────────────────────────────────────────────────────────────

# The scenario sets 3 and 300; a session 4 and 400, a step 5 and 500 from the second step on
SESSION_SCENARIO = {"constants": {"c": 3.0}, "points": {"tbl": _table(300.0)}}
SESSION_VALUES = {"constant": ("constants", "c", "c", 4.0, 5.0),
                  "table": ("points", "tbl", "out", _table(400.0), _table(500.0))}
SESSION_EXPECTED = {("constant", "scenario"): [3.0, 3.0, 3.0], ("constant", "session"): [4.0, 4.0, 4.0],
                    ("constant", "step"): [3.0, 5.0, 5.0], ("table", "scenario"): [300.0, 300.0, 300.0],
                    ("table", "session"): [400.0, 400.0, 400.0], ("table", "step"): [300.0, 500.0, 500.0]}


def _settings(kind, value):
    group, name = SESSION_VALUES[kind][:2]
    return {SM: {"base": {group: {name: value}}}}


def _session_inputs(kind, source):
    """The settings of begin_session and of the second step."""
    _, _, _, session, step = SESSION_VALUES[kind]
    return (_settings(kind, session) if source == "session" else {},
            _settings(kind, step) if source == "step" else None)


def _session_params(restores=(False, True)):
    params = []
    for backend in ("python", "rust"):
        for restore in restores:
            for kind, source in SESSION_EXPECTED:
                cell = (backend, restore, kind, source)
                marks = [pytest.mark.requires_rust] if backend == "rust" else []
                params.append(pytest.param(*cell, marks=marks, id="-".join(
                    (backend, "restored" if restore else "in-memory", kind, source))))
    return params


def _server(tmp_path, restore, configuration=None):
    from BPTK_Py import FileAdapter
    from BPTK_Py.server import BptkServer
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    return BptkServer(__name__, lambda: _registered("dsl", tmp_path, SESSION_SCENARIO, configuration=configuration),
                      external_state_adapter=FileAdapter(compress=True, path=str(state)),
                      externalize_state_completely=restore)


def _post(client, path, content):
    response = client.post(path, data=json.dumps(content), content_type="application/json")
    try:
        return response.status_code, json.loads(response.data)
    except ValueError:
        return response.status_code, response.data.decode()


@SERVER
@pytest.mark.parametrize("backend, restore, kind, source", _session_params())
def test_a_session_uses_the_value_of_its_source(tmp_path, backend, restore, kind, source):
    """Through the server: in memory, and restored from the external state at every request."""
    begin, step = _session_inputs(kind, source)
    column = SESSION_VALUES[kind][2]
    client = _server(tmp_path, restore).test_client()
    _, started = _post(client, "/start-instance", {})
    instance = started["instance_uuid"]
    status, _ = _post(client, "{}/begin-session".format(instance),
                      {"scenario_managers": [SM], "scenarios": ["base"], "equations": EQUATIONS,
                       "settings": begin, "backend": backend})
    assert status == 200
    values = []
    for number in range(3):
        settings = step if number == 1 and step else {}
        status, result = _post(client, "{}/run-step".format(instance), {"settings": settings, "flatResults": False})
        assert status == 200
        values.extend(result[SM]["base"][column].values())
    assert values == SESSION_EXPECTED[(kind, source)]


def _snapshot(scenario):
    """What a scenario and its model hold, by part."""
    import copy
    model = scenario.model
    return {"the scenario's constants": copy.deepcopy(dict(scenario.constants)),
            "the scenario's tables": copy.deepcopy(dict(scenario.points)),
            "the scenario's runspecs": {spec: getattr(scenario, spec) for spec in RUNSPECS},
            "the model's constant": model.equations["c"](0.0),
            "the model's tables": copy.deepcopy(dict(model.points)),
            "the model's runspecs": {spec: getattr(model, spec) for spec in RUNSPECS}}


def _changed(before, after):
    return [part for part in before if before[part] != after[part]]


@pytest.mark.parametrize("backend, restore, kind, source", _session_params(restores=(False,)))
def test_a_session_leaves_scenario_and_model_as_they_were(tmp_path, backend, restore, kind, source):
    begin, step = _session_inputs(kind, source)
    bptk = _registered("dsl", tmp_path, SESSION_SCENARIO)
    registered = bptk.get_scenario(SM, "base")
    before = _snapshot(registered)
    bptk.begin_session(["base"], [SM], settings=begin, equations=EQUATIONS, backend=backend)
    bptk.run_step()
    bptk.run_step(settings=step)
    bptk.end_session()
    assert _changed(before, _snapshot(registered)) == []


def _after_session_params():
    params = []
    for session_backend in ("python", "rust"):
        for run_backend in ("python", "rust"):
            for kind in SESSION_VALUES:
                for source in ("session", "step"):
                    cell = (session_backend, run_backend, kind, source)
                    marks = [pytest.mark.requires_rust] if "rust" in cell else []
                    params.append(pytest.param(*cell, marks=marks, id="{}-session-then-{}-{}-{}".format(*cell)))
    return params


@pytest.mark.parametrize("session_backend, run_backend, kind, source", _after_session_params())
def test_after_a_session_a_run_uses_the_defaults(tmp_path, session_backend, run_backend, kind, source):
    begin, step = _session_inputs(kind, source)
    bptk = _registered("dsl", tmp_path, {})
    bptk.begin_session(["base"], [SM], settings=begin, equations=EQUATIONS, backend=session_backend)
    bptk.run_step()
    bptk.run_step(settings=step)
    bptk.end_session()
    df = bptk.run_scenarios(scenarios=["base"], scenario_managers=[SM], equations=EQUATIONS, backend=run_backend)
    assert _value(df, kind) == {"constant": CONSTANT, "table": TABLE}[kind]


@pytest.mark.parametrize("session_backend, run_backend, kind, source", _after_session_params())
def test_a_second_session_starts_from_the_defaults(tmp_path, session_backend, run_backend, kind, source):
    """The first session on `session_backend`, the second on `run_backend`; the scenario sets
    nothing, so what the second one starts with is the model's."""
    begin, step = _session_inputs(kind, source)
    column = SESSION_VALUES[kind][2]
    bptk = _registered("dsl", tmp_path, {})
    bptk.begin_session(["base"], [SM], settings=begin, equations=EQUATIONS, backend=session_backend)
    bptk.run_step()
    bptk.run_step(settings=step)
    bptk.end_session()
    bptk.begin_session(["base"], [SM], equations=EQUATIONS, backend=run_backend)
    first = bptk.run_step()
    assert list(first[SM]["base"][column].values()) == [{"constant": CONSTANT, "table": TABLE}[kind]]


# ── The start of a session ──────────────────────────────────────────────────────────

def _first_steps(bptk, backend, **arguments):
    """The times of the first two steps of a session."""
    bptk.begin_session(["base"], [SM], equations=EQUATIONS, backend=backend, **arguments)
    return [next(iter(bptk.run_step()[SM]["base"]["c"])) for _ in range(2)]


@pytest.mark.parametrize("backend", [pytest.param("python"), pytest.param("rust", marks=pytest.mark.requires_rust)])
class TestSessionStart:
    """A session starts at its scenarios' start time unless told a later one."""

    def test_at_a_negative_start_time_of_the_scenario(self, tmp_path, backend):
        bptk = _registered("dsl", tmp_path, {"runspecs": {"starttime": -2.0}})
        assert _first_steps(bptk, backend) == [-2.0, -1.0]

    def test_at_the_scenarios_start_time_for_none(self, tmp_path, backend):
        bptk = _registered("dsl", tmp_path, {"runspecs": {"starttime": 2.0}})
        assert _first_steps(bptk, backend, starttime=None) == [2.0, 3.0]

    def test_at_the_scenarios_start_time_without_one_given(self, tmp_path, backend):
        bptk = _registered("dsl", tmp_path, {"runspecs": {"starttime": 2.0}})
        bptk.begin_session(["base"], [SM], equations=EQUATIONS, backend=backend)
        assert bptk.session_state["step"] == 2.0
        assert next(iter(bptk.run_step()[SM]["base"]["c"])) == 2.0

    @pytest.mark.allow_rust_unused
    def test_never_before_the_scenarios_start_time(self, tmp_path, backend):
        bptk = _registered("dsl", tmp_path, {"runspecs": {"starttime": 2.0}})
        with pytest.raises(ScenarioValueError, match="cannot start at 1.0"):
            bptk.begin_session(["base"], [SM], equations=EQUATIONS, backend=backend, starttime=1.0)

    @pytest.mark.allow_rust_unused
    def test_never_between_two_steps_of_the_scenario(self, tmp_path, backend):
        bptk = _registered("dsl", tmp_path, {})
        with pytest.raises(ScenarioValueError, match="cannot start at 1.5"):
            bptk.begin_session(["base"], [SM], equations=EQUATIONS, backend=backend, starttime=1.5)


@pytest.mark.parametrize("backend", [pytest.param("python"), pytest.param("rust", marks=pytest.mark.requires_rust)])
class TestSessionDt:
    """A session steps by its scenarios' dt unless told a multiple of it."""

    def test_by_the_scenarios_dt_without_one_given(self, tmp_path, backend):
        bptk = _registered("dsl", tmp_path, {"runspecs": {"dt": 0.5}})
        assert _first_steps(bptk, backend) == [0.0, 0.5]

    def test_by_a_multiple_of_it_given(self, tmp_path, backend):
        bptk = _registered("dsl", tmp_path, {"runspecs": {"dt": 0.5}})
        assert _first_steps(bptk, backend, dt=1.0) == [0.0, 1.0]

    @pytest.mark.allow_rust_unused
    @pytest.mark.parametrize("dt", [1.0, 0.0])
    def test_never_by_what_is_no_multiple_of_it(self, tmp_path, backend, dt):
        bptk = _registered("dsl", tmp_path, {"runspecs": {"dt": 2.0}})
        with pytest.raises(ScenarioValueError, match="cannot step by {}".format(dt)):
            bptk.begin_session(["base"], [SM], equations=EQUATIONS, backend=backend, dt=dt)


@pytest.mark.parametrize("backend", [pytest.param("python"), pytest.param("rust", marks=pytest.mark.requires_rust)])
def test_a_session_starts_at_a_later_start_time_given(tmp_path, backend):
    bptk = _registered("dsl", tmp_path, {})
    assert _first_steps(bptk, backend, starttime=2.0) == [2.0, 3.0]


# ── A session keeps the scenario it began with ──────────────────────────────────────

@pytest.mark.parametrize("backend", [pytest.param("python"), pytest.param("rust", marks=pytest.mark.requires_rust)])
def test_a_change_to_the_scenario_does_not_reach_a_running_session(tmp_path, backend):
    bptk = _registered("dsl", tmp_path, {"constants": {"c": 3.0}})
    bptk.begin_session(["base"], [SM], equations=EQUATIONS, backend=backend)
    bptk.run_step()
    bptk.get_scenario(SM, "base").constants["c"] = 7.0
    assert list(bptk.run_step()[SM]["base"]["c"].values()) == [3.0]


# ── A changed scenario ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("backend", [
    pytest.param("python"),
    pytest.param("rust", marks=pytest.mark.requires_rust)])
def test_a_run_uses_the_scenario_as_it_is_now(tmp_path, backend):
    bptk = _registered("dsl", tmp_path, {"constants": {"c": 3.0}})
    bptk.run_scenarios(scenarios=["base"], scenario_managers=[SM], equations=EQUATIONS, backend=backend)
    bptk.get_scenario(SM, "base").constants["c"] = 7.0
    df = bptk.run_scenarios(scenarios=["base"], scenario_managers=[SM], equations=EQUATIONS, backend=backend)
    assert _value(df, "constant") == 7.0


# ── /run ────────────────────────────────────────────────────────────────────────────

RUN_REQUEST = {"constant": ("constants", "c", 6.0, "c", 6.0),
               "table": ("points", "tbl", _table(600.0), "out", 600.0),
               "stoptime": ("runspecs", "stoptime", 3.0, "c", 3.0)}


def _run_request(client, settings):
    query = {"scenario_managers": [SM], "scenarios": ["base"], "equations": EQUATIONS}
    if settings is not None:
        query["settings"] = {SM: {"base": settings}}
    return _post(client, "/run", query)


def _run_result(result, kind, column):
    series = result[SM]["base"]["equations"][column]
    return float(list(series)[-1]) if kind == "stoptime" else list(series.values())[-1]


def _run_server(tmp_path, backend):
    from BPTK_Py.server import BptkServer
    return BptkServer(__name__, lambda: _registered("dsl", tmp_path, {}, configuration={"default_backend": backend}))


def _request_params():
    params = []
    for backend in ("python", "rust"):
        for kind in RUN_REQUEST:
            marks = [pytest.mark.requires_rust] if backend == "rust" else []
            params.append(pytest.param(backend, kind, marks=marks, id="{}-{}".format(backend, kind)))
    return params


@SERVER
@pytest.mark.parametrize("backend, kind", _request_params())
def test_run_uses_the_settings_of_the_request(tmp_path, backend, kind):
    group, name, value, column, expected = RUN_REQUEST[kind]
    status, result = _run_request(_run_server(tmp_path, backend).test_client(), {group: {name: value}})
    assert status == 200
    assert _run_result(result, kind, column) == expected


@SERVER
@pytest.mark.parametrize("backend, kind", _request_params())
def test_run_settings_end_with_the_request(tmp_path, backend, kind):
    group, name, value, column, _ = RUN_REQUEST[kind]
    client = _run_server(tmp_path, backend).test_client()
    _run_request(client, {group: {name: value}})
    status, result = _run_request(client, None)
    assert status == 200
    assert _run_result(result, kind, column) == {"constant": CONSTANT, "table": TABLE, "stoptime": 5.0}[kind]


# ── Values refused ──────────────────────────────────────────────────────────────────

NOT_A_NUMBER = {"constant": {"constants": {"c": "2.0"}}, "table": {"points": {"tbl": "[[0.0, 2.0]]"}}}
UNKNOWN = {"constant": {"constants": {"cc": 2.0}}, "table": {"points": {"tbll": _table(2.0)}}}


def _entry_params(wrong):
    params = []
    for entry in ("registration", "begin_session", "run_step", "/run"):
        for backend in ("python", "rust"):
            for kind in ("constant", "table"):
                cell = (entry, backend, kind)
                marks = [pytest.mark.requires_rust] if backend == "rust" else []
                if entry == "/run":
                    marks.append(SERVER)
                if wrong(*cell):
                    marks.append(pytest.mark.xfail(strict=True, reason=wrong(*cell)))
                params.append(pytest.param(*cell, marks=marks, id="-".join(cell).replace("/", "")))
    return params


def _refused(tmp_path, entry, backend, settings):
    """Hand `settings` to `entry`: an error naming the value, or a 400 from the server."""
    if entry == "/run":
        status, result = _run_request(_run_server(tmp_path, backend).test_client(), settings)
        assert status == 400, result
        return result["error"]
    try:
        if entry == "registration":
            bptk = _registered("dsl", tmp_path, settings)
            bptk.run_scenarios(scenarios=["base"], scenario_managers=[SM], equations=EQUATIONS, backend=backend)
        elif entry == "begin_session":
            bptk = _registered("dsl", tmp_path, {})
            bptk.begin_session(["base"], [SM], equations=EQUATIONS, backend=backend,
                               settings={SM: {"base": settings}})
        else:
            bptk = _registered("dsl", tmp_path, {})
            bptk.begin_session(["base"], [SM], equations=EQUATIONS, backend=backend)
            bptk.run_step(settings={SM: {"base": settings}})
    except ScenarioValueError as error:
        return str(error)
    pytest.fail("{} took {}".format(entry, settings))


@pytest.mark.allow_rust_unused
@pytest.mark.parametrize("entry, backend, kind", _entry_params(lambda entry, backend, kind: None))
def test_constants_and_tables_take_numbers_only(tmp_path, entry, backend, kind):
    message = _refused(tmp_path, entry, backend, NOT_A_NUMBER[kind])
    assert "number" in message or "numeric" in message


@pytest.mark.allow_rust_unused
@pytest.mark.parametrize("entry, backend, kind", _entry_params(lambda entry, backend, kind: None))
def test_an_unknown_name_is_refused_with_the_name_it_may_mean(tmp_path, entry, backend, kind):
    message = _refused(tmp_path, entry, backend, UNKNOWN[kind])
    assert "'c'" in message if kind == "constant" else "'tbl'" in message


BACKENDS = [pytest.param("python"), pytest.param("rust", marks=pytest.mark.requires_rust)]


def _bptk_of(model, scenario):
    bptk = BPTK_Py.bptk()
    bptk.register_scenario_manager({SM: {"model": model}})
    bptk.register_scenarios({"base": scenario}, SM)
    return bptk


@pytest.mark.allow_rust_unused
@pytest.mark.parametrize("backend", BACKENDS)
def test_an_arrayed_element_is_refused_with_its_cells(backend):
    model = BPTK_Py.Model(starttime=0.0, stoptime=2.0, dt=1.0, name="arrayed")
    model.constant("price").setup_vector(2, [1.0, 2.0])
    bptk = _bptk_of(model, {"constants": {"price": 3.0}})
    with pytest.raises(ScenarioValueError, match=r"'price\[0\]', 'price\[1\]'"):
        bptk.run_scenarios(scenarios=["base"], scenario_managers=[SM], equations=["price"], backend=backend)


@pytest.mark.allow_rust_unused
@pytest.mark.parametrize("backend", BACKENDS)
def test_an_unknown_name_with_nothing_close_is_refused_without_a_suggestion(tmp_path, backend):
    bptk = _registered("dsl", tmp_path, {"constants": {"unrelated": 2.0}})
    with pytest.raises(ScenarioValueError, match=r"does not have\.$"):
        bptk.run_scenarios(scenarios=["base"], scenario_managers=[SM], equations=EQUATIONS, backend=backend)


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_table_only_the_scenario_supplies_is_read(backend):
    model = BPTK_Py.Model(starttime=0.0, stoptime=2.0, dt=1.0, name="supplied")
    model.converter("out").equation = sd.lookup(sd.time(), "supplied")
    bptk = _bptk_of(model, {"points": {"supplied": _table(5.0)}})
    df = bptk.run_scenarios(scenarios=["base"], scenario_managers=[SM], equations=["out"], backend=backend)
    assert df["out"].tolist() == [5.0, 5.0, 5.0]

    bptk.begin_session(["base"], [SM], equations=["out"], backend=backend)
    bptk.run_step()
    step = bptk.run_step(settings={SM: {"base": {"points": {"supplied": _table(7.0)}}}})
    assert step[SM]["base"]["out"] == {1.0: 7.0}


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_numpy_number_is_taken_as_a_float(tmp_path, backend):
    bptk = _registered("dsl", tmp_path, {"constants": {"c": np.int64(3)}})
    df = bptk.run_scenarios(scenarios=["base"], scenario_managers=[SM], equations=EQUATIONS, backend=backend)
    assert _value(df, "constant") == 3.0


# ── export_scenarios ────────────────────────────────────────────────────────────────

def test_export_leaves_the_interactive_scenario_as_it_was(tmp_path):
    bptk = _registered("dsl", tmp_path, {})
    registered = bptk.get_scenario(SM, "base")
    before = _snapshot(registered)
    bptk.export_scenarios(SM, scenarios=["base"], equations=["c"], interactive_scenario="base",
                          interactive_equations=["c"], interactive_settings={"c": (1, 4, 1)})
    assert _changed(before, _snapshot(registered)) == []
