"""Integration tests for the Rust execution backend via bptk.run_scenarios().

Tests that backend="rust" produces identical results to backend="python"
through the full BPTK scenario pipeline.
"""

import importlib
import os

import pytest
import pandas as pd
from pandas._testing import assert_frame_equal

from BPTK_Py import Model, RustBackendError, ScenarioValueError
import BPTK_Py
import BPTK_Py.logger.logger as logmod
from BPTK_Py.sddsl import functions as sd
from BPTK_Py.scenariorunners.sd_runner import SdRunner
from tests.helpers.log_helpers import clear_log, read_log
from tests.helpers.arrayed_fixtures import build_matrix_model, build_workforce_model


# ---------------------------------------------------------------------------
# Model builders + fixtures
#
# The builder functions return fresh bptk instances on every call so the
# step-by-step interleaved parity tests (TestRunStepInterleavedParity below)
# can stand up two independent engines for Python and Rust. The fixtures wrap
# them for the existing run_scenarios / simulate / plot_scenarios tests, which
# only need one bptk instance per test.
# ---------------------------------------------------------------------------

def _build_simple_bptk():
    """Simple stock + flow + constant model with two scenarios."""
    model = Model(starttime=1, stoptime=10, dt=1, name="simple")

    stock = model.stock("stock")
    flow = model.flow("flow")
    constant = model.constant("constant")

    stock.initial_value = 0.0
    stock.equation = flow
    flow.equation = constant
    constant.equation = 1.0

    bptk = BPTK_Py.bptk()
    bptk.register_scenario_manager({"mgr": {"model": model}})
    bptk.register_scenarios(
        scenarios={
            "base": {"constants": {"constant": 1.0}},
            "double": {"constants": {"constant": 2.0}},
        },
        scenario_manager="mgr",
    )
    return bptk


def _build_sir_bptk():
    """SIR epidemic model."""
    model = Model(starttime=0, stoptime=20, dt=0.25, name="SIR")

    susceptible = model.stock("susceptible")
    infected = model.stock("infected")
    recovered = model.stock("recovered")
    infection = model.flow("infection")
    recovery = model.flow("recovery")
    contact_rate = model.constant("contact_rate")
    transmission_prob = model.constant("transmission_prob")
    duration = model.constant("duration")

    susceptible.initial_value = 990.0
    infected.initial_value = 10.0
    recovered.initial_value = 0.0

    susceptible.equation = -infection
    infected.equation = infection - recovery
    recovered.equation = recovery

    infection.equation = contact_rate * transmission_prob * susceptible * infected
    recovery.equation = infected / duration

    contact_rate.equation = 10.0
    transmission_prob.equation = 0.001
    duration.equation = 5.0

    bptk = BPTK_Py.bptk()
    bptk.register_scenario_manager({"sir_mgr": {"model": model}})
    bptk.register_scenarios(
        scenarios={
            "base": {},
            "high_contact": {"constants": {"contact_rate": 20.0}},
        },
        scenario_manager="sir_mgr",
    )
    return bptk


def _build_lookup_bptk():
    """Model with a graphical function (lookup table)."""
    model = Model(starttime=0, stoptime=10, dt=1, name="lookup_test")

    stock = model.stock("stock")
    flow = model.flow("flow")
    rate = model.converter("rate")

    stock.initial_value = 0.0
    stock.equation = flow
    flow.equation = rate
    model.points["rate_table"] = [[0, 1], [5, 5], [10, 2]]
    rate.equation = sd.lookup(sd.time(), "rate_table")

    bptk = BPTK_Py.bptk()
    bptk.register_scenario_manager({"lookup_mgr": {"model": model}})
    bptk.register_scenarios(
        scenarios={
            "base": {},
            "new_table": {
                "points": {"rate_table": [[0, 10], [5, 10], [10, 10]]}
            },
        },
        scenario_manager="lookup_mgr",
    )
    return bptk


def _build_dotted_module_bptk():
    """Beergame-style Module-namespaced element names (`Retailer.inventory`).

    Two Module instances cross-reference each other (Wholesaler.outgoing reads
    Retailer.order) so the test exercises the dotted-name resolution path the
    beergame server integration depends on."""
    from BPTK_Py import Module
    model = Model(starttime=0, stoptime=5, dt=1, name="dotted_module")

    retailer = Module(model=model, name="Retailer")
    wholesaler = Module(model=model, name="Wholesaler")

    inv = retailer.stock("inventory")
    inc = retailer.flow("incoming")
    order = retailer.constant("order")
    inv.initial_value = 100.0
    inv.equation = inc
    inc.equation = order
    order.equation = 5.0

    w_inv = wholesaler.stock("inventory")
    w_out = wholesaler.flow("outgoing")
    w_inv.initial_value = 200.0
    w_inv.equation = -w_out
    w_out.equation = order

    bptk = BPTK_Py.bptk()
    bptk.register_scenario_manager({"chain": {"model": model}})
    bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="chain")
    return bptk


@pytest.fixture
def simple_bptk():
    return _build_simple_bptk()


@pytest.fixture
def sir_bptk():
    return _build_sir_bptk()


@pytest.fixture
def lookup_bptk():
    return _build_lookup_bptk()


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _run_both(bptk, scenario_manager, scenarios, equations, return_format="df"):
    """Run scenarios on both backends and return (python_result, rust_result)."""
    # Reset model cache between runs to avoid stale state
    for _, mgr in bptk.scenario_manager_factory.scenario_managers.items():
        if hasattr(mgr, 'model') and mgr.model is not None:
            mgr.model.reset_cache()

    py = bptk.run_scenarios(
        scenario_managers=[scenario_manager],
        scenarios=scenarios,
        equations=equations,
        return_format=return_format,
        backend="python",
    )

    # Reset cache again before Rust run
    for _, mgr in bptk.scenario_manager_factory.scenario_managers.items():
        if hasattr(mgr, 'model') and mgr.model is not None:
            mgr.model.reset_cache()

    rust = bptk.run_scenarios(
        scenario_managers=[scenario_manager],
        scenarios=scenarios,
        equations=equations,
        return_format=return_format,
        backend="rust",
    )
    return py, rust


# ---------------------------------------------------------------------------
# Tests: basic pipeline parity
# ---------------------------------------------------------------------------

class TestSimpleModel:
    def test_df_results(self, simple_bptk):
        py, rust = _run_both(simple_bptk, "mgr", ["base"], ["stock", "flow"])
        assert_frame_equal(py, rust)

    def test_json_results(self, simple_bptk):
        py, rust = _run_both(simple_bptk, "mgr", ["base"], ["stock", "flow"], return_format="json")
        assert py == rust

    def test_dict_results(self, simple_bptk):
        py, rust = _run_both(simple_bptk, "mgr", ["base"], ["stock", "flow"], return_format="dict")
        # dict format contains nested dicts with pd.Series — compare via DataFrame
        py_df = pd.DataFrame(py["mgr"]["base"]["equations"])
        rust_df = pd.DataFrame(rust["mgr"]["base"]["equations"])
        assert_frame_equal(py_df, rust_df)

    def test_constant_override(self, simple_bptk):
        """Scenario 'double' overrides constant to 2.0 — stock should grow twice as fast."""
        py, rust = _run_both(simple_bptk, "mgr", ["double"], ["stock", "flow"])
        assert_frame_equal(py, rust)

    def test_multiple_scenarios(self, simple_bptk):
        """Run both scenarios at once — results should match."""
        py, rust = _run_both(simple_bptk, "mgr", ["base", "double"], ["stock"])
        assert_frame_equal(py, rust)


# ---------------------------------------------------------------------------
# Tests: SIR model
# ---------------------------------------------------------------------------

class TestSIRModel:
    def test_sir_base(self, sir_bptk):
        py, rust = _run_both(
            sir_bptk, "sir_mgr", ["base"],
            ["susceptible", "infected", "recovered"]
        )
        assert_frame_equal(py, rust, atol=1e-6)

    def test_sir_constant_override(self, sir_bptk):
        py, rust = _run_both(
            sir_bptk, "sir_mgr", ["high_contact"],
            ["susceptible", "infected", "recovered"]
        )
        assert_frame_equal(py, rust, atol=1e-6)


# ---------------------------------------------------------------------------
# Tests: lookup / points override
# ---------------------------------------------------------------------------

class TestLookupModel:
    def test_lookup_base(self, lookup_bptk):
        py, rust = _run_both(lookup_bptk, "lookup_mgr", ["base"], ["stock", "rate"])
        assert_frame_equal(py, rust)

    def test_points_override(self, lookup_bptk):
        py, rust = _run_both(lookup_bptk, "lookup_mgr", ["new_table"], ["stock", "rate"])
        assert_frame_equal(py, rust)


# ---------------------------------------------------------------------------
# Tests: inline lookup points
# ---------------------------------------------------------------------------

class TestInlineLookupParity:
    def test_inline_lookup_parity(self):
        model = Model(starttime=0, stoptime=10, dt=0.5, name="inline_lookup")
        input_val = model.converter("input_val")
        input_val.equation = sd.time() * 0.5
        output = model.converter("output")
        output.equation = sd.lookup(input_val, [(0, 0), (1, 2), (2, 6), (3, 4), (5, 10)])

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        py, rust = _run_both(bptk, "mgr", ["base"], ["input_val", "output"])
        assert_frame_equal(py, rust)

    def test_inline_lookup_boundary_parity(self):
        model = Model(starttime=0, stoptime=10, dt=1, name="inline_boundary")
        input_val = model.converter("input_val")
        input_val.equation = sd.time() - 2.0
        output = model.converter("output")
        output.equation = sd.lookup(input_val, [(0, 0), (5, 10)])

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        py, rust = _run_both(bptk, "mgr", ["base"], ["input_val", "output"])
        assert_frame_equal(py, rust)

    def test_mixed_inline_and_named_lookup_parity(self):
        model = Model(starttime=0, stoptime=10, dt=0.5, name="mixed_lookup")
        input_val = model.converter("input_val")
        input_val.equation = sd.time() * 0.5

        model.points["named_table"] = [[0, 0], [2, 4], [5, 10]]
        named_out = model.converter("named_out")
        named_out.equation = sd.lookup(input_val, "named_table")

        inline_out = model.converter("inline_out")
        inline_out.equation = sd.lookup(input_val, [(0, 1), (2, 5), (5, 8)])

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        py, rust = _run_both(bptk, "mgr", ["base"], ["input_val", "named_out", "inline_out"])
        assert_frame_equal(py, rust)


# ---------------------------------------------------------------------------
# Tests: runspec overrides
# ---------------------------------------------------------------------------

class TestRunspecOverrides:
    def test_fractional_dt(self):
        model = Model(starttime=0, stoptime=4, dt=0.25, name="frac_dt")
        stock = model.stock("stock")
        flow = model.flow("flow")
        stock.initial_value = 0.0
        stock.equation = flow
        flow.equation = 10.0

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        py, rust = _run_both(bptk, "mgr", ["base"], ["stock"])
        assert_frame_equal(py, rust)

    def test_non_zero_starttime(self):
        model = Model(starttime=5, stoptime=10, dt=1, name="nonzero_start")
        stock = model.stock("stock")
        flow = model.flow("flow")
        stock.initial_value = 100.0
        stock.equation = flow
        flow.equation = 5.0

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        py, rust = _run_both(bptk, "mgr", ["base"], ["stock"])
        assert_frame_equal(py, rust)

    def test_runspec_override_in_scenario(self):
        model = Model(starttime=0, stoptime=10, dt=1, name="runspec_override")
        stock = model.stock("stock")
        flow = model.flow("flow")
        stock.initial_value = 0.0
        stock.equation = flow
        flow.equation = 1.0

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(
            scenarios={"short": {"runspecs": {"stoptime": 5}}},
            scenario_manager="mgr",
        )

        py, rust = _run_both(bptk, "mgr", ["short"], ["stock"])
        assert_frame_equal(py, rust)


# ---------------------------------------------------------------------------
# Tests: Model.simulate() direct API
# ---------------------------------------------------------------------------

class TestModelSimulate:
    def test_simulate_rust(self):
        model = Model(starttime=0, stoptime=5, dt=1, name="direct")
        stock = model.stock("stock")
        flow = model.flow("flow")
        stock.initial_value = 100.0
        stock.equation = flow
        flow.equation = 10.0

        result = model.simulate(["stock", "flow"], backend="rust")
        assert isinstance(result, pd.DataFrame)
        assert result.index.name == "t"
        assert set(result.columns) == {"stock", "flow"}
        assert result.loc[0.0, "stock"] == 100.0
        assert result.loc[5.0, "stock"] == 150.0

    def test_simulate_python(self):
        model = Model(starttime=0, stoptime=5, dt=1, name="direct")
        stock = model.stock("stock")
        flow = model.flow("flow")
        stock.initial_value = 100.0
        stock.equation = flow
        flow.equation = 10.0

        result = model.simulate(["stock", "flow"], backend="python")
        assert isinstance(result, pd.DataFrame)
        assert result.index.name == "t"
        assert result.loc[0.0, "stock"] == 100.0
        assert result.loc[5.0, "stock"] == 150.0

    def test_simulate_parity(self):
        model = Model(starttime=0, stoptime=10, dt=1, name="parity")

        s = model.stock("s")
        f = model.flow("f")
        c = model.constant("c")
        s.initial_value = 0.0
        s.equation = f
        f.equation = c
        c.equation = 3.0

        py = model.simulate(["s", "f"], backend="python")
        model.reset_cache()
        rust = model.simulate(["s", "f"], backend="rust")
        # Ensure same column order before comparison (Rust HashMap is unordered)
        assert_frame_equal(py[sorted(py.columns)], rust[sorted(rust.columns)])

    @pytest.mark.allow_rust_unused
    @pytest.mark.parametrize("backend", ["python", "rust"])
    def test_simulate_an_unknown_equation_raises(self, backend):
        """The engine used to drop a name it did not know without a word, while Python
        raised; both now raise before running, with a suggestion."""
        model = Model(starttime=0, stoptime=2, dt=1, name="typo")
        model.converter("rate").equation = 1.0

        with pytest.raises(KeyError, match="has no equation 'rat'. Did you maybe mean one of 'rate'"):
            model.simulate(["rate", "rat"], backend=backend)

    @pytest.mark.allow_rust_unused
    @pytest.mark.parametrize("backend", ["python", "rust"])
    def test_simulate_an_arrayed_element_names_its_cells(self, backend):
        """An arrayed element holds no values beside its cells. Asked for by its own
        name, Python answered a column of zeros and the engine no column at all."""
        with pytest.raises(KeyError, match="'headcount' is an array and has no values of its own. "
                                           "Did you maybe mean one of 'headcount\\[junior\\]', "
                                           "'headcount\\[mid\\]', 'headcount\\[senior\\]'\\?"):
            build_workforce_model().simulate(["total_cost", "headcount"], backend=backend)

    @pytest.mark.allow_rust_unused
    def test_simulate_a_long_array_names_five_cells(self):
        model = Model(starttime=0, stoptime=1, dt=1, name="long")
        model.constant("weights").setup_vector(7, 1.0)

        with pytest.raises(KeyError, match="'weights\\[4\\]' and 2 more\\?"):
            model.simulate(["weights"])

    def test_simulate_an_unknown_equation_in_an_empty_model(self):
        model = Model(starttime=0, stoptime=2, dt=1, name="empty")

        with pytest.raises(KeyError) as error:
            model.simulate(["rate"])
        assert "Did you maybe mean" not in str(error.value)

    def test_biflow_simulate_api(self):
        """Biflow works through model.simulate() API too."""
        model = Model(starttime=0, stoptime=5, dt=0.5, name="biflow_simulate")
        stock = model.stock("stock")
        bf = model.biflow("bf")
        stock.initial_value = 50.0
        stock.equation = bf
        bf.equation = -5.0

        py = model.simulate(["stock", "bf"], backend="python")
        model.reset_cache()
        rust = model.simulate(["stock", "bf"], backend="rust")
        assert_frame_equal(
            py[sorted(py.columns)], rust[sorted(rust.columns)], atol=1e-10
        )


