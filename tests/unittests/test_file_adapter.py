import unittest, sys, io, datetime, tempfile, importlib, os

import BPTK_Py.logger.logger as logmod
from BPTK_Py.externalstateadapter.externalStateAdapter import InstanceState
from BPTK_Py.externalstateadapter.file_adapter import FileAdapter
from tests.helpers.log_helpers import clear_log, read_log

class TestFileAdapter(unittest.TestCase):
    def setUp(self):
        importlib.reload(logmod)
        logmod.loglevel = "INFO"
        clear_log()

    def test_FileAdapter_load_instance_exception(self):
        fileAdapter = FileAdapter(compress=True, path="invalid_path")

        return_value = fileAdapter._load_instance(instance_uuid="123")

        content = read_log()
        self.assertIsNone(return_value)
        self.assertIn("Error loading instance 123:", content)
        self.assertIn("123.json", content)

    def test_FileAdapter_delete_instance_execption(self):
        fileAdapter = FileAdapter(compress=True, path="invalid_path")

        #Redirect the console output
        old_stdout = sys.stdout
        new_stdout = io.StringIO()
        sys.stdout = new_stdout 

        with self.assertRaises(FileNotFoundError):
            fileAdapter.delete_instance(instance_uuid="456")

        #Remove the redirection of the console output
        sys.stdout = old_stdout
        output = new_stdout.getvalue()

        self.assertIn("Error deleting instance 456:", output)
        self.assertIn("456.json", output)

    def test_save_instance(self):
        tmpdir = tempfile.TemporaryDirectory()

        #results_log already compressed
        instance_id = "already-compressed"
        results_log = {"scenarioManager": {"scenarioA": {"value3": [11, 21], "value4": [12, 22]}}}   
        inst = InstanceState(
            state={
                "results_log": results_log
            },
            instance_id=instance_id,
            time=datetime.datetime(2025, 1, 1, 12, 0, 0),
            timeout={},
            step=1
        )

        fileAdapter = FileAdapter(compress=True, path=tmpdir.name)
        fileAdapter._save_instance(state=inst)

        #results_log cannot be compressed
        results_log2 = {"scenarioManager": {"scenarioA": True}}
        instance_id2 = "already-compressed2"
        inst2 = InstanceState(
            state={
                "results_log": results_log2
            },
            instance_id=instance_id2,
            time=datetime.datetime(2025, 1, 1, 12, 0, 0),
            timeout={},
            step=1
        )
        fileAdapter._save_instance(state=inst2)   

        #a directory that cannot be created: its parent is a file
        blocker = os.path.join(tmpdir.name, "a-file")
        open(blocker, "w").close()
        fileAdapter2 = FileAdapter(compress=True, path=os.path.join(blocker, "state"))
        with self.assertRaises(OSError):
            fileAdapter2._save_instance(state=inst)

        tmpdir.cleanup()

        content = read_log()
        self.assertIn("FileAdapter _save_instance called for instance already-compressed", content)
        self.assertIn("FileAdapter _save_instance called for instance already-compressed2", content)
        self.assertIn("Failed to compress results_log", content)
        self.assertIn("Failed to write instance already-compressed to file", content)

    def test_save_instance_creates_its_directory(self):
        tmpdir = tempfile.TemporaryDirectory()
        path = os.path.join(tmpdir.name, "state", "nested")
        inst = InstanceState(state={"settings_log": {}}, instance_id="new-dir",
                             time=datetime.datetime(2025, 1, 1), timeout={}, step=1)

        FileAdapter(compress=True, path=path)._save_instance(state=inst)

        self.assertTrue(os.path.isfile(os.path.join(path, "new-dir.json")))
        tmpdir.cleanup()

    def test_logs_not_yet_written_are_saved_without_a_warning(self):
        """Between start-instance and begin-session both logs are None."""
        tmpdir = tempfile.TemporaryDirectory()
        inst = InstanceState(state={"settings_log": None, "results_log": None},
                             instance_id="fresh", time=datetime.datetime(2025, 1, 1),
                             timeout={}, step=0)
        adapter = FileAdapter(compress=True, path=tmpdir.name)

        adapter.save_instance(inst)
        loaded = adapter.load_instance("fresh")

        self.assertIsNone(loaded.state["settings_log"])
        self.assertNotIn("[WARN]", read_log())
        tmpdir.cleanup()

    def test_load_state(self):
        tmpdir = tempfile.TemporaryDirectory()

        #prepare file
        instance_id1 = "test-load-state1"
        instance_id2 = "test-load-state2"
        results_log = {"scenarioManager": {"scenarioA": {"value3": [11, 21], "value4": [12, 22]}}}   
        scenario_cache = {"1": {"scenarioManager": {"scenario": {"flow1": {"1": 31}, "flow2": {"1": 32}}}}},
        inst1 = InstanceState(
            state={
                "results_log": results_log,
                "scenario_cache": scenario_cache
            },
            instance_id=instance_id1,
            time=datetime.datetime(2025, 1, 1, 12, 0, 0),
            timeout={},
            step=1
        )
        inst2 = InstanceState(
            state={
                "results_log": results_log,
                "scenario_cache": scenario_cache
            },
            instance_id=instance_id2,
            time=datetime.datetime(2025, 1, 1, 13, 0, 0),
            timeout={},
            step=2
        )        

        fileAdapter = FileAdapter(compress=True, path=tmpdir.name)
        fileAdapter._save_instance(state=inst1)
        fileAdapter._save_instance(state=inst2)

        #load instance
        loaded_inst = fileAdapter._load_state()

        self.assertEqual(len(loaded_inst), 2)
        self.assertIsInstance(loaded_inst, list)
        for instance in loaded_inst:
            self.assertIsInstance(instance,InstanceState)
            self.assertEqual(instance.state.get("scenario_cache"), fileAdapter._restore_numeric_keys(scenario_cache))
        
        tmpdir.cleanup()

    def test_load_instance_exception(self):
        tmpdir = tempfile.TemporaryDirectory()

        #invalid timestamp
        instance_id = "invalid_date_format"
        before = datetime.datetime.now()
        inst = InstanceState(
            state={},
            instance_id=instance_id,
            time="not-a-datetime",
            timeout={},
            step=1
        )        

        fileAdapter = FileAdapter(compress=True, path=tmpdir.name)
        fileAdapter._save_instance(state=inst)

        instance = fileAdapter._load_instance(instance_uuid=instance_id)      
        after = datetime.datetime.now()

        self.assertIsInstance(instance, InstanceState)
        self.assertIsInstance(instance.time, datetime.datetime)
        self.assertGreaterEqual(instance.time, before)
        self.assertLessEqual(instance.time, after)

        #results_log cannot be decompressed
        instance_id2 = "load_not_decompress"
        results_log = {
            "ScenarioManagerA": {
                "ScenarioFoo": {
                    "CONST_OK": [1.0, 2.0],  # valid -
                    "CONST_BAD": 42          # invalid -> TypeError in len(constant)
                }
            }           
        }
        inst2 = InstanceState(
            state={
                "results_log": results_log 
            },
            instance_id=instance_id2,
            time=datetime.datetime(2025, 1, 1, 14, 0, 0),
            timeout={},
            step=1
        )        

        fileAdapter._save_instance(state=inst2)
        instance2 = fileAdapter.load_instance(instance_uuid=instance_id2)        

        content = read_log()
        self.assertIn("Failed to decompress results_log", content)     

        self.assertIsInstance(instance2, InstanceState)
        self.assertEqual(instance2.state["results_log"],results_log)

        tmpdir.cleanup()

    def test_load_instance_non_string_time(self):
        """When the persisted time is not a string it is used verbatim."""
        import jsonpickle
        tmpdir = tempfile.TemporaryDirectory()

        instance_id = "numeric_time"
        numeric_time = 1234567890  # e.g. a raw value, not an ISO-8601 string
        data = {
            "data": {
                "state": jsonpickle.dumps({"results_log": {}}),
                "instance_id": instance_id,
                "time": numeric_time,   # deliberately NOT a string
                "timeout": {},
                "step": 1,
            }
        }
        with open(os.path.join(tmpdir.name, instance_id + ".json"), "w") as f:
            f.write(jsonpickle.dumps(data))

        fileAdapter = FileAdapter(compress=True, path=tmpdir.name)
        instance = fileAdapter._load_instance(instance_uuid=instance_id)

        self.assertIsInstance(instance, InstanceState)
        self.assertEqual(instance.time, numeric_time)

        tmpdir.cleanup()

    def test_delete_instance_exception(self):
        instance_id_delete = "dir_instead_of_file"
        tmpdir = tempfile.TemporaryDirectory()

        dir_as_file_path = os.path.join(tmpdir.name, instance_id_delete + ".json")
        os.mkdir(dir_as_file_path)
        fileAdapter = FileAdapter(compress=True, path=tmpdir.name)

        with self.assertRaises(OSError):
            fileAdapter.delete_instance(instance_id_delete)

        content = read_log()
        self.assertIn(f"Error deleting instance {instance_id_delete}", content)  

        tmpdir.cleanup()
