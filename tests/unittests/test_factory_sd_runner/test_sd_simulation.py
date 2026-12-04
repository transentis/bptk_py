import unittest

from simulation_models.simulation_model import simulation_model
from BPTK_Py import Model
from BPTK_Py.sdsimulation.sd_simulation import SdSimulation
from unittest.mock import patch, MagicMock
import os, datetime
from tests.helpers.log_helpers import clear_log, read_log


class TestSdRunner(unittest.TestCase):
    def test_start_no_equations(self):
        #cleanup logfile
        clear_log()

        model = simulation_model()
        sdSimulation = SdSimulation(model=model, name="testSimulation")

        self.assertIsNone(sdSimulation.start())

        content = read_log()

        self.assertIn("[WARN] testSimulation: No equation to simulate for given model! Check your scenario config of method parameters!", content)  

    @patch("os.makedirs") 
    @patch("os.path.exists", return_value=False) 
    @patch("pandas.DataFrame.to_csv")  
    def test_start_csv(self, mock_to_csv, mock_exists, mock_makedirs):
        model = simulation_model()
        sdSimulation = SdSimulation(model=model, name="testSimulation")

        sdSimulation.start(output=["csv"],equations=["totalValue"])

        mock_exists.assert_called_once_with("./results/") 
        mock_makedirs.assert_called_once_with("./results/")

        datestring = "{}_{}_{}".format(
            datetime.datetime.now().day,
            datetime.datetime.now().month,
            datetime.datetime.now().year
        )
        expected_filename = f"results/results_testSimulation_{datestring}.csv"
        mock_to_csv.assert_called_once_with(expected_filename)

    def test_start_evaluates_the_equations_in_order_in_the_calling_thread(self):
        """One thread per equation made a stochastic run depend on which thread drew
        first. The equations now run one after the other, where start() was called."""
        import threading
        from BPTK_Py import Model

        calls = []
        model = Model(starttime=0.0, stoptime=1.0, dt=1.0, name="ordered")
        for name in ("first", "second"):
            model.add_equation(name, lambda t, name=name: calls.append(
                (name, t, threading.get_ident())) or 0.0)

        SdSimulation(model=model, name="testSimulation").start(equations=["first", "second"])

        self.assertEqual([(name, t) for name, t, _ in calls],
                         [("first", 0.0), ("first", 1.0), ("second", 0.0), ("second", 1.0)])
        self.assertEqual({ident for _, _, ident in calls}, {threading.get_ident()})

    def test_start_leaves_out_a_name_the_model_does_not_have(self):
        """Reporting it, with suggestions, is the caller's job."""
        sdSimulation = SdSimulation(model=simulation_model(), name="testSimulation")

        result = sdSimulation.start(output=["frame"], equations=["totalValue", "totalValu"])

        self.assertEqual(list(result.columns), ["totalValue"])

    def test_start_leaves_out_an_arrayed_element(self):
        """It has no values beside its cells; computing it answered a column of zeros."""
        from tests.helpers.arrayed_fixtures import build_workforce_model
        sdSimulation = SdSimulation(model=build_workforce_model(), name="testSimulation")

        result = sdSimulation.start(output=["frame"], equations=["headcount", "total_headcount"])

        self.assertEqual(list(result.columns), ["total_headcount"])

    def test_start_lets_a_key_error_inside_an_equation_through(self):
        """It used to be reported as a name that is not part of the model, and the
        equation's column quietly went missing."""
        model = simulation_model()
        model.equations["broken"] = lambda t: {}["missing"]
        sdSimulation = SdSimulation(model=model, name="testSimulation")

        with self.assertRaises(KeyError):
            sdSimulation.start(output=["frame"], equations=["broken"])

    @patch("pandas.DataFrame.to_csv")
    def test_start_writes_no_csv_unless_asked(self, mock_to_csv):
        model = simulation_model()

        SdSimulation(model=model, name="testSimulation").start(equations=["totalValue"])

        mock_to_csv.assert_not_called()