# ---------------------------------------------------------------------------
# Tests: fallback behaviour
# ---------------------------------------------------------------------------

@pytest.mark.allow_rust_unused
class TestRustBackendRefusal:
    """A model that cannot run on the engine raises, instead of being computed in Python.

    Both engines produce the same numbers, so a substitution was invisible - which is
    what made it dangerous: a run meant to be fast, or meant to exercise the engine,
    looked exactly like one that had.
    """

    @pytest.fixture
    def unsupported_model(self):
        """A model the serializer refuses.

        The refusal is a function that takes whole arrays: it is handed the array and
        answers once, where a callback node evaluates its arguments to numbers and
        answers with one number. An element-wise function - the default - has no such
        problem; it is spread over the indices before serialization and runs on Rust.
        """
        model = Model(starttime=0, stoptime=10, dt=1, name="whole_array_refusal")
        vector = model.converter("vector")
        vector.setup_vector(3, [1.0, 2.0, 3.0])
        total = model.function("total_of", lambda model, t, values: sum(values),
                               elementwise=False)
        stock = model.stock("stock")
        flow = model.flow("flow")
        stock.initial_value = 100.0
        stock.equation = flow
        flow.equation = total(vector)
        return model

    def _bptk_with(self, model):
        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")
        return bptk

    def test_run_scenarios_raises(self, unsupported_model):
        bptk = self._bptk_with(unsupported_model)

        with pytest.raises(RustBackendError) as error:
            bptk.run_scenarios(scenario_managers=["mgr"], scenarios=["base"],
                               equations=["stock"], backend="rust")

        assert "total_of" in str(error.value)

    def test_simulate_raises(self, unsupported_model):
        with pytest.raises(RustBackendError, match="total_of"):
            unsupported_model.simulate(["stock"], backend="rust")

    @pytest.mark.requires_extra("plotting")
    def test_plot_scenarios_raises(self, unsupported_model):
        import matplotlib
        matplotlib.use("Agg")

        bptk = self._bptk_with(unsupported_model)

        with pytest.raises(RustBackendError):
            bptk.plot_scenarios(scenario_managers=["mgr"], scenarios=["base"],
                                equations=["stock"], backend="rust")

    def test_a_session_raises_on_its_first_step(self, unsupported_model):
        """A session cannot change engines halfway, so it does not start on one it
        cannot keep."""
        bptk = self._bptk_with(unsupported_model)

        with pytest.raises(RustBackendError):
            _run_session_history(bptk, ["mgr"], ["base"], ["stock", "flow"],
                                 steps=3, backend="rust")

    def test_a_function_the_engine_does_not_run_yet_raises(self, monkeypatch):
        from BPTK_Py.sddsl import json_serializer
        from BPTK_Py.sddsl.operators import Function

        class Pending(Function):
            def term(self, time="t"):
                return "0.0"

        monkeypatch.setattr(json_serializer, "_NOT_ON_THE_ENGINE", ((Pending, "pending"),))
        model = Model(starttime=0, stoptime=5, dt=1, name="not_on_the_engine")
        out = model.converter("out")
        out.equation = Pending()

        with pytest.raises(RustBackendError, match="pending"):
            model.simulate(["out"], backend="rust")


    @pytest.mark.parametrize("settings, cause", [
        ({"points": {"t": [[0.0, 1.0], [0.0, 2.0]]}}, "two points at x=0.0"),
        ({"runspecs": {"starttime": 0.0, "stoptime": 3.0, "dt": 0.0}}, "dt must be positive"),
    ], ids=["table", "runspecs"])
    def test_what_the_engine_cannot_run_is_named(self, settings, cause):
        """A value that is a number and still cannot run - a table with two points at one
        x, a step of zero - is refused by the engine, naming it."""
        model = Model(starttime=0, stoptime=3, dt=1, name="engine_refuses")
        model.points["t"] = [[0.0, 1.0], [1.0, 1.0]]
        model.converter("out").equation = sd.lookup(sd.time(), "t")
        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        with pytest.raises(RustBackendError, match=cause):
            bptk.run_scenarios(scenario_managers=["mgr"], scenarios=["base"], equations=["out"],
                               backend="rust", settings={"mgr": {"base": settings}})

    @pytest.mark.allow_rust_unused
    def test_a_non_numeric_constant_raises(self):
        model = Model(starttime=0, stoptime=5, dt=1, name="non_numeric_const")
        stock = model.stock("stock")
        flow = model.flow("flow")
        constant = model.constant("constant")
        stock.initial_value = 0.0
        stock.equation = flow
        flow.equation = constant
        constant.equation = 1.0

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(
            scenarios={"base": {"constants": {"constant": "not_a_number"}}},
            scenario_manager="mgr",
        )

        # Refused before the engine loads the model, as on the Python engine
        with pytest.raises(ScenarioValueError, match="no number"):
            bptk.run_scenarios(scenario_managers=["mgr"], scenarios=["base"],
                               equations=["stock"], backend="rust")

    def test_a_model_without_to_json_says_so(self, monkeypatch):
        """A class of the user's own, or a file transpiled by a release before 3.5.0,
        has no serialization at all. The message names that, rather than repeating an
        AttributeError."""
        model = Model(starttime=0, stoptime=3, dt=1, name="no_to_json")
        stock = model.stock("stock")
        stock.initial_value = 0.0
        flow = model.flow("flow")
        flow.equation = 1.0
        stock.equation = flow

        def no_serialization(self):
            raise AttributeError("'simulation_model' object has no attribute 'to_json'")

        # On the class: the scenario runs a clone of the model, not this instance.
        monkeypatch.setattr(Model, "to_json", no_serialization)

        bptk = self._bptk_with(model)

        with pytest.raises(RustBackendError, match="Only a BPTK-Py Model is serialized"):
            bptk.run_scenarios(scenario_managers=["mgr"], scenarios=["base"],
                               equations=["stock"], backend="rust")

    def test_an_installation_without_the_engine_says_so(self, monkeypatch):
        """The pure-Python wheel carries no engine; the message names the installation
        rather than blaming the model."""
        import builtins

        real_import = builtins.__import__

        def without_engine(name, *args, **kwargs):
            if name == "BPTK_Py._rust_engine":
                raise ImportError("No module named 'BPTK_Py._rust_engine'")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", without_engine)

        model = Model(starttime=0, stoptime=3, dt=1, name="no_engine")
        converter = model.converter("value")
        converter.equation = 1.0

        with pytest.raises(RustBackendError, match="no Rust engine"):
            model.simulate(["value"], backend="rust")

    def test_an_engine_failure_after_load_raises(self, monkeypatch):
        """What the engine itself raises reaches the caller rather than a Python run."""
        model = Model(starttime=0, stoptime=3, dt=1, name="rust_runtime_error")
        stock = model.stock("stock")
        flow = model.flow("flow")
        constant = model.constant("constant")
        stock.initial_value = 0.0
        stock.equation = flow
        flow.equation = constant
        constant.equation = 1.0

        bptk = self._bptk_with(model)

        import BPTK_Py._rust_engine as rust_engine_mod

        original_load = rust_engine_mod.RustSdEngine.load_model

        def patched_load(self, json_str):
            wrapped = original_load(self, json_str)

            class _RaisingProxy:
                def __init__(self, inner):
                    self._inner = inner

                def __getattr__(self, name):
                    return getattr(self._inner, name)

                def simulate(self, *a, **kw):
                    raise ValueError("simulated runtime failure")

            return _RaisingProxy(wrapped)

        monkeypatch.setattr(rust_engine_mod.RustSdEngine, "load_model", patched_load)

        with pytest.raises(RustBackendError, match="simulated runtime failure"):
            bptk.run_scenarios(scenario_managers=["mgr"], scenarios=["base"],
                               equations=["stock"], backend="rust")

        with pytest.raises(RustBackendError, match="simulated runtime failure"):
            model.simulate(["stock"], backend="rust")


# ---------------------------------------------------------------------------
# Tests: multiple scenario managers
# ---------------------------------------------------------------------------

class TestMultipleManagers:
    def test_two_managers(self):
        model = Model(starttime=0, stoptime=5, dt=1, name="multi")
        stock = model.stock("stock")
        flow = model.flow("flow")
        c = model.constant("c")
        stock.initial_value = 0.0
        stock.equation = flow
        flow.equation = c
        c.equation = 1.0

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr1": {"model": model}})
        bptk.register_scenarios(
            scenarios={"base": {"constants": {"c": 1.0}}},
            scenario_manager="mgr1",
        )
        bptk.register_scenario_manager({"mgr2": {"model": model}})
        bptk.register_scenarios(
            scenarios={"base": {"constants": {"c": 2.0}}},
            scenario_manager="mgr2",
        )

        py = bptk.run_scenarios(
            scenario_managers=["mgr1", "mgr2"],
            scenarios=["base"],
            equations=["stock"],
            backend="python",
        )
        # Reset cache
        for _, mgr in bptk.scenario_manager_factory.scenario_managers.items():
            if hasattr(mgr, 'model') and mgr.model is not None:
                mgr.model.reset_cache()

        rust = bptk.run_scenarios(
            scenario_managers=["mgr1", "mgr2"],
            scenarios=["base"],
            equations=["stock"],
            backend="rust",
        )
        assert_frame_equal(py, rust)


# ---------------------------------------------------------------------------
# Tests: Statistical functions
# ---------------------------------------------------------------------------

class TestStochasticFunctions:
    """Tests that stochastic functions produce valid output via Rust backend."""

    def test_uniform_in_range(self):
        model = Model(starttime=0, stoptime=100, dt=1, name="uniform")
        x = model.converter("x")
        x.equation = sd.random(0, 1)

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        rust = bptk.run_scenarios(
            scenario_managers=["mgr"], scenarios=["base"],
            equations=["x"], backend="rust",
        )
        assert (rust >= 0).all().all(), "Uniform values should be >= 0"
        assert (rust <= 1).all().all(), "Uniform values should be <= 1"

    def test_normal_produces_valid_output(self):
        model = Model(starttime=0, stoptime=1000, dt=1, name="normal")
        x = model.converter("x")
        x.equation = sd.normal(100, 10)

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        rust = bptk.run_scenarios(
            scenario_managers=["mgr"], scenarios=["base"],
            equations=["x"], backend="rust",
        )
        mean = rust.values.mean()
        assert 80 < mean < 120, f"Normal mean should be ~100, got {mean}"

    def test_montecarlo_produces_binary(self):
        model = Model(starttime=0, stoptime=100, dt=1, name="mc")
        x = model.converter("x")
        x.equation = sd.montecarlo(50)

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        rust = bptk.run_scenarios(
            scenario_managers=["mgr"], scenarios=["base"],
            equations=["x"], backend="rust",
        )
        values = rust.values.flatten()
        assert all(v in (0.0, 1.0) for v in values), "Montecarlo should produce only 0 or 1"


    def test_poisson_non_negative(self):
        model = Model(starttime=0, stoptime=100, dt=1, name="poisson")
        x = model.converter("x")
        x.equation = sd.poisson(5)

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        rust = bptk.run_scenarios(
            scenario_managers=["mgr"], scenarios=["base"],
            equations=["x"], backend="rust",
        )
        assert (rust >= 0).all().all(), "Poisson values should be non-negative"

    def test_beta_in_range(self):
        model = Model(starttime=0, stoptime=100, dt=1, name="beta")
        x = model.converter("x")
        x.equation = sd.beta(2, 5)

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        rust = bptk.run_scenarios(
            scenario_managers=["mgr"], scenarios=["base"],
            equations=["x"], backend="rust",
        )
        assert (rust >= 0).all().all(), "Beta values should be >= 0"
        assert (rust <= 1).all().all(), "Beta values should be <= 1"

    def test_binomial_non_negative(self):
        model = Model(starttime=0, stoptime=100, dt=1, name="binomial")
        x = model.converter("x")
        x.equation = sd.binomial(10, 0.5)

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        rust = bptk.run_scenarios(
            scenario_managers=["mgr"], scenarios=["base"],
            equations=["x"], backend="rust",
        )
        assert (rust >= 0).all().all(), "Binomial values should be >= 0"
        assert (rust <= 10).all().all(), "Binomial values should be <= n"

    def test_exprnd_positive(self):
        model = Model(starttime=0, stoptime=100, dt=1, name="exprnd")
        x = model.converter("x")
        x.equation = sd.exprnd(5)

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        rust = bptk.run_scenarios(
            scenario_managers=["mgr"], scenarios=["base"],
            equations=["x"], backend="rust",
        )
        assert (rust >= 0).all().all(), "Exponential values should be >= 0"

    def test_gamma_positive(self):
        model = Model(starttime=0, stoptime=100, dt=1, name="gamma_test")
        x = model.converter("x")
        x.equation = sd.gamma(2, 3)

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        rust = bptk.run_scenarios(
            scenario_managers=["mgr"], scenarios=["base"],
            equations=["x"], backend="rust",
        )
        assert (rust >= 0).all().all(), "Gamma values should be >= 0"

    def test_geometric_positive(self):
        model = Model(starttime=0, stoptime=100, dt=1, name="geometric")
        x = model.converter("x")
        x.equation = sd.geometric(0.3)

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        rust = bptk.run_scenarios(
            scenario_managers=["mgr"], scenarios=["base"],
            equations=["x"], backend="rust",
        )
        assert (rust >= 0).all().all(), "Geometric values should be >= 0"

    def test_lognormal_positive(self):
        model = Model(starttime=0, stoptime=100, dt=1, name="lognormal")
        x = model.converter("x")
        x.equation = sd.lognormal(1, 1)

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        rust = bptk.run_scenarios(
            scenario_managers=["mgr"], scenarios=["base"],
            equations=["x"], backend="rust",
        )
        assert (rust >= 0).all().all(), "Lognormal values should be >= 0"

    def test_logistic_produces_output(self):
        model = Model(starttime=0, stoptime=100, dt=1, name="logistic")
        x = model.converter("x")
        x.equation = sd.logistic(0, 1)

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        rust = bptk.run_scenarios(
            scenario_managers=["mgr"], scenarios=["base"],
            equations=["x"], backend="rust",
        )
        assert rust is not None
        assert len(rust) > 0

    def test_triangular_in_range(self):
        model = Model(starttime=0, stoptime=100, dt=1, name="triangular")
        x = model.converter("x")
        x.equation = sd.triangular(1, 5, 10)

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        rust = bptk.run_scenarios(
            scenario_managers=["mgr"], scenarios=["base"],
            equations=["x"], backend="rust",
        )
        assert (rust >= 1).all().all(), "Triangular values should be >= lower"
        assert (rust <= 10).all().all(), "Triangular values should be <= upper"

    def test_weibull_positive(self):
        model = Model(starttime=0, stoptime=100, dt=1, name="weibull")
        x = model.converter("x")
        x.equation = sd.weibull(2, 5)

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        rust = bptk.run_scenarios(
            scenario_managers=["mgr"], scenarios=["base"],
            equations=["x"], backend="rust",
        )
        assert (rust >= 0).all().all(), "Weibull values should be >= 0"

    def test_pareto_positive(self):
        model = Model(starttime=0, stoptime=100, dt=1, name="pareto")
        x = model.converter("x")
        x.equation = sd.pareto(3, 1)

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        rust = bptk.run_scenarios(
            scenario_managers=["mgr"], scenarios=["base"],
            equations=["x"], backend="rust",
        )
        assert (rust >= 0).all().all(), "Pareto values should be >= 0"

    def test_negbinomial_non_negative(self):
        model = Model(starttime=0, stoptime=100, dt=1, name="negbinomial")
        x = model.converter("x")
        x.equation = sd.negbinomial(5, 0.4)

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        rust = bptk.run_scenarios(
            scenario_managers=["mgr"], scenarios=["base"],
            equations=["x"], backend="rust",
        )
        assert (rust >= 0).all().all(), "NegBinomial values should be >= 0"

    def test_negbinomial_non_negative_integer(self):
        model = Model(starttime=0, stoptime=1000, dt=1, name="negbinomial")
        x = model.converter("x")
        x.equation = sd.negbinomial(5, 0.4)

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        rust = bptk.run_scenarios(
            scenario_managers=["mgr"], scenarios=["base"],
            equations=["x"], backend="rust",
        )
        assert (rust >= 0).all().all(), "NegBinomial values should be >= 0"
        # Values should be integers (number of failures before n successes)
        assert (rust == rust.map(lambda v: float(int(v)))).all().all(), \
            "NegBinomial values should be integers"
        # Expected mean of negbinomial(n=5, p=0.4) = n*(1-p)/p = 7.5
        mean = rust.values.mean()
        assert 3.0 < mean < 15.0, f"NegBinomial mean {mean} out of expected range"


    def test_negbinomial_p_one(self):
        """p=1 means every trial succeeds → zero failures."""
        model = Model(starttime=0, stoptime=5, dt=1, name="negbinom_p1")
        x = model.converter("x")
        x.equation = sd.negbinomial(5, 1.0)

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")

        rust = bptk.run_scenarios(
            scenario_managers=["mgr"], scenarios=["base"],
            equations=["x"], backend="rust",
        )
        assert (rust == 0.0).all().all(), \
            "NegBinomial with p=1 should return 0"


