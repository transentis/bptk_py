import unittest

from BPTK_Py import Model
from BPTK_Py.scenariomanager.scenario import SimulationScenario
from tests.helpers.log_helpers import clear_log, read_log

class TestScenario(unittest.TestCase):
    def test_scenario_init(self):
        dictionary = {
            "constants": {
                "constant1": 1.0,
                "constant2": 2.0
            },
            "points": {
                "point1" : 
                       [
                           [0, 0.1],
                           [1, 0.9]
                       ],
                "point2" :
                        [
                           [1, 0.2],
                           [2, 0.8]
                        ]              
            },
            "runspecs": {
                "starttime": 1.0,
                "stoptime": 2.0,
                "dt": 3.0

            }
        }

        emptyScenario = SimulationScenario(dictionary={},name="emptyScenario", model=None, scenario_manager_name="scenarioManagerName1")

        self.assertEqual(emptyScenario.dictionary,{})
        self.assertEqual(emptyScenario.scenario_manager,"scenarioManagerName1")
        self.assertIsNone(emptyScenario.model)
        self.assertEqual(emptyScenario.stoptime,0.0)
        self.assertEqual(emptyScenario.starttime,0.0)
        self.assertEqual(emptyScenario.dt,0.0)
        self.assertEqual(emptyScenario.constants,{})
        self.assertEqual(emptyScenario.points,{})
        self.assertEqual(emptyScenario.name,"emptyScenario")
        self.assertIsNone(emptyScenario.result)

        model = Model()
        scenario = SimulationScenario(dictionary=dictionary,name="scenario", model=model, scenario_manager_name="scenarioManagerName2")

        self.assertEqual(scenario.dictionary,dictionary)
        self.assertEqual(scenario.scenario_manager,"scenarioManagerName2")
        self.assertEqual(scenario.model,model)
        self.assertEqual(scenario.stoptime,2.0)
        self.assertEqual(scenario.starttime,1.0)
        self.assertEqual(scenario.dt,3.0)
        self.assertEqual(scenario.constants,{ "constant1": 1.0, "constant2": 2.0 })
        self.assertEqual(scenario.points,{ "point1" :  [  [0, 0.1] , [1, 0.9] ] , "point2" : [  [1, 0.2] , [2, 0.8] ] })
        # The scenario's tables are its own; the model is not written to
        self.assertEqual(scenario.model.points, {})
        self.assertEqual(scenario.name,"scenario")
        self.assertIsNone(scenario.result)

    def test_runspecs_the_scenario_does_not_set_are_its_models(self):
        """Read on every access, so a model given to the scenario later is honoured, and
        one set on the scenario holds over its model's."""
        scenario = SimulationScenario(dictionary={"runspecs": {"dt": 0.5}}, name="later", model=None,
                                      scenario_manager_name="sm")
        scenario.model = Model(starttime=2.0, stoptime=8.0, dt=1.0)
        self.assertEqual((scenario.starttime, scenario.stoptime, scenario.dt), (2.0, 8.0, 0.5))

        scenario.starttime, scenario.stoptime, scenario.dt = 3.0, 6.0, 0.25
        self.assertEqual((scenario.starttime, scenario.stoptime, scenario.dt), (3.0, 6.0, 0.25))
        self.assertEqual((scenario.model.starttime, scenario.model.stoptime, scenario.model.dt), (2.0, 8.0, 1.0))

    def test_set_property_value(self):
        dictionary = {
            "constants": {
                "constant1": 201.0,
                "constant2": 202.0
            }
        }        
        scenario = SimulationScenario(dictionary=dictionary,name="scenario", model=Model(), scenario_manager_name="scenarioManagerName")

        scenario.set_property_value(name="constant1", value=301.0)

        self.assertEqual(scenario.constants["constant1"],301.0)
        self.assertEqual(scenario.constants["constant2"],202.0)

    def test_rust_field_defaults(self):
        """The four step-by-step fields must default to safe
        values so step-by-step Rust dispatch sees a clean slate on first call."""
        scenario_empty = SimulationScenario(dictionary={}, name="rustFieldsEmpty",
                                            model=None, scenario_manager_name="mgr")
        self.assertIsNone(scenario_empty.rust_model)
        self.assertIsNone(scenario_empty._rust_initial)
        self.assertFalse(scenario_empty._rust_initial_returned)

        # Same defaults when the constructor populates other fields from a dict.
        scenario_with_dict = SimulationScenario(
            dictionary={"constants": {"c": 1.0}},
            name="rustFieldsWithDict",
            model=Model(),
            scenario_manager_name="mgr",
        )
        self.assertIsNone(scenario_with_dict.rust_model)
        self.assertIsNone(scenario_with_dict._rust_initial)
        self.assertFalse(scenario_with_dict._rust_initial_returned)

    def test_get_property_vallue(self):
        dictionary = {
            "constants": {
                "constant1": 1201.0,
                "constant2": 1202.0
            }
        }        
        scenario = SimulationScenario(dictionary=dictionary,name="scenario", model=Model(), scenario_manager_name="scenarioManagerName")

        self.assertEqual(scenario.get_property_value(name="constant1"),1201.0)
        self.assertEqual(scenario.get_property_value(name="constant2"),1202.0)
