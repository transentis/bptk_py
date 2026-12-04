import unittest
from unittest import mock

import pytest

from BPTK_Py.scenariomanager.scenario_manager_factory import ScenarioManagerFactory
from BPTK_Py.scenariorunners.sd_runner import SdRunner
from BPTK_Py import RustBackendError
import os
import pandas as pd
from tests.helpers.log_helpers import clear_log, read_log

class TestSdRunner(unittest.TestCase):
    def test_run_scenario_step(self):
        currentDir = os.path.abspath(os.getcwd())
        testDir = os.path.join(currentDir,"tests","unittests","test_factory_sd_runner","scenarios")

        sm = ScenarioManagerFactory(start_model_monitor=False, start_scenario_monitor=False)

        sm.get_scenario_managers(path=testDir)
        sdRunner = SdRunner(scenario_manager_factory=sm)

        settings = {
            "smPortfolio1": {
                "scenarioLowInterest": {
                    "points": {
                        "testBasePoint": [
                            [0.0,0.2],
                            [1.0,0.8]                        
                        ]
                    }    
                }
            }
        }

        self.assertEqual(sdRunner.run_scenario_step(step=0, settings=settings, scenario_manager="smPortfolio1", scenarios=["scenarioLowInterest"], equations=["totalValue"]),{'scenarioLowInterest': {'totalValue': {0.0: 1000.0}}})
        self.assertEqual(sdRunner.run_scenario_step(step=1, settings=settings, scenario_manager="smPortfolio1", scenarios=["scenarioLowInterest"], equations=["totalValue"]),{'scenarioLowInterest': {'totalValue': {1.0: 2010.0}}})
        self.assertEqual(sdRunner.run_scenario_step(step=2, settings=settings, scenario_manager="smPortfolio1", scenarios=["scenarioLowInterest"], equations=["totalValue"]),{'scenarioLowInterest': {'totalValue': {2.0: 3030.1}}})

    def test_run_scenario_step_invalid(self):
        #cleanup logfile
        clear_log()

        sm = ScenarioManagerFactory(start_model_monitor=False, start_scenario_monitor=False)
        sdRunner = SdRunner(scenario_manager_factory=sm)

        self.assertEqual(sdRunner.run_scenario_step(step=1, settings=[], scenario_manager="testManager", scenarios=["testScenario"], equations=[]),{})

        content = read_log()

        self.assertIn("[ERROR] No scenarios found for scenario manager \"testManager\" and scenarios \"testScenario\"", content)  

    def test_run_scenario_did_you_mean(self):
        #cleanup logfile
        clear_log()

        currentDir = os.path.abspath(os.getcwd())
        testDir = os.path.join(currentDir,"tests","unittests","test_factory_sd_runner","scenarios")

        sm = ScenarioManagerFactory(start_model_monitor=False, start_scenario_monitor=False)

        sm.get_scenario_managers(path=testDir)
        sdRunner = SdRunner(scenario_manager_factory=sm)

        self.assertEqual(sdRunner.run_scenarios(sd_results_dict={},return_format="json", scenario_manager="smPortfolio1", scenarios=["scenarioLowInterest"], equations=["totalValu"]),{})        

        content = read_log()

        self.assertIn("[ERROR] No simulation model containing equation \"totalValu\". Did you maybe mean one of \"totalValue", content)

    def test_run_scenario_array_equations_and_no_suggestion(self):
        """Array ("*") equations are stripped of their index before lookup;
        when no equations exist at all, the no-suggestion error branch fires."""
        from BPTK_Py import Model
        from BPTK_Py.scenariomanager.scenario import SimulationScenario
        from BPTK_Py.scenariomanager.scenario_manager_sd import ScenarioManagerSd

        #cleanup logfile
        clear_log()

        # A model with no equations -> all_equations is empty, so didyoumean returns nothing.
        model = Model(starttime=0.0, stoptime=1.0, dt=1.0, name="empty")
        scenario = SimulationScenario(dictionary={}, name="emptyScenario",
                                      model=model, scenario_manager_name="emptyMgr")
        sm = ScenarioManagerFactory(start_model_monitor=False, start_scenario_monitor=False)
        manager = ScenarioManagerSd(scenarios={"emptyScenario": scenario}, name="emptyMgr", model=model)
        manager.type = "sd"
        sm.scenario_managers["emptyMgr"] = manager
        sdRunner = SdRunner(scenario_manager_factory=sm)

        # "stock[*]" exercises the array-index stripping branch (regex match);
        # "foo*" exercises the "*" branch without brackets (regex miss).
        result = sdRunner.run_scenarios(sd_results_dict={}, return_format="json",
                                       scenario_manager="emptyMgr", scenarios=["emptyScenario"],
                                       equations=["stock[*]", "foo*"])

        self.assertEqual(result, {})

        content = read_log()
        self.assertIn("[ERROR] No simulation model containing equation \"stock[*]\"", content)
        self.assertIn("[ERROR] No simulation model containing equation \"foo*\"", content)

    def test_run_scenario_invalid(self):
        #cleanup logfile
        clear_log()

        sm = ScenarioManagerFactory(start_model_monitor=False, start_scenario_monitor=False)
        sdRunner = SdRunner(scenario_manager_factory=sm)

        self.assertIsNone(sdRunner.run_scenarios(sd_results_dict={}, return_format="json", scenario_manager="testManager", scenarios=["testScenario"], equations=[]))

        content = read_log()

        self.assertIn("[ERROR] No scenario found for scenario_managers=[\'testManager\'] and scenario_names=[\'testScenario\']. Cancelling", content)  

    def test_run_scenarios_invalid(self):
        #cleanup logfile
        clear_log()

        sm = ScenarioManagerFactory(start_model_monitor=False, start_scenario_monitor=False)
        sdRunner = SdRunner(scenario_manager_factory=sm)

        self.assertEqual(sdRunner._run_scenarios(scenario_managers=["testManager"], scenarios=["testScenario"], equations=[]),{})

        content = read_log()

        self.assertIn("[ERROR] No scenarios found for scenario managers \"testManager\" and scenarios \"testScenario\"", content)  

    # ------------------------------------------------------------------
    # Backend dispatch + step-by-step Rust execution
    # ------------------------------------------------------------------

    def _build_runner_and_scenario(self):
        """Helper: load the smPortfolio1 scenario manager + scenarioLowInterest
        scenario from the existing fixture, return (runner, scenario_obj)."""
        currentDir = os.path.abspath(os.getcwd())
        testDir = os.path.join(currentDir, "tests", "unittests",
                               "test_factory_sd_runner", "scenarios")
        sm = ScenarioManagerFactory(start_model_monitor=False, start_scenario_monitor=False)
        sm.get_scenario_managers(path=testDir)
        runner = SdRunner(scenario_manager_factory=sm)
        sc = sm.get_scenario(scenario_manager="smPortfolio1", scenario="scenarioLowInterest")
        return runner, sc

    def test_run_scenario_step_python_dispatch_called(self):
        """With backend='python', the runner must invoke _run_scenario_step_python
        and not _run_scenario_step_rust."""
        runner, _ = self._build_runner_and_scenario()
        with mock.patch.object(SdRunner, "_run_scenario_step_python",
                               autospec=True) as py_mock, \
             mock.patch.object(SdRunner, "_run_scenario_step_rust",
                               autospec=True) as rust_mock:
            py_mock.side_effect = lambda self, sc, *a, **kw: setattr(
                sc, "result", pd.DataFrame({"totalValue": {0.0: 0.0}}))
            runner.run_scenario_step(step=0, settings=None,
                                     scenario_manager="smPortfolio1",
                                     scenarios=["scenarioLowInterest"],
                                     equations=["totalValue"],
                                     backend="python")
            py_mock.assert_called_once()
            rust_mock.assert_not_called()

    @pytest.mark.allow_rust_unused
    def test_run_scenario_step_rust_dispatch_called(self):
        """With backend='rust', the runner must invoke _run_scenario_step_rust."""
        runner, _ = self._build_runner_and_scenario()
        with mock.patch.object(SdRunner, "_run_scenario_step_python",
                               autospec=True) as py_mock, \
             mock.patch.object(SdRunner, "_run_scenario_step_rust",
                               autospec=True) as rust_mock:
            rust_mock.side_effect = lambda self, sc, *a, **kw: setattr(
                sc, "result", pd.DataFrame({"totalValue": {0.0: 0.0}}))
            runner.run_scenario_step(step=0, settings=None,
                                     scenario_manager="smPortfolio1",
                                     scenarios=["scenarioLowInterest"],
                                     equations=["totalValue"],
                                     backend="rust")
            rust_mock.assert_called_once()
            py_mock.assert_not_called()

    @pytest.mark.allow_rust_unused
    def test_run_scenario_step_value_error_raises(self):
        """A session cannot change engines halfway, so a failed step ends it."""
        runner, sc = self._build_runner_and_scenario()
        with mock.patch.object(SdRunner, "_run_scenario_step_rust",
                               autospec=True,
                               side_effect=ValueError("simulated rust failure")):
            with self.assertRaises(RustBackendError) as context:
                runner.run_scenario_step(step=0, settings=None,
                                         scenario_manager="smPortfolio1",
                                         scenarios=["scenarioLowInterest"],
                                         equations=["totalValue"],
                                         backend="rust")
        self.assertIn("simulated rust failure", str(context.exception))

    @pytest.mark.allow_rust_unused
    def test_run_scenario_step_import_error_names_the_installation(self):
        runner, sc = self._build_runner_and_scenario()
        with mock.patch.object(SdRunner, "_run_scenario_step_rust",
                               autospec=True,
                               side_effect=ImportError("_rust_engine not built")):
            with self.assertRaises(RustBackendError) as context:
                runner.run_scenario_step(step=0, settings=None,
                                         scenario_manager="smPortfolio1",
                                         scenarios=["scenarioLowInterest"],
                                         equations=["totalValue"],
                                         backend="rust")
        self.assertIn("no Rust engine", str(context.exception))

    @pytest.mark.allow_rust_unused
    def test_run_scenario_step_attribute_error_names_xmile(self):
        """E.g. a compiled XMILE model, which has no `to_json` at all."""
        runner, sc = self._build_runner_and_scenario()
        with mock.patch.object(SdRunner, "_run_scenario_step_rust",
                               autospec=True,
                               side_effect=AttributeError("no to_json")):
            with self.assertRaises(RustBackendError) as context:
                runner.run_scenario_step(step=0, settings=None,
                                         scenario_manager="smPortfolio1",
                                         scenarios=["scenarioLowInterest"],
                                         equations=["totalValue"],
                                         backend="rust")
        self.assertIn("XMILE", str(context.exception))

    def test_the_replayed_history_skips_what_it_must_not_apply(self):
        """A Python session restored into a fresh process replays the overrides of the
        steps already played. An entry that is empty, or that belongs to the step being
        computed rather than to one before it, is skipped - otherwise the step would be
        computed with settings from its own future."""
        from BPTK_Py.scenariomanager.run_context import scenario_snapshot
        runner, sc = self._build_runner_and_scenario()

        history = {
            "0.0": {},                                                   # nothing to apply
            "1.0": {"smPortfolio1": {"scenarioLowInterest": {
                "constants": {"interestRate": 0.5}}}},                   # before the step
            "2.0": {"smPortfolio1": {"scenarioLowInterest": {
                "constants": {"interestRate": 0.9}}}},                   # the step itself
        }

        session = {"scenario_snapshots": {"smPortfolio1": {"scenarioLowInterest": scenario_snapshot(sc)}},
                   "settings_log": history, "scenario_cache": {}}
        runner.run_scenario_step(step=2.0, settings=None, scenario_manager="smPortfolio1",
                                 scenarios=["scenarioLowInterest"], equations=["totalValue", "interest"],
                                 session=session)

        # From 1.0 on the rate is 0.5: 2010 + 0.5 * 2010 + 1000, and its interest at 2.0
        # is computed with 0.5 as well - not with the 0.9 logged for 2.0 itself
        self.assertAlmostEqual(sc.result.loc[2.0, "totalValue"], 4015.0)
        self.assertAlmostEqual(sc.result.loc[2.0, "interest"], 0.5 * 4015.0)

    @pytest.mark.requires_rust
    def test_run_scenario_step_rust_first_call_initialises_model(self):
        """The first invocation of _run_scenario_step_rust must populate
        rust_model, _rust_initial, and flip _rust_initial_returned to True."""
        runner, sc = self._build_runner_and_scenario()
        self.assertIsNone(sc.rust_model)
        runner.run_scenario_step(step=0, settings=None, scenario_manager="smPortfolio1", scenarios=["scenarioLowInterest"], equations=["totalValue", "interest"], backend="rust")
        self.assertIsNotNone(sc.rust_model)
        self.assertIsNotNone(sc._rust_initial)
        self.assertTrue(sc._rust_initial_returned)
        # Initial step: t=0, totalValue starts at initialValue=1000
        self.assertEqual(sc.result.index.name, "t")
        self.assertEqual(list(sc.result.index), [0.0])
        self.assertAlmostEqual(sc.result.loc[0.0, "totalValue"], 1000.0)

    @pytest.mark.requires_rust
    def test_run_scenario_step_rust_subsequent_call_advances_cursor(self):
        runner, sc = self._build_runner_and_scenario()
        runner.run_scenario_step(step=0, settings=None, scenario_manager="smPortfolio1", scenarios=["scenarioLowInterest"], equations=["totalValue"], backend="rust")
        runner.run_scenario_step(step=1.0, settings=None, scenario_manager="smPortfolio1", scenarios=["scenarioLowInterest"], equations=["totalValue"], backend="rust")
        self.assertEqual(list(sc.result.index), [1.0])
        # interestRate=0.01, depositRate=1000 → totalValue(1)=1000+1000+10=2010
        self.assertAlmostEqual(sc.result.loc[1.0, "totalValue"], 2010.0)

    @pytest.mark.requires_rust
    def test_run_scenario_step_rust_per_step_constant_override(self):
        """A constants override in `settings` takes effect during the run_step
        call where it is applied: the integration for the cursor advance uses
        the new constant, so the *next* run_step call's value reflects it.
        PyO3 methods can't be patched directly (Rust-defined, read-only), so
        we verify observable behaviour via the resulting stock values."""
        runner, sc = self._build_runner_and_scenario()
        # Step 0: initial value = 1000 (interestRate=0.01 from scenarioLowInterest)
        runner.run_scenario_step(step=0, settings=None, scenario_manager="smPortfolio1", scenarios=["scenarioLowInterest"], equations=["totalValue"], backend="rust")
        # Step 1 with override interestRate=0.5: stock(1)=2010 (already integrated
        # at init with old rate), but flow(1) is recomputed with new rate, so
        # stock(2) = 2010 + dt*(0.5*2010 + 1000) = 4015 (effect visible NEXT step).
        runner.run_scenario_step(step=1.0, settings={"smPortfolio1": {"scenarioLowInterest":
                      {"constants": {"interestRate": 0.5}}}}, scenario_manager="smPortfolio1", scenarios=["scenarioLowInterest"], equations=["totalValue"], backend="rust")
        self.assertAlmostEqual(sc.result.loc[1.0, "totalValue"], 2010.0)
        # Step 2 with no further override: stock(2) reflects the prior step's
        # integration done with the new interestRate → 4015.
        runner.run_scenario_step(step=2.0, settings=None, scenario_manager="smPortfolio1", scenarios=["scenarioLowInterest"], equations=["totalValue"], backend="rust")
        self.assertAlmostEqual(sc.result.loc[2.0, "totalValue"], 4015.0)

    @pytest.mark.requires_rust
    def test_run_scenario_step_rust_per_step_points_override_accepts_list_of_list(self):
        """The runner accepts list-of-list (JSON shape) points and normalises
        them to list-of-tuple before sending to rust_model.set_points. We verify
        by feeding list-of-list and checking the call doesn't raise — if the
        normalisation were missing, PyO3 would raise TypeError on the tuple
        conversion (covered explicitly by tests/test_rust_step.py's per-step
        points parity test)."""
        runner, sc = self._build_runner_and_scenario()
        runner.run_scenario_step(step=0, settings=None, scenario_manager="smPortfolio1", scenarios=["scenarioLowInterest"], equations=["totalValue"], backend="rust")
        # The fixture model has a points table "testBasePoint"; we override it
        # in list-of-list shape (the JSON-native format).
        runner.run_scenario_step(step=1.0, settings={"smPortfolio1": {"scenarioLowInterest":
                      {"points": {"testBasePoint": [[0, 0.5], [1, 0.6]]}}}}, scenario_manager="smPortfolio1", scenarios=["scenarioLowInterest"], equations=["totalValue"], backend="rust")
        # The step must produce a row; if the list→tuple normalisation were
        # missing, set_points would raise TypeError above.
        self.assertEqual(list(sc.result.index), [1.0])

    @pytest.mark.requires_rust
    def test_run_scenario_step_rust_settings_for_other_manager_ignored(self):
        """Settings under a different scenario_manager name must not affect
        the active scenario — observable via the unchanged stepwise value."""
        runner, sc = self._build_runner_and_scenario()
        runner.run_scenario_step(step=0, settings=None, scenario_manager="smPortfolio1", scenarios=["scenarioLowInterest"], equations=["totalValue"], backend="rust")
        runner.run_scenario_step(step=1.0, settings={"smOtherManager": {"scenarioLowInterest":
                      {"constants": {"interestRate": 99.0}}}}, scenario_manager="smPortfolio1", scenarios=["scenarioLowInterest"], equations=["totalValue"], backend="rust")
        # interestRate stayed at 0.01 → totalValue(1) = 2010, not 100k+.
        self.assertAlmostEqual(sc.result.loc[1.0, "totalValue"], 2010.0)

    @pytest.mark.requires_rust
    def test_run_scenario_step_rust_settings_for_other_scenario_ignored(self):
        runner, sc = self._build_runner_and_scenario()
        runner.run_scenario_step(step=0, settings=None, scenario_manager="smPortfolio1", scenarios=["scenarioLowInterest"], equations=["totalValue"], backend="rust")
        runner.run_scenario_step(step=1.0, settings={"smPortfolio1": {"someOtherScenario":
                      {"constants": {"interestRate": 99.0}}}}, scenario_manager="smPortfolio1", scenarios=["scenarioLowInterest"], equations=["totalValue"], backend="rust")
        self.assertAlmostEqual(sc.result.loc[1.0, "totalValue"], 2010.0)

    @pytest.mark.requires_rust
    def test_run_scenario_step_rust_missing_settings_is_no_op(self):
        """Empty / None settings must not change behaviour."""
        runner, sc = self._build_runner_and_scenario()
        runner.run_scenario_step(step=0, settings=None, scenario_manager="smPortfolio1", scenarios=["scenarioLowInterest"], equations=["totalValue"], backend="rust")
        # No-settings step must produce the same result as the baseline.
        runner.run_scenario_step(step=1.0, settings={}, scenario_manager="smPortfolio1", scenarios=["scenarioLowInterest"], equations=["totalValue"], backend="rust")
        self.assertAlmostEqual(sc.result.loc[1.0, "totalValue"], 2010.0)

    @pytest.mark.requires_rust
    @pytest.mark.allow_rust_unused
    def test_run_scenario_step_rust_non_numeric_constant_raises(self):
        """A value that is no number is refused before any engine sees it; the error
        names the constant rather than running the scenario without it."""
        runner, sc = self._build_runner_and_scenario()
        sc.constants["interestRate"] = "lambda t: t + 1"  # non-numeric override

        with self.assertRaises(ValueError) as ctx:
            runner.run_scenario_step(step=0, settings=None, scenario_manager="smPortfolio1", scenarios=["scenarioLowInterest"], equations=["totalValue"], backend="rust")
        self.assertIn("'interestRate'", str(ctx.exception))
        self.assertIn("no number", str(ctx.exception))

    def test_a_session_saved_without_a_snapshot_takes_the_scenario_and_its_settings(self):
        """A session state written by a release that kept no snapshot of its scenarios
        computes from the scenario as it is now, with the session's settings on top."""
        runner, sc = self._build_runner_and_scenario()
        session = {"settings": {"smPortfolio1": {"scenarioLowInterest": {"constants": {"interestRate": 0.5}}}},
                   "settings_log": {}, "scenario_cache": {}}
        for step in (0.0, 1.0):
            runner.run_scenario_step(step=step, settings=None, scenario_manager="smPortfolio1",
                                     scenarios=["scenarioLowInterest"], equations=["interest"], session=session)
        self.assertAlmostEqual(sc.result.loc[1.0, "interest"], 0.5 * 2500.0)
        self.assertEqual(session["scenario_snapshots"]["smPortfolio1"]["scenarioLowInterest"]["constants"]["interestRate"], 0.5)

    def test_without_a_session_the_runner_keeps_one_of_its_own(self):
        """Steps run without a session state continue from the step before - the runner's
        own memo - and leave the scenario's model as it was."""
        runner, sc = self._build_runner_and_scenario()
        for step in (0.0, 1.0):
            runner.run_scenario_step(step=step, settings=None, scenario_manager="smPortfolio1",
                                     scenarios=["scenarioLowInterest"], equations=["totalValue"])
        self.assertAlmostEqual(sc.result.loc[1.0, "totalValue"], 2010.0)
        self.assertEqual(sc.model.memo["totalValue"], {})

    @pytest.mark.requires_rust
    def test_run_scenario_step_dt_mismatch_advances_multiple_internal_steps(self):
        """When session dt > model dt, the Rust runner must issue multiple
        internal step() calls per run_step so the returned t matches the caller.
        Built via bptk.register_scenario_manager rather than the JSON fixture
        because the fixture only ships a dt=1.0 model."""
        from BPTK_Py import Model
        import BPTK_Py
        model = Model(starttime=0.0, stoptime=5.0, dt=0.25, name="dtMismatch")
        stock = model.stock("stock")
        flow = model.flow("flow")
        constant = model.constant("constant")
        stock.initial_value = 0.0
        stock.equation = flow
        flow.equation = constant
        constant.equation = 1.0

        b = BPTK_Py.bptk()
        b.register_scenario_manager({"dtMgr": {"model": model}})
        b.register_scenarios(scenarios={"base": {}}, scenario_manager="dtMgr")
        runner = SdRunner(b.scenario_manager_factory)
        sc = b.scenario_manager_factory.get_scenario(
            scenario_manager="dtMgr", scenario="base")

        runner.run_scenario_step(step=0.0, settings=None, scenario_manager="dtMgr", scenarios=["base"], equations=["stock"], backend="rust")
        # Caller advances by 1.0 (session dt) but model dt is 0.25 → 4 internal steps.
        runner.run_scenario_step(step=1.0, settings=None, scenario_manager="dtMgr", scenarios=["base"], equations=["stock"], backend="rust")
        self.assertAlmostEqual(sc.rust_model.current_time(), 1.0)
        self.assertEqual(list(sc.result.index), [1.0])
        # stock(1.0) = integral of constant=1.0 from 0 to 1.0 = 1.0
        self.assertAlmostEqual(sc.result.loc[1.0, "stock"], 1.0)