# ---------------------------------------------------------------------------
# Step-by-step parity: the same fixtures as the
# run_scenarios parity tests above, exercised through bptk.begin_session +
# run_step instead. Two flavours:
#
#   TestRunStepParity            — whole-session: run Python all the way, run
#                                  Rust all the way, then compare histories.
#                                  Mirrors the _run_both pattern.
#
#   TestRunStepInterleavedParity — Python step N and Rust step N are computed
#                                  back-to-back on independent bptk instances
#                                  (the builders are called twice) and
#                                  compared *before* either side advances.
#                                  Catches state-bleed bugs that a converging
#                                  whole-session run could hide.
# ---------------------------------------------------------------------------

def _run_session_history(bptk, scenario_managers, scenarios, equations, steps,
                         settings_per_step=None, backend="python", seed=None, dt=None):
    """Drive a session for `steps` calls; return the list of run_step results."""
    bptk.begin_session(scenarios=scenarios, scenario_managers=scenario_managers,
                       equations=equations, backend=backend, seed=seed, dt=dt)
    history = []
    try:
        for i in range(steps):
            per_step = settings_per_step[i] if settings_per_step and i < len(settings_per_step) else None
            history.append(bptk.run_step(settings=per_step))
    finally:
        bptk.end_session()
    return history


def _assert_step_dicts_equal(py_step, rust_step, step_idx, rel=1e-9, abs_tol=1e-9):
    """Compare a single {manager: {scenario: {equation: {t: value}}}} dict."""
    assert set(py_step.keys()) == set(rust_step.keys()), \
        "step {}: scenario manager keys differ".format(step_idx)
    for manager in py_step:
        assert set(py_step[manager].keys()) == set(rust_step[manager].keys()), \
            "step {}/{}: scenario keys differ".format(step_idx, manager)
        for scenario in py_step[manager]:
            py_sc = py_step[manager][scenario]
            rust_sc = rust_step[manager][scenario]
            assert set(py_sc.keys()) == set(rust_sc.keys()), \
                "step {}/{}/{}: equation keys differ".format(step_idx, manager, scenario)
            for eq in py_sc:
                py_eq = py_sc[eq]
                rust_eq = rust_sc[eq]
                assert set(py_eq.keys()) == set(rust_eq.keys()), \
                    "step {}/{}/{}/{}: time keys differ".format(
                        step_idx, manager, scenario, eq)
                for t in py_eq:
                    assert py_eq[t] == pytest.approx(rust_eq[t], rel=rel, abs=abs_tol, nan_ok=True), \
                        "step {} @ t={}: {}/{}/{} python={} rust={}".format(
                            step_idx, t, manager, scenario, eq, py_eq[t], rust_eq[t])


def _interleave_step(builder, scenario_managers, scenarios, equations, steps,
                     settings_per_step=None, rel=1e-9, abs_tol=1e-9):
    """Stand up two independent bptk instances (Python + Rust) and step them
    in lockstep, comparing after each step."""
    py_bptk = builder()
    rust_bptk = builder()

    py_bptk.begin_session(scenarios=scenarios, scenario_managers=scenario_managers,
                          equations=equations, backend="python")
    rust_bptk.begin_session(scenarios=scenarios, scenario_managers=scenario_managers,
                            equations=equations, backend="rust")
    try:
        for i in range(steps):
            per_step = settings_per_step[i] if settings_per_step and i < len(settings_per_step) else None
            py_res = py_bptk.run_step(settings=per_step)
            rust_res = rust_bptk.run_step(settings=per_step)
            _assert_step_dicts_equal(py_res, rust_res, i, rel=rel, abs_tol=abs_tol)
    finally:
        py_bptk.end_session()
        rust_bptk.end_session()


class TestRunStepParity:
    """Whole-session step parity: run Python session, then Rust session,
    then compare histories. Uses the same model fixtures as the run_scenarios
    parity tests above."""

    def test_simple_step_parity(self):
        # starttime=1, stoptime=10, dt=1 → 10 calls covers t=1..10
        py = _run_session_history(_build_simple_bptk(), ["mgr"], ["base", "double"],
                                  ["stock", "flow"], steps=10, backend="python")
        rust = _run_session_history(_build_simple_bptk(), ["mgr"], ["base", "double"],
                                    ["stock", "flow"], steps=10, backend="rust")
        for i, (p, r) in enumerate(zip(py, rust)):
            _assert_step_dicts_equal(p, r, i)

    def test_sir_step_parity(self):
        # SIR fixture is dt=0.25; restrict to dt=1 stepping by building 21 steps with
        # the default starttime/stoptime → covers t=0..20 (with dt=0.25, that's 81
        # internal steps; run_step still advances by dt per call).
        # NB: the SIR fixture uses dt=0.25, but run_step's caller-step is the time,
        # which advances by session_state["dt"]=1.0 by default. Using fewer outer
        # iterations is fine — both backends advance their cursor by the same model
        # dt internally.
        py = _run_session_history(_build_sir_bptk(), ["sir_mgr"], ["base"],
                                  ["susceptible", "infected", "recovered"],
                                  steps=21, backend="python")
        rust = _run_session_history(_build_sir_bptk(), ["sir_mgr"], ["base"],
                                    ["susceptible", "infected", "recovered"],
                                    steps=21, backend="rust")
        for i, (p, r) in enumerate(zip(py, rust)):
            _assert_step_dicts_equal(p, r, i, abs_tol=1e-6)

    def test_lookup_step_parity(self):
        py = _run_session_history(_build_lookup_bptk(), ["lookup_mgr"], ["base"],
                                  ["stock", "rate"], steps=11, backend="python")
        rust = _run_session_history(_build_lookup_bptk(), ["lookup_mgr"], ["base"],
                                    ["stock", "rate"], steps=11, backend="rust")
        for i, (p, r) in enumerate(zip(py, rust)):
            _assert_step_dicts_equal(p, r, i)

    def test_lookup_points_override_step_parity(self):
        py = _run_session_history(_build_lookup_bptk(), ["lookup_mgr"], ["new_table"],
                                  ["stock", "rate"], steps=11, backend="python")
        rust = _run_session_history(_build_lookup_bptk(), ["lookup_mgr"], ["new_table"],
                                    ["stock", "rate"], steps=11, backend="rust")
        for i, (p, r) in enumerate(zip(py, rust)):
            _assert_step_dicts_equal(p, r, i)

    def test_dotted_module_step_parity(self):
        """Module-namespaced element names (`Retailer.inventory`) — the beergame
        risk, pre-empted at the step-by-step layer."""
        eqs = ["Retailer.inventory", "Wholesaler.inventory", "Retailer.order"]
        py = _run_session_history(_build_dotted_module_bptk(), ["chain"], ["base"],
                                  eqs, steps=6, backend="python")
        rust = _run_session_history(_build_dotted_module_bptk(), ["chain"], ["base"],
                                    eqs, steps=6, backend="rust")
        for i, (p, r) in enumerate(zip(py, rust)):
            _assert_step_dicts_equal(p, r, i)


class TestRunStepInterleavedParity:
    """Interleaved step parity: Python step N and Rust step N back-to-back on
    independent bptk instances, compared before either advances."""

    def test_simple_interleaved(self):
        _interleave_step(_build_simple_bptk, ["mgr"], ["base", "double"],
                         ["stock", "flow"], steps=10)

    def test_sir_interleaved(self):
        _interleave_step(_build_sir_bptk, ["sir_mgr"], ["base"],
                         ["susceptible", "infected", "recovered"],
                         steps=21, abs_tol=1e-6)

    def test_sir_high_contact_interleaved(self):
        _interleave_step(_build_sir_bptk, ["sir_mgr"], ["high_contact"],
                         ["susceptible", "infected", "recovered"],
                         steps=21, abs_tol=1e-6)

    def test_lookup_interleaved(self):
        _interleave_step(_build_lookup_bptk, ["lookup_mgr"], ["base"],
                         ["stock", "rate"], steps=11)

    def test_lookup_points_override_interleaved(self):
        _interleave_step(_build_lookup_bptk, ["lookup_mgr"], ["new_table"],
                         ["stock", "rate"], steps=11)

    def test_dotted_module_interleaved(self):
        _interleave_step(_build_dotted_module_bptk, ["chain"], ["base"],
                         ["Retailer.inventory", "Wholesaler.inventory", "Retailer.order"],
                         steps=6)


class TestRunStepInterleavedSettingsOverrides:
    """Interleaved comparison under mid-session settings overrides. This is the
    case most likely to surface a sticky-override divergence between Python and
    Rust, because both engines must apply set_constant/set_points to the same
    timestep with the same semantics ('takes effect from the next step')."""

    def test_constant_override_interleaved(self):
        # Bump at step 2, restore at step 5, bump again at step 7 — three distinct
        # overrides should expose any state that fails to clear or fails to apply.
        s = [None, None,
             {"mgr": {"base": {"constants": {"constant": 7.0}}}},
             None, None,
             {"mgr": {"base": {"constants": {"constant": 1.0}}}},
             None,
             {"mgr": {"base": {"constants": {"constant": 12.0}}}},
             None, None]
        _interleave_step(_build_simple_bptk, ["mgr"], ["base"],
                         ["stock", "flow"], steps=10, settings_per_step=s)

    def test_alternating_constant_override_interleaved(self):
        """Override at every step. Stresses the per-step set_constant path."""
        s = [None] + [
            {"mgr": {"base": {"constants": {"constant": float(i % 5 + 1)}}}}
            for i in range(9)
        ]
        _interleave_step(_build_simple_bptk, ["mgr"], ["base"],
                         ["stock", "flow"], steps=10, settings_per_step=s)

    def test_points_override_interleaved(self):
        new_table = [[0, 10], [5, 10], [10, 10]]
        s = [None, None,
             {"lookup_mgr": {"base": {"points": {"rate_table": new_table}}}},
             None, None, None, None, None, None, None, None]
        _interleave_step(_build_lookup_bptk, ["lookup_mgr"], ["base"],
                         ["stock", "rate"], steps=11, settings_per_step=s)


class TestRunStepFeatureParity:
    """Step-by-step Python-vs-Rust parity for the stateful + functional features
    that the run_scenarios parity tests above already cover. Each test builds a
    small model inline, then drives both backends through bptk.begin_session +
    run_step and asserts per-step parity.

    These tests catch bugs that whole-simulation parity can't surface — anything
    where the runner's per-step state management (cursor advance, override
    application, dt-mismatch handling) interacts badly with a stateful element."""

    def _step_parity(self, builder, manager, scenarios, equations, steps,
                     rel=1e-9, abs_tol=1e-9):
        """Run the same session on both backends with two fresh bptk instances
        and assert step-by-step parity. Used by all the feature tests below."""
        py = _run_session_history(builder(), [manager], scenarios, equations,
                                  steps=steps, backend="python")
        rust = _run_session_history(builder(), [manager], scenarios, equations,
                                    steps=steps, backend="rust")
        for i, (p, r) in enumerate(zip(py, rust)):
            _assert_step_dicts_equal(p, r, i, rel=rel, abs_tol=abs_tol)

    # -- Stateful functions --

    def test_smooth_step_parity(self):
        def build():
            model = Model(starttime=1, stoptime=10, dt=0.1, name="smooth_step")
            inp = model.converter("input_function")
            inp.equation = sd.step(10.0, 3.0)
            out = model.converter("smooth_out")
            out.equation = sd.smooth(model, inp, 1.0, 0.0)
            b = BPTK_Py.bptk()
            b.register_scenario_manager({"smooth_mgr": {"model": model}})
            b.register_scenarios(scenarios={"base": {}}, scenario_manager="smooth_mgr")
            return b
        # Session runs t=1..10 (10 calls); model.dt=0.1 → 10 internal steps per call.
        self._step_parity(build, "smooth_mgr", ["base"], ["smooth_out"],
                          steps=10, abs_tol=1e-6)

    def test_trend_step_parity(self):
        def build():
            model = Model(starttime=1, stoptime=10, dt=0.1, name="trend_step")
            inp = model.converter("input_function")
            inp.equation = 5.0 + sd.step(10.0, 3.0)
            out = model.converter("trend_out")
            out.equation = sd.trend(model, inp, 2.0, 0.1)
            b = BPTK_Py.bptk()
            b.register_scenario_manager({"trend_mgr": {"model": model}})
            b.register_scenarios(scenarios={"base": {}}, scenario_manager="trend_mgr")
            return b
        self._step_parity(build, "trend_mgr", ["base"], ["trend_out"],
                          steps=10, abs_tol=1e-6)

    def test_delay_step_parity(self):
        """sd.delay needs a memo lookback — exercises Rust's pre-allocated memo
        from a partial cursor position."""
        def build():
            model = Model(starttime=0, stoptime=10, dt=1, name="delay_step")
            a = model.converter("a")
            b_eq = model.converter("b")
            a.equation = sd.time()
            b_eq.equation = sd.delay(model, a, 3.0, 0.0)
            b = BPTK_Py.bptk()
            b.register_scenario_manager({"delay_mgr": {"model": model}})
            b.register_scenarios(scenarios={"base": {}}, scenario_manager="delay_mgr")
            return b
        self._step_parity(build, "delay_mgr", ["base"], ["a", "b"], steps=11)

    def test_biflow_step_parity(self):
        """Biflow allows negative flow values; per-step backend must agree."""
        def build():
            model = Model(starttime=0, stoptime=10, dt=0.1, name="biflow_step")
            position = model.stock("position")
            velocity = model.biflow("velocity")
            position.initial_value = 10.0
            position.equation = velocity
            velocity.equation = -position
            b = BPTK_Py.bptk()
            b.register_scenario_manager({"mgr": {"model": model}})
            b.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")
            return b
        self._step_parity(build, "mgr", ["base"], ["position", "velocity"],
                          steps=11, abs_tol=1e-6)

    # -- Lookup variants --

    def test_inline_lookup_step_parity(self):
        def build():
            model = Model(starttime=0, stoptime=10, dt=0.5, name="inline_lookup_step")
            x = model.converter("input_val")
            x.equation = sd.time() * 0.5
            out = model.converter("output")
            out.equation = sd.lookup(x, [(0, 0), (1, 2), (2, 6), (3, 4), (5, 10)])
            b = BPTK_Py.bptk()
            b.register_scenario_manager({"mgr": {"model": model}})
            b.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")
            return b
        self._step_parity(build, "mgr", ["base"], ["input_val", "output"], steps=11)

    # -- Math functions --

    def test_ln_log10_step_parity(self):
        def build():
            model = Model(starttime=1, stoptime=10, dt=1, name="ln_log10_step")
            inp = model.converter("input")
            inp.equation = sd.time()
            fn_ln = model.converter("fn_ln")
            fn_ln.equation = sd.ln(inp)
            fn_log10 = model.converter("fn_log10")
            fn_log10.equation = sd.log10(inp)
            b = BPTK_Py.bptk()
            b.register_scenario_manager({"mgr": {"model": model}})
            b.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")
            return b
        self._step_parity(build, "mgr", ["base"], ["fn_ln", "fn_log10"], steps=10)

    def test_floor_ceil_step_parity(self):
        def build():
            model = Model(starttime=0, stoptime=10, dt=1, name="floor_ceil_step")
            inp = model.converter("input")
            inp.equation = sd.time() * 1.7 - 3.0
            fn_floor = model.converter("fn_floor")
            fn_floor.equation = sd.floor(inp)
            fn_ceil = model.converter("fn_ceil")
            fn_ceil.equation = sd.ceil(inp)
            b = BPTK_Py.bptk()
            b.register_scenario_manager({"mgr": {"model": model}})
            b.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")
            return b
        self._step_parity(build, "mgr", ["base"], ["fn_floor", "fn_ceil"], steps=11)

    def test_round_digits_step_parity(self):
        def build():
            model = Model(starttime=0, stoptime=5, dt=1, name="round_step")
            out = model.converter("x")
            out.equation = sd.round(sd.time() * 0.314159, 2)
            b = BPTK_Py.bptk()
            b.register_scenario_manager({"mgr": {"model": model}})
            b.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")
            return b
        self._step_parity(build, "mgr", ["base"], ["x"], steps=6)

    def test_min_max_step_parity(self):
        def build():
            model = Model(starttime=0, stoptime=5, dt=1, name="minmax_step")
            a = model.converter("a")
            a.equation = sd.time()
            b_eq = model.converter("b")
            b_eq.equation = 3.0
            mn = model.converter("mn")
            mn.equation = sd.min(a, b_eq)
            mx = model.converter("mx")
            mx.equation = sd.max(a, b_eq)
            b = BPTK_Py.bptk()
            b.register_scenario_manager({"mgr": {"model": model}})
            b.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")
            return b
        self._step_parity(build, "mgr", ["base"], ["mn", "mx"], steps=6)

    # -- Combinatorial --

    def test_combinatorial_step_parity(self):
        def build():
            model = Model(starttime=0, stoptime=5, dt=1, name="combinatorial_step")
            n = model.converter("n")
            n.equation = sd.time() + 2.0
            fact = model.converter("fact")
            fact.equation = sd.factorial(n)
            comb = model.converter("comb")
            comb.equation = sd.combinations(n, 2.0)
            perm = model.converter("perm")
            perm.equation = sd.permutations(n, 2.0)
            b = BPTK_Py.bptk()
            b.register_scenario_manager({"mgr": {"model": model}})
            b.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")
            return b
        self._step_parity(build, "mgr", ["base"], ["fact", "comb", "perm"], steps=6)

    # -- Statistical (deterministic) --

    def test_invnorm_step_parity(self):
        def build():
            model = Model(starttime=0, stoptime=5, dt=1, name="invnorm_step")
            p = model.converter("p")
            p.equation = (sd.time() + 1.0) * 0.1
            out = model.converter("invn")
            out.equation = sd.invnorm(p)
            b = BPTK_Py.bptk()
            b.register_scenario_manager({"mgr": {"model": model}})
            b.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")
            return b
        self._step_parity(build, "mgr", ["base"], ["invn"], steps=6, abs_tol=1e-9)

    def test_normalcdf_step_parity(self):
        def build():
            model = Model(starttime=0, stoptime=5, dt=1, name="normalcdf_step")
            t = model.converter("t_val")
            t.equation = sd.time() - 2.0
            out = model.converter("cdf")
            out.equation = sd.normalcdf(-1.0, t)
            b = BPTK_Py.bptk()
            b.register_scenario_manager({"mgr": {"model": model}})
            b.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")
            return b
        self._step_parity(build, "mgr", ["base"], ["cdf"], steps=6, abs_tol=1e-9)

    # -- Edge values --

    def test_inf_nan_step_parity(self):
        def build():
            model = Model(starttime=0, stoptime=3, dt=1, name="infnan_step")
            inf_c = model.converter("inf_c")
            inf_c.equation = sd.Inf()
            nan_c = model.converter("nan_c")
            nan_c.equation = sd.nan()
            b = BPTK_Py.bptk()
            b.register_scenario_manager({"mgr": {"model": model}})
            b.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")
            return b
        # NaN ≠ NaN under == comparison, so assert inf parity and that nan stays nan.
        py = _run_session_history(build(), ["mgr"], ["base"], ["inf_c", "nan_c"],
                                  steps=4, backend="python")
        rust = _run_session_history(build(), ["mgr"], ["base"], ["inf_c", "nan_c"],
                                    steps=4, backend="rust")
        import math
        for i in range(4):
            for t, v in py[i]["mgr"]["base"]["inf_c"].items():
                assert v == rust[i]["mgr"]["base"]["inf_c"][t]
            for t, v in py[i]["mgr"]["base"]["nan_c"].items():
                assert math.isnan(v) and math.isnan(rust[i]["mgr"]["base"]["nan_c"][t])


class TestRunStepLifecycle:
    """Integration-level smoke tests for the begin_session / run_step / end_session
    lifecycle. The unit-level coverage of these paths lives in
    tests/unittests/test_bptk.py; this class catches anything that only surfaces
    with a real model registered through the scenario manager factory."""

    def test_back_to_back_sessions(self):
        """Two Rust-backed sessions on the same bptk must each start cleanly
        at starttime — the second must not inherit the first session's cursor."""
        bptk = _build_simple_bptk()

        first = _run_session_history(bptk, ["mgr"], ["base"], ["stock", "flow"],
                                     steps=4, backend="rust")

        # Same bptk, fresh session. end_session was called inside the helper.
        second = _run_session_history(bptk, ["mgr"], ["base"], ["stock", "flow"],
                                      steps=4, backend="rust")

        # Identical trajectories.
        for i in range(4):
            assert first[i]["mgr"]["base"]["stock"] == second[i]["mgr"]["base"]["stock"]
            assert first[i]["mgr"]["base"]["flow"] == second[i]["mgr"]["base"]["flow"]


# ---------------------------------------------------------------------------
#  Resume after a Rust-backed session is reloaded from external
#  state. The live RustSdModel handle is not part of session_state, so on
#  resume the runner must replay settings_log to drive the cursor back to the
#  current step. These tests simulate the server's reconstruct_instance path
#  (fresh bptk + _set_state(deepcopy(session_state))) at the bptk level; the
#  end-to-end file-adapter path is covered in tests/test_rust_server.py.
# ---------------------------------------------------------------------------

def _resume_history(builder, scenario_managers, scenarios, equations, total_steps,
                    break_after, settings_per_step=None, backend="rust", seed=None, dt=None):
    """Run `break_after` steps on one bptk, snapshot its session_state, then run
    the remaining steps on a *fresh* bptk seeded with that snapshot — mimicking a
    process restart where the in-memory engine state is lost. Returns the full
    list of step results across the two processes."""
    import copy

    def _settings_at(i):
        return settings_per_step[i] if settings_per_step and i < len(settings_per_step) else None

    first = builder()
    first.begin_session(scenarios=scenarios, scenario_managers=scenario_managers,
                        equations=equations, backend=backend, seed=seed, dt=dt)
    history = []
    for i in range(break_after):
        history.append(first.run_step(settings=_settings_at(i)))
    snapshot = copy.deepcopy(first.session_state)
    # The snapshot is what a restart would reload; `first` is the dead process.
    # We end its session now (after snapshotting) purely to release the abandoned
    # RustSdModel handles deterministically — leaving them for GC can trip PyO3's
    # cross-thread "unsendable dropped on another thread" warning in later tests.
    first.end_session()

    second = builder()
    second._set_state(snapshot)
    for i in range(break_after, total_steps):
        history.append(second.run_step(settings=_settings_at(i)))
    second.end_session()
    return history


class TestRustResume:
    """Resume correctness for Rust-backed sessions restored from external state."""

    def test_a_conveyor_resumed_moves_its_belt_as_an_uninterrupted_session(self):
        """The belt is not in the exported grid, so the engine exports nothing and the
        session is replayed rather than resumed with an empty belt."""
        def build():
            model = Model(starttime=0, stoptime=10, dt=1, name="conveyor_resume")
            inflow = model.flow("inflow")
            inflow.equation = 10.0 + sd.time()
            out = model.flow("out")
            loss = model.flow("loss")
            belt = model.conveyor("belt")
            belt.transit_time = 3
            belt.initial_value = 30.0
            belt.inflows = [inflow]
            belt.outflows = [out]
            belt.leaks = {loss: 0.1}
            b = BPTK_Py.bptk()
            b.register_scenario_manager({"mgr": {"model": model}})
            b.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")
            return b

        whole = _run_session_history(build(), ["mgr"], ["base"], ["belt", "out", "loss"],
                                     steps=11, backend="rust")
        resumed = _resume_history(build, ["mgr"], ["base"], ["belt", "out", "loss"],
                                  total_steps=11, break_after=5)
        for i in range(11):
            _assert_step_dicts_equal(whole[i], resumed[i], i)

    def test_a_seeded_draw_resumed_draws_what_an_uninterrupted_session_draws(self):
        """A seeded draw is made from seed, step and cell alone, so neither the restart nor
        the session's own seed changes it - and a whole run draws the same."""
        def build():
            model = Model(starttime=0, stoptime=10, dt=1, name="seeded_resume")
            model.converter("draw").equation = sd.poisson(4.0, seed=3)
            total = model.stock("total")
            total.initial_value = 0.0
            inflow = model.flow("inflow")
            inflow.equation = model.converters["draw"]
            total.equation = inflow
            b = BPTK_Py.bptk()
            b.register_scenario_manager({"mgr": {"model": model}})
            b.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")
            return b

        whole = _run_session_history(build(), ["mgr"], ["base"], ["draw", "total"],
                                     steps=11, backend="rust", seed=1)
        resumed = _resume_history(build, ["mgr"], ["base"], ["draw", "total"],
                                  total_steps=11, break_after=4, seed=2)
        for i in range(11):
            _assert_step_dicts_equal(whole[i], resumed[i], i)
        run = build().run_scenarios(scenario_managers=["mgr"], scenarios=["base"],
                                    equations=["draw"], backend="rust", return_format="df")
        draws = [whole[i]["mgr"]["base"]["draw"][float(i)] for i in range(11)]
        assert list(run["draw"]) == pytest.approx(draws)

    def test_resume_simple_deterministic(self):
        """A 10-step simple session, broken after step 5 and resumed on a fresh
        bptk, must match a single-process 10-step run."""
        single = _run_session_history(_build_simple_bptk(), ["mgr"], ["base"],
                                      ["stock", "flow"], steps=10, backend="rust")
        resumed = _resume_history(_build_simple_bptk, ["mgr"], ["base"],
                                  ["stock", "flow"], total_steps=10, break_after=5)
        for i in range(10):
            _assert_step_dicts_equal(single[i], resumed[i], i)

    def test_resume_sir_deterministic(self):
        """SIR (dt=0.25) resume parity — exercises stock integration across the
        replay boundary."""
        eqs = ["susceptible", "infected", "recovered"]
        single = _run_session_history(_build_sir_bptk(), ["sir_mgr"], ["base"],
                                      eqs, steps=21, backend="rust")
        resumed = _resume_history(_build_sir_bptk, ["sir_mgr"], ["base"],
                                  eqs, total_steps=21, break_after=8)
        for i in range(21):
            _assert_step_dicts_equal(single[i], resumed[i], i, abs_tol=1e-6)

    def test_grid_exported_into_session_state(self):
        """After stepping, the Rust memo grid is persisted in session_state so a
        resume can import it (all entities, not just requested equations)."""
        b = _build_simple_bptk()
        b.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                        equations=["stock", "flow"], backend="rust")
        for _ in range(4):
            b.run_step()
        blob = b.session_state["rust_state"]["mgr"]["base"]
        b.end_session()
        assert blob is not None, "grid was not exported"
        current_step, memo = blob[0], blob[1]
        assert current_step == 3, "4 steps -> cursor at index 3"
        # Every entity is exported, including the non-requested constant.
        assert set(memo.keys()) >= {"stock", "flow", "constant"}

    def test_resume_takes_import_path_not_replay(self):
        """Resume must rebuild the engine by importing the grid, not by replaying
        the settings_log step-by-step (guards against silent regression to replay)."""
        from BPTK_Py.scenariorunners.sd_runner import SdRunner
        calls = {"import": 0}
        original = SdRunner.restore_scenario_state_rust

        def spy(self, *a, **k):
            calls["import"] += 1
            return original(self, *a, **k)

        SdRunner.restore_scenario_state_rust = spy
        try:
            resumed = _resume_history(_build_simple_bptk, ["mgr"], ["base"],
                                      ["stock", "flow"], total_steps=10, break_after=5)
        finally:
            SdRunner.restore_scenario_state_rust = original

        assert calls["import"] >= 1, "resume did not use the grid-import path"
        single = _run_session_history(_build_simple_bptk(), ["mgr"], ["base"],
                                      ["stock", "flow"], steps=10, backend="rust")
        for i in range(10):
            _assert_step_dicts_equal(single[i], resumed[i], i)

    def test_stateless_cycle_via_file_adapter_matches_single(self):
        """Full externalise/reload of the whole session through a FileAdapter after
        every step (the stateless-server lifecycle) must match a single-process run —
        exercises the JSON round-trip of the persisted rust_state grid."""
        import copy, datetime, tempfile
        from BPTK_Py.externalstateadapter.file_adapter import FileAdapter
        from BPTK_Py.externalstateadapter.externalStateAdapter import InstanceState

        single = _run_session_history(_build_simple_bptk(), ["mgr"], ["base"],
                                      ["stock", "flow"], steps=10, backend="rust")

        adapter = FileAdapter(compress=True, path=tempfile.mkdtemp())
        b = _build_simple_bptk()
        b.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                        equations=["stock", "flow"], backend="rust")
        cycled = []
        for _ in range(10):
            cycled.append(b.run_step())
            snap = copy.deepcopy(b.session_state)
            adapter.save_instance(InstanceState(state=snap, instance_id="c",
                                                 time=str(datetime.datetime.now()),
                                                 timeout=3600, step=b.session_state["step"]))
            b.end_session()
            loaded = adapter.load_instance("c").state
            b = _build_simple_bptk()
            b._set_state(loaded)
        b.end_session()

        for i in range(10):
            _assert_step_dicts_equal(single[i], cycled[i], i)

    def test_resume_falls_back_to_replay_when_grid_missing(self):
        """No exported grid (e.g. a Python-fallback scenario) -> resume must replay
        the settings_log and still match a single-process run."""
        import copy
        single = _run_session_history(_build_simple_bptk(), ["mgr"], ["base"],
                                      ["stock", "flow"], steps=10, backend="rust")
        first = _build_simple_bptk()
        first.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                            equations=["stock", "flow"], backend="rust")
        hist = [first.run_step() for _ in range(5)]
        snap = copy.deepcopy(first.session_state)
        for _m, scs in snap["rust_state"].items():   # wipe grids -> force replay
            for s in scs:
                scs[s] = None
        first.end_session()
        second = _build_simple_bptk()
        second._set_state(snap)
        hist += [second.run_step() for _ in range(5, 10)]
        second.end_session()
        for i in range(10):
            _assert_step_dicts_equal(single[i], hist[i], i)

    def test_resume_falls_back_to_replay_when_import_raises(self):
        """A corrupt exported grid must be caught and the scenario replayed instead."""
        import copy
        single = _run_session_history(_build_simple_bptk(), ["mgr"], ["base"],
                                      ["stock", "flow"], steps=10, backend="rust")
        first = _build_simple_bptk()
        first.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                            equations=["stock", "flow"], backend="rust")
        hist = [first.run_step() for _ in range(5)]
        snap = copy.deepcopy(first.session_state)
        for _m, scs in snap["rust_state"].items():   # out-of-range cursor -> import_state raises
            for s, blob in scs.items():
                if blob is not None:
                    scs[s] = [999999, blob[1]]
        first.end_session()
        second = _build_simple_bptk()
        second._set_state(snap)
        hist += [second.run_step() for _ in range(5, 10)]
        second.end_session()
        for i in range(10):
            _assert_step_dicts_equal(single[i], hist[i], i)

    def test_export_failure_is_swallowed(self):
        """If export_state() raises during run_step, the grid is stored as None
        (so resume replays) rather than crashing the step."""
        class _ExportRaises:
            def __init__(self, real):
                self._real = real

            def export_state(self):
                raise ValueError("boom")

            def __getattr__(self, name):
                return getattr(self._real, name)

        b = _build_simple_bptk()
        b.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                        equations=["stock", "flow"], backend="rust")
        b.run_step()
        sc = b.scenario_manager_factory.get_scenario(scenario_manager="mgr", scenario="base")
        sc.rust_model = _ExportRaises(sc.rust_model)
        b.run_step()  # export raises inside -> caught, grid set to None
        assert b.session_state["rust_state"]["mgr"]["base"] is None
        b.end_session()

    def test_resume_folds_points_overrides(self):
        """A per-step points (lookup) override recorded before the break must be
        re-applied on import so post-resume steps evaluate the overridden table."""
        new_table = [[0, 10], [5, 10], [10, 10]]
        s = [None, None,
             {"lookup_mgr": {"base": {"points": {"rate_table": new_table}}}},
             None, None, None, None, None, None, None, None]
        single = _run_session_history(_build_lookup_bptk(), ["lookup_mgr"], ["base"],
                                      ["stock", "rate"], steps=11, backend="rust",
                                      settings_per_step=s)
        resumed = _resume_history(_build_lookup_bptk, ["lookup_mgr"], ["base"],
                                  ["stock", "rate"], total_steps=11, break_after=5,
                                  settings_per_step=s)
        for i in range(11):
            _assert_step_dicts_equal(single[i], resumed[i], i)

    def test_resume_with_per_step_overrides(self):
        """Resume must replay the recorded per-step settings, not just advance the
        cursor — a constant bumped before the break must still be in effect after."""
        s = [None, None,
             {"mgr": {"base": {"constants": {"constant": 9.0}}}},
             None, None, None, None, None, None, None]
        single = _run_session_history(_build_simple_bptk(), ["mgr"], ["base"],
                                      ["stock", "flow"], steps=10,
                                      settings_per_step=s, backend="rust")
        resumed = _resume_history(_build_simple_bptk, ["mgr"], ["base"],
                                  ["stock", "flow"], total_steps=10, break_after=5,
                                  settings_per_step=s)
        for i in range(10):
            _assert_step_dicts_equal(single[i], resumed[i], i)

    def test_resume_ignores_out_of_scope_manager(self):
        """When the bptk has managers the session didn't select, replay must skip
        them (only the in-scope manager's Rust cursor is rebuilt). Guards the
        out-of-scope branch in _restore_rust_session."""
        import copy

        def build_two_managers():
            m1 = Model(starttime=1, stoptime=10, dt=1, name="m1")
            s1 = m1.stock("stock"); f1 = m1.flow("flow"); c1 = m1.constant("constant")
            s1.initial_value = 0.0; s1.equation = f1; f1.equation = c1; c1.equation = 1.0
            m2 = Model(starttime=1, stoptime=10, dt=1, name="m2")
            s2 = m2.stock("stock"); f2 = m2.flow("flow"); c2 = m2.constant("constant")
            s2.initial_value = 0.0; s2.equation = f2; f2.equation = c2; c2.equation = 5.0
            b = BPTK_Py.bptk()
            b.register_scenario_manager({"in_scope": {"model": m1}})
            b.register_scenario_manager({"out_of_scope": {"model": m2}})
            b.register_scenarios(scenario_manager="in_scope",
                                 scenarios={"base": {"constants": {"constant": 1.0}}})
            b.register_scenarios(scenario_manager="out_of_scope",
                                 scenarios={"base": {"constants": {"constant": 5.0}}})
            return b

        # Reference: in-memory session scoped to in_scope only.
        ref = _run_session_history(build_two_managers(), ["in_scope"], ["base"],
                                   ["stock", "flow"], steps=10, backend="rust")

        # Resume across a break — the out_of_scope manager exists on the factory but
        # is not in session scope, so the replay loop must continue past it.
        first = build_two_managers()
        first.begin_session(scenarios=["base"], scenario_managers=["in_scope"],
                            equations=["stock", "flow"], backend="rust")
        resumed = [first.run_step() for _ in range(5)]
        snapshot = copy.deepcopy(first.session_state)
        first.end_session()

        second = build_two_managers()
        second._set_state(snapshot)
        resumed += [second.run_step() for _ in range(5)]
        second.end_session()

        for i in range(10):
            _assert_step_dicts_equal(ref[i], resumed[i], i)
            assert "out_of_scope" not in resumed[i]

    def test_resume_multiple_breaks(self):
        """Resume repeatedly (every step is its own process) — the stateless
        server case with externalize_state_completely=True. Each step replays the
        whole prior history; results must still match a single-process run."""
        import copy
        single = _run_session_history(_build_simple_bptk(), ["mgr"], ["base"],
                                      ["stock", "flow"], steps=8, backend="rust")

        # Drive the session one step per fresh bptk, threading session_state through.
        state = None
        resumed = []
        for i in range(8):
            b = _build_simple_bptk()
            if state is None:
                b.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                                equations=["stock", "flow"], backend="rust")
            else:
                b._set_state(state)
            resumed.append(b.run_step())
            state = copy.deepcopy(b.session_state)

        for i in range(8):
            _assert_step_dicts_equal(single[i], resumed[i], i)


class TestRustResumeStochastic:
    """Seed plumbing for stochastic Rust sessions.

    Resume contract (no-replay memo import): the mid-stream RNG position cannot be
    recovered, so a resumed stochastic session does NOT reproduce the single-process
    trajectory bit-for-bit. Instead:
      * already-computed (exported) steps are preserved exactly;
      * post-resume draws are re-seeded per cursor position, so they are
        non-degenerate (not a repeated constant) and deterministic given the
        persisted seed, but follow a different path than an uninterrupted run.
    The seed is still persisted — for the initial in-process draws and to make the
    resumed continuation deterministic."""

    @staticmethod
    def _build_stochastic_bptk():
        def build():
            model = Model(starttime=0, stoptime=10, dt=1, name="stochastic_step")
            # Accumulate stochastic draws into a stock so divergence compounds and
            # is easy to detect, plus expose the raw draws.
            draw = model.converter("draw")
            draw.equation = sd.normal(100, 15) + sd.poisson(4) + sd.random(0, 1)
            total = model.stock("total")
            total.initial_value = 0.0
            inflow = model.flow("inflow")
            inflow.equation = draw
            total.equation = inflow
            b = BPTK_Py.bptk()
            b.register_scenario_manager({"mgr": {"model": model}})
            b.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")
            return b
        return build

    def test_same_seed_is_reproducible(self):
        """Two independent Rust sessions with the same seed produce identical
        stochastic trajectories."""
        build = self._build_stochastic_bptk()
        a = _run_session_history(build(), ["mgr"], ["base"], ["draw", "total"],
                                 steps=11, backend="rust")
        # Force the same seed on both runs.
        b_bptk = build()
        b_bptk.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                             equations=["draw", "total"], backend="rust", seed=12345)
        # Re-run `a` with the explicit seed too, so both share it.
        a_bptk = build()
        a_bptk.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                             equations=["draw", "total"], backend="rust", seed=12345)
        seeded_a, seeded_b = [], []
        for _ in range(11):
            seeded_a.append(a_bptk.run_step())
            seeded_b.append(b_bptk.run_step())
        a_bptk.end_session()
        b_bptk.end_session()
        for i in range(11):
            _assert_step_dicts_equal(seeded_a[i], seeded_b[i], i)

    def test_different_seed_diverges(self):
        """Sanity check the seed actually drives the RNG: different seeds give
        different stochastic trajectories."""
        build = self._build_stochastic_bptk()
        b1 = build(); b2 = build()
        b1.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                         equations=["total"], backend="rust", seed=1)
        b2.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                         equations=["total"], backend="rust", seed=2)
        h1, h2 = [], []
        for _ in range(11):
            h1.append(b1.run_step())
            h2.append(b2.run_step())
        b1.end_session(); b2.end_session()
        # The accumulated totals at the final step should differ.
        last1 = list(h1[-1]["mgr"]["base"]["total"].values())[0]
        last2 = list(h2[-1]["mgr"]["base"]["total"].values())[0]
        assert last1 != last2, "different seeds produced identical trajectories"

    def test_resume_stochastic_preserves_past_diverges_future(self):
        """A seeded stochastic session, broken mid-run and resumed on a fresh bptk
        via memo import: the exported (past) steps are preserved exactly, while the
        post-resume steps diverge from the single-process run (the RNG position is
        not restored). This is the documented trade-off of the no-replay import."""
        build = self._build_stochastic_bptk()
        break_after = 5
        single = build()
        single.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                             equations=["draw", "total"], backend="rust", seed=777)
        single_hist = [single.run_step() for _ in range(11)]
        single.end_session()

        resumed = _resume_history(build, ["mgr"], ["base"], ["draw", "total"],
                                  total_steps=11, break_after=break_after, seed=777)

        # Past (exported) steps: identical to the single-process run.
        for i in range(break_after):
            _assert_step_dicts_equal(single_hist[i], resumed[i], i)

        # Post-resume steps: the accumulated total diverges (RNG re-seeded on import).
        single_last = list(single_hist[-1]["mgr"]["base"]["total"].values())[0]
        resumed_last = list(resumed[-1]["mgr"]["base"]["total"].values())[0]
        assert single_last != resumed_last, "expected post-resume divergence"

    def test_resume_stochastic_is_nondegenerate_and_deterministic(self):
        """Post-resume draws must NOT collapse to a repeated constant (per-position
        re-seeding), and two resumes with the same persisted seed must agree."""
        build = self._build_stochastic_bptk()

        def draws_after_resume():
            hist = _resume_history(build, ["mgr"], ["base"], ["draw", "total"],
                                   total_steps=11, break_after=5, seed=777)
            out = []
            for step in hist[5:]:
                ts = step["mgr"]["base"]["draw"]
                out.append(ts[list(ts.keys())[-1]])
            return out

        d1 = draws_after_resume()
        d2 = draws_after_resume()
        assert len(set(round(x, 9) for x in d1)) > 1, "post-resume draws degenerated to a constant"
        assert all(abs(a - b) < 1e-12 for a, b in zip(d1, d2)), "same seed gave different resumes"

    def test_seed_is_none_or_passthrough(self):
        """The seed is None-or-not-None: stored verbatim, never auto-generated.
        Deterministic models leave it None (no RNG → seed never matters); a
        stochastic model that wants reproducible resume passes one explicitly."""
        build = self._build_stochastic_bptk()

        # No seed given → stays None (for both backends).
        b = build()
        b.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                        equations=["total"], backend="rust")
        assert b.session_state["backend_seed"] is None
        b.end_session()

        p = build()
        p.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                        equations=["total"], backend="python")
        assert p.session_state["backend_seed"] is None
        p.end_session()

        # Explicit seed → stored verbatim.
        s = build()
        s.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                        equations=["total"], backend="rust", seed=98765)
        assert s.session_state["backend_seed"] == 98765
        s.end_session()


class _FakeRedis:
    """Minimal in-memory stand-in for a redis.Redis client (dict-backed)."""

    def __init__(self):
        self._store = {}

    def set(self, key, value):
        self._store[key] = value
        return True

    def get(self, key):
        return self._store.get(key)

    def delete(self, key):
        existed = key in self._store
        self._store.pop(key, None)
        return 1 if existed else 0

    def expire(self, key, seconds):
        return True


class TestRustResumeThroughAdapters:
    """The rust_state grid must survive the external-state serialisation used by
    the Postgres and Redis adapters (jsonpickle), not just the FileAdapter (JSON)."""

    def test_rust_state_survives_jsonpickle_roundtrip(self):
        """jsonpickle is the serializer used by BOTH the Postgres and Redis adapters.
        Confirm the exported grid round-trips through it byte-for-value."""
        import jsonpickle
        b = _build_simple_bptk()
        b.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                        equations=["stock", "flow"], backend="rust")
        for _ in range(5):
            b.run_step()
        blob = b.session_state["rust_state"]["mgr"]["base"]
        restored = jsonpickle.decode(jsonpickle.encode(b.session_state, make_refs=False))
        b.end_session()
        rblob = restored["rust_state"]["mgr"]["base"]
        assert rblob[0] == blob[0]                       # cursor
        assert set(rblob[1].keys()) == set(blob[1].keys())  # all entities
        for name in blob[1]:
            assert rblob[1][name] == blob[1][name]       # grid values

    @pytest.mark.requires_extra("server")
    def test_stateless_cycle_via_redis_adapter_matches_single(self):
        """Full save/load cycle through a real RedisAdapter (in-memory fake client),
        externalising after every step, must match a single-process run."""
        import copy, datetime
        from BPTK_Py.externalstateadapter.externalStateAdapter import InstanceState
        from BPTK_Py.externalstateadapter.redis_adapter import RedisAdapter

        single = _run_session_history(_build_simple_bptk(), ["mgr"], ["base"],
                                      ["stock", "flow"], steps=10, backend="rust")

        adapter = RedisAdapter(redis_client=_FakeRedis(), compress=True)
        b = _build_simple_bptk()
        b.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                        equations=["stock", "flow"], backend="rust")
        cycled = []
        for _ in range(10):
            cycled.append(b.run_step())
            adapter.save_instance(InstanceState(state=copy.deepcopy(b.session_state),
                                                instance_id="c",
                                                time=datetime.datetime.now(),
                                                timeout={}, step=b.session_state["step"]))
            b.end_session()
            loaded = adapter.load_instance("c").state
            b = _build_simple_bptk()
            b._set_state(loaded)
        b.end_session()

        for i in range(10):
            _assert_step_dicts_equal(single[i], cycled[i], i)


# ---------------------------------------------------------------------------
# Tests: feedback loops through the bptk layer
#
# These are the tests that would have caught the beergame blocker. A model the
# engine refuses raises RustBackendError, so a comparison cannot pass by running
# Python twice.
# ---------------------------------------------------------------------------

class TestDelayFeedbackLoop:
    """A loop broken only by a delay must run on the Rust backend, not fall back."""

    def _build_loop_bptk(self):
        model = Model(starttime=1, stoptime=5, dt=1, name="delay_loop")
        a = model.converter("a")
        b = model.converter("b")
        c = model.converter("c")
        d = model.converter("d")
        a.equation = d + 1.0
        b.equation = a * 2.0
        c.equation = b + 1.0
        d.equation = sd.delay(model, c, 1.0, 0.0)

        bptk = BPTK_Py.bptk()
        bptk.register_scenario_manager({"mgr": {"model": model}})
        bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")
        return bptk

    def test_run_scenarios_parity(self):
        bptk = self._build_loop_bptk()
        py, rust = _run_both(bptk, "mgr", ["base"], ["a", "b", "c", "d"])
        assert_frame_equal(py, rust, atol=1e-10)

    def test_step_parity(self):
        bptk_py_run = self._build_loop_bptk()
        bptk_rust_run = self._build_loop_bptk()
        equations = ["a", "b", "c", "d"]

        py_history = _run_session_history(
            bptk_py_run, ["mgr"], ["base"], equations, steps=5, backend="python")
        rust_history = _run_session_history(
            bptk_rust_run, ["mgr"], ["base"], equations, steps=5, backend="rust")

        assert len(py_history) == len(rust_history)
        for i, (py_step, rust_step) in enumerate(zip(py_history, rust_history)):
            _assert_step_dicts_equal(py_step, rust_step, i)


# ---------------------------------------------------------------------------
# Tests: the model handle crossing threads
#
# A threaded WSGI server (Flask's dev server, uwsgi with threads) serves consecutive
# requests on different threads, while the runner keeps `sc.rust_model` on the
# Scenario between requests — so the handle really does travel between threads. With
# `#[pyclass(unsendable)]` that killed the process with a PyO3 PanicException on the
# second request.
# ---------------------------------------------------------------------------

class TestRustHandleAcrossThreads:

    def test_steps_from_different_threads(self):
        """Each step runs in its own thread, as a threaded server would do."""
        import threading

        equations = ["stock", "flow"]
        rust_bptk = _build_simple_bptk()
        rust_bptk.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                               equations=equations, backend="rust")
        collected, failures = [], []

        def one_step():
            try:
                collected.append(rust_bptk.run_step())
            except BaseException as e:            # PyO3 panics are BaseExceptions
                failures.append(e)

        try:
            for _ in range(5):
                thread = threading.Thread(target=one_step)
                thread.start()
                thread.join()
        finally:
            rust_bptk.end_session()

        assert not failures, "stepping from another thread failed: {!r}".format(failures[0])
        assert len(collected) == 5

        py_bptk = _build_simple_bptk()
        py_history = _run_session_history(py_bptk, ["mgr"], ["base"], equations,
                                         steps=5, backend="python")
        for i, (py_step, rust_step) in enumerate(zip(py_history, collected)):
            _assert_step_dicts_equal(py_step, rust_step, i)

    def test_run_scenarios_from_another_thread(self):
        """A whole-run simulation started on a thread other than the one that built
        the bptk instance."""
        import threading

        bptk = _build_simple_bptk()
        results, failures = [], []

        def run():
            try:
                results.append(bptk.run_scenarios(
                    scenario_managers=["mgr"], scenarios=["base"],
                    equations=["stock"], backend="rust"))
            except BaseException as e:
                failures.append(e)

        thread = threading.Thread(target=run)
        thread.start()
        thread.join()

        assert not failures, "running on another thread failed: {!r}".format(failures[0])
        assert not results[0].empty


# ---------------------------------------------------------------------------
# Tests: overrides passed with the *first* run_step
#
# init() evaluates step 0 (t == starttime) and its values are what the first
# run_step() returns, so the per-step settings of that first call must be applied
# before init(). Overriding a constant in round 1 was silently ignored by the Rust
# backend until 2026-08-11 — invisible whenever the override happened to equal the
# model's own default, which is exactly the case in the beergame's first round.
# ---------------------------------------------------------------------------

class TestRustFirstStepOverride:

    def _bptk(self):
        """`constant` defaults to 1.0 in the model; the tests override it to 7.0."""
        return _build_simple_bptk()

    def test_constant_override_in_first_step(self):
        equations = ["stock", "flow", "constant"]
        # deliberately different from both the model default (1.0) and the scenario
        # value, so an ignored override cannot pass unnoticed
        settings = [{"mgr": {"base": {"constants": {"constant": 7.0}}}} for _ in range(4)]

        py_history = _run_session_history(self._bptk(), ["mgr"], ["base"], equations,
                                         steps=4, settings_per_step=settings,
                                         backend="python")
        rust_history = _run_session_history(self._bptk(), ["mgr"], ["base"], equations,
                                           steps=4, settings_per_step=settings,
                                           backend="rust")

        # The override must be visible in the very first step, not from the second on.
        first_step = rust_history[0]["mgr"]["base"]
        starttime_key = sorted(first_step["constant"].keys())[0]
        assert first_step["constant"][starttime_key] == 7.0, \
            "override passed with the first run_step was ignored: {}".format(first_step)

        for i, (py_step, rust_step) in enumerate(zip(py_history, rust_history)):
            _assert_step_dicts_equal(py_step, rust_step, i)

    def test_points_override_in_first_step(self):
        def build():
            # A fresh Model per session: change_points() mutates model.points, so a
            # shared model would leak the Python run's override into the Rust run's
            # to_json() and mask the bug.
            model = Model(starttime=1, stoptime=5, dt=1, name="first_step_points")
            out = model.converter("out")
            model.points["tbl"] = [(float(t), 100.0) for t in range(1, 6)]
            out.equation = sd.lookup(sd.time(), "tbl")

            bptk = BPTK_Py.bptk()
            bptk.register_scenario_manager({"mgr": {"model": model}})
            bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")
            return bptk

        overridden = [[float(t), 100.0 + 10.0 * t] for t in range(1, 6)]
        settings = [{"mgr": {"base": {"points": {"tbl": overridden}}}} for _ in range(3)]

        py_history = _run_session_history(build(), ["mgr"], ["base"], ["out"], steps=3,
                                         settings_per_step=settings, backend="python")
        rust_history = _run_session_history(build(), ["mgr"], ["base"], ["out"], steps=3,
                                           settings_per_step=settings, backend="rust")

        first_step = rust_history[0]["mgr"]["base"]["out"]
        assert list(first_step.values())[0] == 110.0, \
            "points override passed with the first run_step was ignored: {}".format(first_step)

        for i, (py_step, rust_step) in enumerate(zip(py_history, rust_history)):
            _assert_step_dicts_equal(py_step, rust_step, i)

    def test_stochastic_steps_from_different_threads(self):
        """The RNG sits behind a Mutex since the unsendable fix. Stepping a stochastic
        model from different threads must neither deadlock nor change the trajectory a
        given seed produces."""
        import threading

        def build():
            model = Model(starttime=1, stoptime=6, dt=1, name="threaded_stochastic")
            draw = model.converter("draw")
            total = model.stock("total")
            inflow = model.flow("inflow")
            draw.equation = sd.normal(100.0, 10.0)
            inflow.equation = draw
            total.initial_value = 0.0
            total.equation = inflow

            bptk = BPTK_Py.bptk()
            bptk.register_scenario_manager({"mgr": {"model": model}})
            bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")
            return bptk

        equations = ["draw", "total"]

        threaded_bptk = build()
        threaded_bptk.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                                   equations=equations, backend="rust", seed=42)
        threaded, failures = [], []

        def one_step():
            try:
                threaded.append(threaded_bptk.run_step())
            except BaseException as e:
                failures.append(e)

        try:
            for _ in range(6):
                thread = threading.Thread(target=one_step)
                thread.start()
                thread.join(timeout=30)
                assert not thread.is_alive(), "stepping deadlocked on the RNG mutex"
        finally:
            threaded_bptk.end_session()

        assert not failures, "stochastic stepping across threads failed: {!r}".format(failures[0])

        single = _run_session_history(build(), ["mgr"], ["base"], equations, steps=6,
                                     backend="rust", seed=42)
        for i, (single_step, threaded_step) in enumerate(zip(single, threaded)):
            _assert_step_dicts_equal(single_step, threaded_step, i)


class TestAnArrayedElementAskedForByItsName:
    """run_scenarios and a session report it with its cells and leave it out, on both
    engines; they used to answer a column of zeros."""

    def _bptk(self):
        instance = BPTK_Py.bptk()
        instance.register_scenario_manager({"mgr": {"model": build_workforce_model()}})
        instance.register_scenarios(scenarios={"base": {}}, scenario_manager="mgr")
        return instance

    _MESSAGE = '"headcount" is an array and has no values of its own. Did you maybe mean one of ' \
               '"headcount[junior]", "headcount[mid]", "headcount[senior]"?'

    @pytest.mark.parametrize("backend", ["python", "rust"])
    def test_run_scenarios(self, backend):
        clear_log()
        df = self._bptk().run_scenarios(scenario_managers=["mgr"], scenarios=["base"],
                                        equations=["headcount", "total_headcount"], backend=backend)

        assert list(df.columns) == ["total_headcount"]
        assert "[ERROR] " + self._MESSAGE in read_log()

    @pytest.mark.parametrize("backend", ["python", "rust"])
    def test_a_session(self, backend):
        clear_log()
        instance = self._bptk()
        instance.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                               equations=["headcount", "total_headcount"], backend=backend)

        assert instance.run_step() == {"mgr": {"base": {"total_headcount": {0.0: 155.0}}}}
        assert "[ERROR] begin_session: " + self._MESSAGE in read_log()


class TestCellsAskedForAsInXmile:
    """`name[1,germany]` names a cell, and an asterisk sums over its dimension, as in
    Stella - the spelling the pages of models compiled from XMILE use."""

    def _bptk(self, manager):
        instance = BPTK_Py.bptk()
        instance.register_scenario_manager({manager: {"model": build_workforce_model()},
                                            manager + "_matrix": {"model": build_matrix_model()}})
        instance.register_scenarios(scenarios={"base": {}}, scenario_manager=manager)
        instance.register_scenarios(scenarios={"base": {}}, scenario_manager=manager + "_matrix")
        return instance

    @pytest.mark.parametrize("backend", ["python", "rust"])
    def test_an_asterisk_sums_and_a_label_names_a_cell(self, backend):
        df = self._bptk("xmile_cells_" + backend).run_scenarios(
            scenario_managers=["xmile_cells_" + backend], scenarios=["base"],
            equations=["headcount[*]", "total_headcount", "headcount[JUNIOR]", "headcount[junior]"],
            backend=backend)

        assert list(df.columns) == ["headcount[*]", "total_headcount", "headcount[JUNIOR]", "headcount[junior]"]
        assert df["headcount[*]"].tolist() == pytest.approx(df["total_headcount"].tolist())
        assert df["headcount[JUNIOR]"].tolist() == df["headcount[junior]"].tolist()

    @pytest.mark.parametrize("backend", ["python", "rust"])
    def test_a_row_of_a_matrix(self, backend):
        manager = "xmile_rows_{}_matrix".format(backend)
        df = self._bptk(manager[:-len("_matrix")]).run_scenarios(
            scenario_managers=[manager], scenarios=["base"],
            equations=["allocation[1,*]", "allocation[*,*]", "allocation[0,1]"], backend=backend)

        assert df.iloc[0].tolist() == [9.0, 14.0, 3.0]

    @pytest.mark.parametrize("backend", ["python", "rust"])
    def test_a_label_the_dimension_does_not_have_is_reported(self, backend):
        clear_log()
        df = self._bptk("xmile_unknown_" + backend).run_scenarios(
            scenario_managers=["xmile_unknown_" + backend], scenarios=["base"],
            equations=["headcount[trainee]", "total_headcount"], backend=backend)

        assert list(df.columns) == ["total_headcount"]
        assert 'No simulation model containing equation "headcount[trainee]"' in read_log()

    @pytest.mark.parametrize("backend", ["python", "rust"])
    def test_a_session(self, backend):
        instance = self._bptk("xmile_session_" + backend)
        instance.begin_session(scenarios=["base"], scenario_managers=["xmile_session_" + backend],
                               equations=["headcount[*]", "total_headcount"], backend=backend)

        step = instance.run_step()["xmile_session_" + backend]["base"]
        assert step["headcount[*]"] == pytest.approx(step["total_headcount"])


class TestASessionWithAnUnknownEquation:
    """A misspelt equation in a session used to vanish: Python logged a `[WARN]` to
    the log file only, the engine said nothing at all."""

    @pytest.mark.parametrize("backend", ["python", "rust"])
    def test_it_is_reported_and_the_known_ones_run(self, backend):
        clear_log()
        bptk = _build_simple_bptk()
        bptk.begin_session(scenarios=["base"], scenario_managers=["mgr"],
                           equations=["stock", "stok"], backend=backend)
        result = bptk.run_step()

        assert 'begin_session: No simulation model containing equation "stok". ' \
               'Did you maybe mean one of "stock' in read_log()
        assert list(result["mgr"]["base"].keys()) == ["stock"]


# ---------------------------------------------------------------------------
# Tests: how loudly a mid-session fallback is reported
#
# Falling back to Python on the first step is harmless. Falling back later is not: the
# Python backend has no record of the rounds the Rust engine already played, so it
# rebuilds that history from the settings of the current step and anything stateful
# comes out wrong. Measured on a stock model: continuing a Rust session in Python from
# round 4 gave 24 instead of 18. That must not be reported as a mere [WARN].
# ---------------------------------------------------------------------------

@pytest.mark.allow_rust_unused
class TestASessionCannotChangeEngines:
    """A session that cannot go on with the engine ends, rather than finishing in Python.

    The Python backend has no record of the rounds the engine already played - its memo
    lives in the engine, not in `scenario_cache` - so it would rebuild that history from
    the settings current now, and anything carrying state would come out wrong and stay
    wrong. That used to be a `[WARN]` on the first step and an `[ERROR]` later.
    """

    def _bptk(self):
        return _build_simple_bptk()

    def _fail_rust_from_step(self, monkeypatch, threshold):
        """Make the Rust step path raise once the session has reached `threshold`."""
        original = SdRunner._run_scenario_step_rust

        def maybe_raise(self, sc, step, settings, scenario_manager, scenario, equations, context, seed=None):
            if float(step) >= threshold:
                raise ValueError("simulated engine failure")
            return original(self, sc, step, settings, scenario_manager, scenario, equations, context, seed=seed)

        monkeypatch.setattr(SdRunner, "_run_scenario_step_rust", maybe_raise)

    def test_a_failure_on_the_first_step_raises(self, monkeypatch):
        self._fail_rust_from_step(monkeypatch, threshold=0.0)

        with pytest.raises(RustBackendError, match="simulated engine failure"):
            _run_session_history(self._bptk(), ["mgr"], ["base"], ["stock"],
                                 steps=3, backend="rust")

    def test_a_failure_after_the_session_advanced_raises(self, monkeypatch):
        """The dangerous one: three steps have been played on the engine, and Python
        cannot see them."""
        self._fail_rust_from_step(monkeypatch, threshold=3.0)

        with pytest.raises(RustBackendError, match="simulated engine failure"):
            _run_session_history(self._bptk(), ["mgr"], ["base"], ["stock"],
                                 steps=4, backend="rust")


# ---------------------------------------------------------------------------
#  Arrayed models across the layers above the engine
#
#  The parity of the arrayed *expressions* is in tests/test_parity_multidimensional.py,
#  which loads the engine directly. What is left, and what this section covers, is
#  everything the layers add on top: scenario constants addressing a bracketed
#  sub-element name, the result frames, and the step-by-step cursor.
# ---------------------------------------------------------------------------

from tests.helpers.arrayed_fixtures import (  # noqa: E402
    LEVELS,
    _build_biflow_bptk,
    _build_matrix_bptk,
    _build_stateful_bptk,
    _build_workforce_bptk,
)

WORKFORCE_EQUATIONS = (
    [f"headcount[{level}]" for level in LEVELS]
    + [f"cost[{level}]" for level in LEVELS]
    + ["total_headcount", "total_cost", "average_salary"]
)


class TestArrayedRunScenarios:
    """The flagship and the matrix companion through `run_scenarios` on both backends."""

    def test_workforce_df_parity(self):
        bptk = _build_workforce_bptk(manager_name="arr_df_mgr")
        py, rust = _run_both(bptk, "arr_df_mgr", ["base"], WORKFORCE_EQUATIONS)
        assert_frame_equal(py, rust)

    def test_workforce_json_parity(self):
        bptk = _build_workforce_bptk(manager_name="arr_json_mgr")
        py, rust = _run_both(bptk, "arr_json_mgr", ["base"], WORKFORCE_EQUATIONS,
                             return_format="json")
        assert py == rust

    def test_a_constant_override_on_a_bracketed_name(self):
        """`hiring_rate[junior]` is a scenario constant addressing a sub-element.

        Both backends have to apply it to the sub-element rather than to the parent,
        and the second scenario must actually differ from the first - otherwise this
        would pass while the override was silently ignored.
        """
        bptk = _build_workforce_bptk(manager_name="arr_override_mgr")
        py, rust = _run_both(bptk, "arr_override_mgr", ["base", "hiring_freeze"],
                             ["headcount[junior]"])
        assert_frame_equal(py, rust)

        columns = list(py.columns)
        assert len(columns) == 2, columns
        base = py[[c for c in columns if c.endswith("base_headcount[junior]")][0]]
        frozen = py[[c for c in columns if c.endswith("freeze_headcount[junior]")][0]]
        assert frozen.iloc[-1] < base.iloc[-1]

    def test_matrix_companion_parity(self):
        bptk = _build_matrix_bptk()
        py, rust = _run_both(bptk, "matrix_mgr", ["base"], ["weighted[0]", "weighted[1]"])
        assert_frame_equal(py, rust)


class TestArrayedRunStepParity:
    """The same models stepped in lockstep, including a per-step arrayed constant."""

    def test_workforce_step_parity(self):
        _interleave_step(lambda: _build_workforce_bptk(manager_name="arr_step_mgr"),
                         ["arr_step_mgr"], ["base"], WORKFORCE_EQUATIONS, steps=6)

    def test_matrix_companion_step_parity(self):
        _interleave_step(_build_matrix_bptk, ["matrix_mgr"], ["base"],
                         ["weighted[0]", "weighted[1]"], steps=3)

    def test_a_per_step_constant_on_a_bracketed_name(self):
        """`set_constant` mid-session on a sub-element name, on both backends.

        The bracketed name is the part that used to be doubtful: the settings dict
        addresses `salary[junior]`, which is a flattened entity on the Rust side and a
        sub-element on the Python side.
        """
        settings = [
            None,
            None,
            {"arr_setting_mgr": {"base": {"constants": {"salary[junior]": 80000.0}}}},
            None,
        ]
        _interleave_step(lambda: _build_workforce_bptk(manager_name="arr_setting_mgr"),
                         ["arr_setting_mgr"], ["base"],
                         ["cost[junior]", "total_cost"], steps=4,
                         settings_per_step=settings)

    def test_the_per_step_constant_actually_changes_the_result(self):
        """Guards the test above: a silently ignored setting would keep it green."""
        settings = [
            None,
            None,
            {"arr_effect_mgr": {"base": {"constants": {"salary[junior]": 1.0}}}},
        ]
        history = _run_session_history(
            _build_workforce_bptk(manager_name="arr_effect_mgr"),
            ["arr_effect_mgr"], ["base"], ["cost[junior]"], steps=3,
            settings_per_step=settings, backend="rust")

        def cost(step):
            values = history[step]["arr_effect_mgr"]["base"]["cost[junior]"]
            return values[max(values)]

        assert cost(2) < cost(1) / 100.0


BIFLOW_EQUATIONS = ["level[shrinking]", "level[growing]",
                    "net[shrinking]", "net[growing]", "total"]

STATEFUL_EQUATIONS = [f"{name}[{index}]"
                      for name in ("smoothed", "trended", "delayed")
                      for index in ("low", "high")]


class TestArrayedElementKindsAboveTheEngine:
    """Two model shapes the two flagship fixtures cannot reach.

    The flagship has no biflow - every one of its flows is a flow - and no stateful
    function, so the layers above the engine never saw either over an array. Both are
    element kinds rather than expressions, which is exactly what these layers handle:
    the result frame, the scenario cursor and the session's own state.
    """

    def test_an_arrayed_biflow_through_run_scenarios(self):
        bptk = _build_biflow_bptk(manager_name="arr_bf_df_mgr")
        py, rust = _run_both(bptk, "arr_bf_df_mgr", ["base"], BIFLOW_EQUATIONS)
        assert_frame_equal(py, rust)
        # The point of a biflow: one index runs negative, which a flow could not.
        assert py[[c for c in py.columns if "shrinking" in c and "level" in c][0]].iloc[-1] < 0.0

    def test_an_arrayed_biflow_stepped_in_lockstep(self):
        _interleave_step(lambda: _build_biflow_bptk(manager_name="arr_bf_step_mgr"),
                         ["arr_bf_step_mgr"], ["base"], BIFLOW_EQUATIONS, steps=5)

    def test_arrayed_stateful_functions_through_run_scenarios(self):
        bptk = _build_stateful_bptk(manager_name="arr_sf_df_mgr")
        py, rust = _run_both(bptk, "arr_sf_df_mgr", ["base"], STATEFUL_EQUATIONS)
        assert_frame_equal(py, rust)

    def test_arrayed_stateful_functions_stepped_in_lockstep(self):
        """The session carries one history per sub-element, not one per element.

        Step mode is where that could go wrong without any expression being wrong: the
        engine keeps its stateful values in the session, and a key that forgot the index
        would let two indices share one smoothed value.
        """
        _interleave_step(lambda: _build_stateful_bptk(manager_name="arr_sf_step_mgr"),
                         ["arr_sf_step_mgr"], ["base"], STATEFUL_EQUATIONS, steps=5)


# ---------------------------------------------------------------------------
# Tests: user-defined functions on the Rust engine
# ---------------------------------------------------------------------------

def _scaling_model(name="callback_model"):
    """A model whose converter is computed by a Python function."""
    model = Model(starttime=0, stoptime=5, dt=1, name=name)
    model.function("scale", lambda model, t, x: 2 * x + t)
    source = model.converter("source")
    source.equation = 3.0
    scaled = model.converter("scaled")
    scaled.equation = model.functions["scale"](source)
    return model


class TestCustomFunctionsOnRust:
    """A custom function runs in Rust, calling back into Python at its own node."""

    def test_a_custom_function_matches_the_python_engine(self):
        python = _scaling_model().simulate(["scaled"], backend="python")
        rust = _scaling_model().simulate(["scaled"], backend="rust")
        assert rust["scaled"].tolist() == pytest.approx(python["scaled"].tolist())

    def test_a_custom_function_in_a_stock_reads_the_previous_step(self):
        """A stock's equation is evaluated at t-dt, and its arguments travel with it."""
        def build():
            model = Model(starttime=0, stoptime=5, dt=1, name="callback_stock")
            model.function("identity", lambda model, t, x: x)
            stock = model.stock("stock")
            stock.initial_value = 0.0
            flow = model.flow("flow")
            flow.equation = 1.0
            stock.equation = model.functions["identity"](flow)
            return model

        python = build().simulate(["stock"], backend="python")
        rust = build().simulate(["stock"], backend="rust")
        assert rust["stock"].tolist() == pytest.approx(python["stock"].tolist())
        # And the values themselves: one per step, integrated from the step before.
        assert rust["stock"].tolist() == pytest.approx([0.0, 1.0, 2.0, 3.0, 4.0, 5.0])

    def test_an_elementwise_function_runs_per_index(self):
        def build():
            model = Model(starttime=0, stoptime=3, dt=1, name="callback_arrayed")
            model.function("double", lambda model, t, x: 2 * x)
            vector = model.converter("v")
            vector.setup_vector(3, [1.0, 2.0, 3.0])
            out = model.converter("out")
            out.equation = model.functions["double"](vector)
            return model

        names = ["out[0]", "out[1]", "out[2]"]
        python = build().simulate(names, backend="python")
        rust = build().simulate(names, backend="rust")
        for name in names:
            assert rust[name].tolist() == pytest.approx(python[name].tolist())

    def test_a_variadic_function_runs(self):
        def build():
            model = Model(starttime=0, stoptime=3, dt=1, name="callback_variadic")
            model.function("constant_five", lambda model, t, *args: 5.0)
            source = model.converter("source")
            source.equation = 1.0
            out = model.converter("out")
            out.equation = model.functions["constant_five"](source, source)
            return model

        rust = build().simulate(["out"], backend="rust")
        assert rust["out"].tolist() == pytest.approx([5.0] * 4)

    def test_a_run_says_that_part_of_it_is_python(self):
        """Not a fallback and nothing is wrong - but it is not what was asked for, and it
        is why a run with many callbacks can be slower than expected."""
        importlib.reload(logmod)
        logmod.logfire_enabled = False
        logmod.loglevel = "WARN"
        clear_log()

        _scaling_model("says_so").simulate(["scaled"], backend="rust")

        content = read_log()
        assert "[WARN]" in content
        assert "'scale'" in content or "scale" in content
        assert "runs on the Rust engine" in content
        # A warning, not a fallback: the guard in conftest must not read it as one.
        assert "falling back" not in content.lower()

    def test_run_scenarios_matches_across_backends(self):
        def bptk_with(model_name, manager):
            bptk = BPTK_Py.bptk()
            bptk.register_scenario_manager({manager: {"model": _scaling_model(model_name)}})
            bptk.register_scenarios(scenarios={"base": {}}, scenario_manager=manager)
            return bptk

        python = bptk_with("cb_py", "cb_py_mgr").run_scenarios(
            scenario_managers=["cb_py_mgr"], scenarios=["base"],
            equations=["scaled"], backend="python")
        rust = bptk_with("cb_rs", "cb_rs_mgr").run_scenarios(
            scenario_managers=["cb_rs_mgr"], scenarios=["base"],
            equations=["scaled"], backend="rust")

        assert list(rust.columns) == list(python.columns)
        for column in python.columns:
            assert rust[column].tolist() == pytest.approx(python[column].tolist())


class TestCustomFunctionRegistration:
    """The engine says what it needs and refuses to run without it."""

    def _loaded(self, model=None):
        from BPTK_Py._rust_engine import RustSdEngine

        model = model or _scaling_model("registration_model")
        return model, RustSdEngine().load_model(model.to_json())

    def test_a_loaded_model_lists_what_it_needs(self):
        model, rust_model = self._loaded()
        assert rust_model.required_functions() == ["scale"]
        assert rust_model.registered_functions() == []

        model.register_rust_functions(rust_model)
        assert rust_model.required_functions() == []
        assert rust_model.registered_functions() == ["scale"]

    def test_running_without_registration_names_what_is_missing(self):
        _, rust_model = self._loaded()
        with pytest.raises(ValueError, match="'scale'"):
            rust_model.simulate(["scaled"])
        with pytest.raises(ValueError, match="not registered"):
            rust_model.init(["scaled"])

    def test_registering_a_name_the_model_does_not_call_raises(self):
        _, rust_model = self._loaded()
        with pytest.raises(ValueError, match="does not call a function named 'nope'"):
            rust_model.register_function("nope", lambda t: 1.0)

    def test_a_function_that_raises_surfaces_its_traceback(self):
        model = Model(starttime=0, stoptime=3, dt=1, name="callback_raises")

        def explode(model, t):
            raise ZeroDivisionError("no")

        model.function("explode", explode)
        out = model.converter("out")
        out.equation = model.functions["explode"]()

        from BPTK_Py._rust_engine import RustSdEngine
        rust_model = RustSdEngine().load_model(model.to_json())
        model.register_rust_functions(rust_model)

        with pytest.raises(RuntimeError) as error:
            rust_model.simulate(["out"])
        message = str(error.value)
        assert "explode" in message
        assert "ZeroDivisionError" in message
        # The traceback, so the line inside the user's function is visible.
        assert "Traceback" in message

    def test_a_function_that_answers_with_something_else_raises(self):
        model = Model(starttime=0, stoptime=3, dt=1, name="callback_not_a_number")
        model.function("wordy", lambda model, t: "seven")
        out = model.converter("out")
        out.equation = model.functions["wordy"]()

        from BPTK_Py._rust_engine import RustSdEngine
        rust_model = RustSdEngine().load_model(model.to_json())
        model.register_rust_functions(rust_model)

        with pytest.raises(RuntimeError, match="wordy"):
            rust_model.simulate(["out"])

    def test_a_function_that_raises_while_stepping_is_the_same_error(self):
        """`simulate`, `init` and `step` report a failing function alike."""
        model = Model(starttime=0, stoptime=3, dt=1, name="callback_raises_late")
        model.function("late", lambda model, t: 1.0 if t < 2 else 1 / 0)
        out = model.converter("out")
        out.equation = model.functions["late"]()

        from BPTK_Py._rust_engine import RustSdEngine
        rust_model = RustSdEngine().load_model(model.to_json())
        model.register_rust_functions(rust_model)

        rust_model.init(["out"])
        rust_model.step()
        with pytest.raises(RuntimeError, match="ZeroDivisionError"):
            rust_model.step()

    def test_a_name_without_a_callable_on_the_model_raises(self):
        model, rust_model = self._loaded()
        del model.fn["scale"]
        with pytest.raises(ValueError, match="nothing is registered"):
            model.register_rust_functions(rust_model)


# ---------------------------------------------------------------------------
# Tests: the hybrid boundary
# ---------------------------------------------------------------------------

def _model_with_agents(name, with_custom_function):
    """A model that has agents, and optionally a custom function as well."""
    from BPTK_Py import Agent

    model = Model(starttime=0, stoptime=3, dt=1, name=name)
    model.register_agent_factory(
        "worker", lambda uid, agent_model, properties: Agent(uid, agent_model, properties))

    source = model.converter("source")
    source.equation = 2.0
    out = model.converter("out")
    if with_custom_function:
        model.function("bridge", lambda bridge_model, t, x: x * 3)
        out.equation = model.functions["bridge"](source)
    else:
        out.equation = source * 3
    return model


class TestHybridBoundary:
    """Agents and a custom function together stay on the Python engine."""

    @pytest.mark.allow_rust_unused
    def test_agents_plus_a_custom_function_are_refused(self):
        """The two halves of a hybrid model advance one step at a time; the engine runs
        every step at once, so a function reading what the agents produced would read a
        step that has not happened. Such a model runs on the Python engine - which is
        what the caller has to ask for."""
        model = _model_with_agents("hybrid_refusal", with_custom_function=True)

        with pytest.raises(ValueError, match="also has agents"):
            model.to_json()

        with pytest.raises(RustBackendError, match="also has agents"):
            model.simulate(["out"], backend="rust")

        # And on the engine the caller can have, the model answers.
        assert model.simulate(["out"], backend="python")["out"].tolist() == pytest.approx(
            [6.0] * 4)

    def test_agents_without_a_custom_function_still_run_on_rust(self):
        """The criterion is narrow on purpose: agents alone take nothing away from an SD
        side that computes by itself."""
        model = _model_with_agents("agents_only", with_custom_function=False)
        payload = model.to_json()
        assert "py_callback" not in payload

        result = model.simulate(["out"], backend="rust")
        assert result["out"].tolist() == pytest.approx([6.0] * 4)

    def test_a_function_that_evaluates_the_model_raises(self):
        """A callback may not ask the model for an equation: the engine is mid-step, and
        the Python evaluator it would reach is a second model with different settings."""
        model = Model(starttime=0, stoptime=3, dt=1, name="reentrant")
        model.function("peek", lambda peek_model, t: peek_model.equation("source", t))
        source = model.converter("source")
        source.equation = 2.0
        out = model.converter("out")
        out.equation = model.functions["peek"]()

        with pytest.raises(RuntimeError) as error:
            model.simulate(["out"], backend="rust")

        message = str(error.value)
        assert "peek" in message
        assert "Rust engine was calling it" in message

    def test_the_mark_does_not_outlive_the_call(self):
        """A failing callback must not leave the model unable to evaluate afterwards."""
        model = Model(starttime=0, stoptime=3, dt=1, name="mark_cleared")

        def explode(explode_model, t):
            raise ValueError("no")

        model.function("explode", explode)
        out = model.converter("out")
        out.equation = model.functions["explode"]()

        with pytest.raises(RuntimeError):
            model.simulate(["out"], backend="rust")

        # The mark is a thread-local, so a model that never saw the engine is the proof:
        # left standing, it would make every evaluation anywhere raise.
        sane = Model(starttime=0, stoptime=3, dt=1, name="after_the_failure")
        value = sane.converter("value")
        value.equation = 7.0
        assert sane.simulate(["value"], backend="python")["value"].tolist() == [7.0] * 4


# ---------------------------------------------------------------------------
# Tests: parity for the shapes a custom function takes
# ---------------------------------------------------------------------------

def _both_backends(builder, equations):
    """Run the same model on each engine and hand back the two frames."""
    return (builder().simulate(equations, backend="python"),
            builder().simulate(equations, backend="rust"))


class TestCustomFunctionParity:
    """Every shape from the corpus, on both engines, compared value by value."""

    def test_a_function_of_time_only(self):
        def build():
            model = Model(starttime=0, stoptime=5, dt=1, name="parity_time")
            model.function("doubled_time", lambda model, t: 2 * t)
            out = model.converter("out")
            out.equation = model.functions["doubled_time"]()
            return model

        python, rust = _both_backends(build, ["out"])
        assert rust["out"].tolist() == pytest.approx(python["out"].tolist())
        assert rust["out"].tolist() == pytest.approx([0.0, 2.0, 4.0, 6.0, 8.0, 10.0])

    def test_a_function_of_several_arguments(self):
        def build():
            model = Model(starttime=0, stoptime=4, dt=1, name="parity_args")
            model.function("weighted", lambda model, t, a, b: 0.25 * a + 0.75 * b)
            first = model.converter("first")
            first.equation = 4.0
            second = model.converter("second")
            second.equation = 8.0
            out = model.converter("out")
            out.equation = model.functions["weighted"](first, second)
            return model

        python, rust = _both_backends(build, ["out"])
        assert rust["out"].tolist() == pytest.approx(python["out"].tolist())

    def test_a_function_inside_a_larger_expression(self):
        """The callback is one node of an expression, not the whole equation."""
        def build():
            model = Model(starttime=0, stoptime=4, dt=1, name="parity_nested")
            model.function("half", lambda model, t: 0.5)
            source = model.converter("source")
            source.equation = 10.0
            out = model.converter("out")
            out.equation = 2.0 * model.functions["half"]() + source
            return model

        python, rust = _both_backends(build, ["out"])
        assert rust["out"].tolist() == pytest.approx(python["out"].tolist())
        assert rust["out"].tolist() == pytest.approx([11.0] * 5)

    def test_an_elementwise_function_over_a_named_vector(self):
        def build():
            model = Model(starttime=0, stoptime=3, dt=1, name="parity_named")
            model.function("uplift", lambda model, t, x: x * 1.1)
            base = model.converter("base")
            base.setup_named_vector({"north": 10.0, "south": 20.0})
            out = model.converter("out")
            out.setup_named_vector({"north": 0.0, "south": 0.0})
            out.equation = model.functions["uplift"](base)
            return model

        names = ["out[north]", "out[south]"]
        python, rust = _both_backends(build, names)
        for name in names:
            assert rust[name].tolist() == pytest.approx(python[name].tolist())

    def test_an_elementwise_function_over_a_matrix(self):
        def build():
            model = Model(starttime=0, stoptime=3, dt=1, name="parity_matrix")
            model.function("negate", lambda model, t, x: -x)
            base = model.converter("base")
            base.setup_matrix((2, 2), [[1.0, 2.0], [3.0, 4.0]])
            out = model.converter("out")
            out.setup_matrix((2, 2))
            out.equation = model.functions["negate"](base)
            return model

        names = ["out[0][0]", "out[0][1]", "out[1][0]", "out[1][1]"]
        python, rust = _both_backends(build, names)
        for name in names:
            assert rust[name].tolist() == pytest.approx(python[name].tolist())

    def test_a_function_feeding_a_stock_initial_value(self):
        """Through a converter, which is how a computed initial value was written before
        an initial value could be an expression."""
        def build():
            model = Model(starttime=0, stoptime=4, dt=1, name="parity_initial")
            model.function("starting_point", lambda model, t: 42.0)
            start = model.converter("start")
            start.equation = model.functions["starting_point"]()
            stock = model.stock("stock")
            stock.initial_value = start
            flow = model.flow("flow")
            flow.equation = 1.0
            stock.equation = flow
            return model

        python, rust = _both_backends(build, ["stock"])
        assert rust["stock"].tolist() == pytest.approx(python["stock"].tolist())
        assert rust["stock"].tolist()[0] == pytest.approx(42.0)

    def test_a_function_as_the_initial_value_itself(self):
        """The callback sits in the initial value slot, which the format has always
        treated as an expression."""
        def build():
            model = Model(starttime=0, stoptime=4, dt=1, name="parity_initial_direct")
            model.function("starting_point", lambda model, t: 42.0)
            stock = model.stock("stock")
            stock.initial_value = model.functions["starting_point"]()
            flow = model.flow("flow")
            flow.equation = 1.0
            stock.equation = flow
            return model

        python, rust = _both_backends(build, ["stock"])
        assert rust["stock"].tolist() == pytest.approx(python["stock"].tolist())
        assert rust["stock"].tolist()[0] == pytest.approx(42.0)

    def test_an_expression_as_the_initial_value(self):
        def build():
            model = Model(starttime=0, stoptime=4, dt=1, name="parity_initial_expression")
            constant = model.constant("k")
            constant.equation = 10.0
            stock = model.stock("stock")
            stock.initial_value = constant * 2.0 + 5.0
            flow = model.flow("flow")
            flow.equation = 1.0
            stock.equation = flow
            return model

        python, rust = _both_backends(build, ["stock"])
        assert rust["stock"].tolist() == pytest.approx(python["stock"].tolist())
        assert rust["stock"].tolist()[0] == pytest.approx(25.0)

    def test_an_initial_value_that_reads_another_stock(self):
        """Step 0 has to settle: the converter reads a stock, and a stock starts from the
        converter. One pass in each direction left the second stock on the value the
        converter had before it was corrected - 50 in Python, 0 on the engine."""
        def build(depth):
            model = Model(starttime=0, stoptime=3, dt=1, name="parity_initial_chain")
            first = model.stock("first")
            first.initial_value = 50.0
            rising = model.flow("rising")
            rising.equation = 1.0
            first.equation = rising

            previous = first
            for level in range(depth):
                mirror = model.converter("mirror{}".format(level))
                mirror.equation = previous
                stock = model.stock("s{}".format(level))
                stock.initial_value = mirror
                still = model.flow("still{}".format(level))
                still.equation = 0.0
                stock.equation = still
                previous = stock
            return model

        for depth in (1, 3):
            names = ["s{}".format(level) for level in range(depth)]
            python, rust = _both_backends(lambda: build(depth), names)
            for name in names:
                assert rust[name].tolist() == pytest.approx(python[name].tolist())
                assert rust[name].tolist()[0] == pytest.approx(50.0)

    def test_a_step_by_step_session_calls_back_too(self):
        """A session loads the model on its own path, so it registers on its own too."""
        def builder():
            model = Model(starttime=1, stoptime=6, dt=1, name="parity_session")
            model.function("scale", lambda scale_model, t, x: 2 * x + t)
            source = model.converter("source")
            source.equation = 3.0
            scaled = model.converter("scaled")
            scaled.equation = model.functions["scale"](source)
            stock = model.stock("stock")
            stock.initial_value = 0.0
            stock.equation = scaled

            bptk = BPTK_Py.bptk()
            bptk.register_scenario_manager({"session_mgr": {"model": model}})
            bptk.register_scenarios(scenarios={"base": {}}, scenario_manager="session_mgr")
            return bptk

        _interleave_step(builder, ["session_mgr"], ["base"], ["scaled", "stock"], steps=5)


# ---------------------------------------------------------------------------
# Sessions, Python against Rust, for what reached the engine in 3.5.0
# ---------------------------------------------------------------------------

def _errors_of(run):
    """Call `run` and return its result and the `[ERROR]` lines it printed, without times."""
    import contextlib
    import io
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        result = run()
    return result, sorted(line.split(", ", 1)[1] for line in output.getvalue().splitlines() if "[ERROR]" in line)


def _bptk_of(model, scenarios=None):
    b = BPTK_Py.bptk()
    b.register_scenario_manager({"mgr": {"model": model}})
    b.register_scenarios(scenarios=scenarios or {"base": {}}, scenario_manager="mgr")
    return b


def _session_parity(build, equations, steps, settings=None, resume_at=None, dt=None):
    """The same session on both engines, step by step: values and `[ERROR]` lines. With
    `resume_at`, the Rust session is also restarted there from its state and compared."""
    python, python_errors = _errors_of(lambda: _run_session_history(
        _bptk_of(build()), ["mgr"], ["base"], equations, steps, settings_per_step=settings, dt=dt))
    rust, rust_errors = _errors_of(lambda: _run_session_history(
        _bptk_of(build()), ["mgr"], ["base"], equations, steps, settings_per_step=settings, backend="rust",
        dt=dt))
    for i in range(steps):
        _assert_step_dicts_equal(python[i], rust[i], i)
    assert python_errors == rust_errors
    if resume_at is not None:
        resumed = _resume_history(lambda: _bptk_of(build()), ["mgr"], ["base"], equations, steps,
                                  break_after=resume_at, settings_per_step=settings, dt=dt)
        for i in range(steps):
            _assert_step_dicts_equal(python[i], resumed[i], i)
    return python


def _constants_at(step, **constants):
    return [None] * step + [{"mgr": {"base": {"constants": constants}}}]


class TestSessionParityAfter340:
    """Step by step, with settings per step, at a model dt finer than the session's - the
    case in which a constant set at a step used to reach the model steps before it."""

    def test_a_constant_set_at_a_step_holds_from_that_step_on(self):
        def build():
            model = Model(starttime=0, stoptime=6, dt=0.5, name="dt_half")
            rate = model.constant("rate")
            rate.equation = 1.0
            inflow = model.flow("inflow")
            inflow.equation = rate
            stock = model.stock("stock")
            stock.equation = inflow
            model.converter("past").equation = sd.previous(model, inflow, 0.0)
            model.converter("value").equation = sd.npv(model, inflow, 0.1, 0.0)
            return model
        # A session steps by 1 over a model stepping by 0.5
        history = _session_parity(build, ["stock", "inflow", "past", "value"], 7,
                                  settings=_constants_at(2, rate=10.0), resume_at=4, dt=1.0)
        # The model step from 1.5 to 2 still flows at the old rate, the two after it at the new
        assert history[2]["mgr"]["base"]["stock"][2.0] == 2.0
        assert history[3]["mgr"]["base"]["stock"][3.0] == 12.0

    def test_irr_of_a_stream_changed_at_a_step(self):
        def build():
            model = Model(starttime=1, stoptime=13, dt=0.25, name="irr_session")
            payment = model.constant("payment")
            payment.equation = -100.0
            cash = model.converter("cash")
            cash.equation = sd.If(sd.time() < 3, payment, 30.0)
            model.converter("rate").equation = sd.irr(model, cash, 0.0)
            return model
        _session_parity(build, ["cash", "rate"], 12, settings=_constants_at(1, payment=-50.0), resume_at=6)

    def test_a_conveyor_with_agecount_feeding_a_non_negative_stock(self):
        def build():
            model = Model(starttime=0, stoptime=10, dt=0.5, name="conveyor_session")
            transit = model.constant("transit")
            transit.equation = 3.0
            rate = model.constant("rate")
            rate.equation = 0.1
            entering = model.flow("entering")
            entering.equation = 10.0
            leaving = model.flow("leaving")
            loss = model.flow("loss")
            belt = model.conveyor("belt")
            belt.transit_time = transit
            belt.initial_value = 30.0
            belt.inflows = [entering]
            belt.outflows = [leaving]
            belt.leaks = {loss: rate}
            model.converter("young").equation = sd.agecount(belt, 0, 1)
            store = model.stock("store")
            sales = model.flow("sales")
            sales.equation = 12.0
            store.inflows = [leaving]
            store.outflows = [sales]
            store.non_negative = True
            return model
        _session_parity(build, ["belt", "leaving", "loss", "young", "store", "sales"], 11,
                        settings=_constants_at(3, transit=1.5, rate=0.3), resume_at=5)

    def test_tables_set_at_a_step_reach_every_lookup(self):
        def build():
            model = Model(starttime=0, stoptime=8, dt=0.5, name="points_session")
            model.points["tab"] = [[0, 1], [5, 3]]
            model.converter("forward").equation = sd.lookup(sd.time(), "tab")
            model.converter("backward").equation = sd.lookupinv(sd.time() * 0.5, "tab")
            model.converter("whole").equation = sd.lookuparea("tab")
            model.converter("so_far").equation = sd.lookuparea("tab", None, sd.time())
            return model
        settings = [None, None, {"mgr": {"base": {"points": {"tab": [[0, 0], [2, 4], [10, 4]]}}}}]
        history = _session_parity(build, ["forward", "backward", "whole", "so_far"], 9, settings=settings, resume_at=4,
                                  dt=1.0)
        assert history[2]["mgr"]["base"]["whole"][2.0] == 36.0

    def test_array_methods_and_a_division_by_zero(self):
        def build():
            model = Model(starttime=0, stoptime=6, dt=1, name="arrays_session")
            values = model.converter("values")
            values.setup_vector(4, [0.0] * 4)
            for cell, slope in enumerate([1.0, -1.0, 0.5, 0.0]):
                values[cell].equation = 3.0 + slope * sd.time()
            divisor = model.constant("divisor")
            divisor.equation = 2.0
            model.converter("position").equation = values.arr_rank(2)
            model.converter("second").equation = values.arr_largest(2)
            model.converter("between").equation = values.arr_interpolate(0.4)
            model.converter("share").equation = 1.0 / divisor
            return model
        _session_parity(build, ["position", "second", "between", "share"], 7,
                        settings=_constants_at(3, divisor=0.0), resume_at=5)

    def test_running_statistics_over_a_resume(self):
        """The RUN statistics read the stored past of their variable: a session restored
        halfway has to bring that past along, with a constant changed before the break."""
        def build():
            model = Model(starttime=0, stoptime=8, dt=0.5, name="running_session")
            rate = model.constant("rate")
            rate.equation = 2.0
            source = model.converter("source")
            source.equation = rate * sd.sinwave(3.0, 4.0) + sd.time()
            model.converter("total").equation = sd.runcum(model, source)
            model.converter("window_max").equation = sd.runmax(model, source, sd.time() - 1.0, sd.time())
            model.converter("mean").equation = sd.runmean(model, source)
            model.converter("reached").equation = sd.runcumtarget(model, source, 12.0)
            return model
        _session_parity(build, ["total", "window_max", "mean", "reached"], 9,
                        settings=_constants_at(2, rate=-1.0), resume_at=5)

    def test_seeded_draws_are_the_same_in_a_session_a_run_and_a_resume_on_python(self):
        def build():
            model = Model(starttime=0, stoptime=8, dt=1, name="seeded_python_session")
            model.converter("draw").equation = sd.normal(0.0, 1.0, seed=4)
            return model
        session = _run_session_history(_bptk_of(build()), ["mgr"], ["base"], ["draw"], 9)
        resumed = _resume_history(lambda: _bptk_of(build()), ["mgr"], ["base"], ["draw"], 9,
                                  break_after=4, backend="python")
        whole = build().simulate(["draw"])
        for i in range(9):
            assert session[i]["mgr"]["base"]["draw"][float(i)] == resumed[i]["mgr"]["base"]["draw"][float(i)] \
                == whole["draw"][float(i)]


class TestCustomFunctionsWithTheConstructsOf350:
    """A user-defined function where the constructs of 3.5.0 take their arguments."""

    @staticmethod
    def _compare(build, equations):
        python, rust = _both_backends(build, equations)
        for name in equations:
            assert rust[name].tolist() == pytest.approx(python[name].tolist(), nan_ok=True), name

    def test_as_the_outflow_of_a_non_negative_stock(self):
        def build():
            model = Model(starttime=0, stoptime=6, dt=1, name="callback_non_negative")
            model.function("demand", lambda model, t: 3.0 + t)
            stock = model.stock("stock")
            stock.initial_value = 10.0
            outflow = model.flow("outflow")
            outflow.equation = model.functions["demand"]()
            stock.outflows = [outflow]
            stock.non_negative = True
            return model
        self._compare(build, ["stock", "outflow"])

    def test_as_the_transit_time_of_a_conveyor(self):
        def build():
            model = Model(starttime=0, stoptime=8, dt=1, name="callback_conveyor")
            model.function("transit", lambda model, t: 2.0 if t < 4 else 1.0)
            entering = model.flow("entering")
            entering.equation = 5.0
            leaving = model.flow("leaving")
            belt = model.conveyor("belt")
            belt.transit_time = model.functions["transit"]()
            belt.inflows = [entering]
            belt.outflows = [leaving]
            return model
        self._compare(build, ["belt", "leaving"])

    def test_as_the_mean_of_a_seeded_draw_and_the_rank_of_arr_rank(self):
        def build():
            model = Model(starttime=0, stoptime=6, dt=1, name="callback_seeded_rank")
            model.function("which", lambda model, t: 1.0 + t % 3)
            values = model.constant("values")
            values.setup_vector(3, [4.0, 1.0, 9.0])
            model.converter("position").equation = values.arr_rank(model.functions["which"]())
            model.converter("draw").equation = sd.normal(model.functions["which"](), 0.0, seed=1)
            return model
        self._compare(build, ["position", "draw"])
