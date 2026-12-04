#                                                       /`-
# _                                  _   _             /####`-
# | |                                | | (_)           /########`-
# | |_ _ __ __ _ _ __  ___  ___ _ __ | |_ _ ___       /###########`-
# | __| '__/ _` | '_ \/ __|/ _ \ '_ \| __| / __|   ____ -###########/
# | |_| | | (_| | | | \__ \  __/ | | | |_| \__ \  |    | `-#######/
# \__|_|  \__,_|_| |_|___/\___|_| |_|\__|_|___/  |____|    `- # /
#
# Copyright (c) 2025-2026 transentis labs GmbH
# MIT License

import datetime
import jsonpickle
import os
from .externalStateAdapter import ExternalStateAdapter, InstanceState
from ..logger import log

class FileAdapter(ExternalStateAdapter):
    def __init__(self, compress: bool, path: str):
        super().__init__(compress)
        self.path = path
        log(f"[INFO] FileAdapter initialized with path: {path}, compression: {compress}")

    def load_instance(self, instance_uuid: str) -> InstanceState:
        """
        Override the base class method to handle compression/decompression internally.
        The base class tries to decompress after we've already handled it.
        """
        state = self._load_instance(instance_uuid)

        if(state is not None and state.state is not None):
            self._restore_time_keys(state.state, instance_uuid)

        return state

    def save_instance(self, state: InstanceState):
        """
        Override the base class method to handle compression internally.
        The base class tries to compress before we handle it.
        """
        return self._save_instance(state)

  


    def _save_instance(self, state: InstanceState):
        log(f"[INFO] FileAdapter _save_instance called for instance {state.instance_id if state else 'None'}")
        if self.compress and state is not None and state.state is not None:
            state_copy = self._compress_logs(state.state)
        else:
            state_copy = state.state

        data = {
            "data": {
                "state": jsonpickle.dumps(state_copy),
                "instance_id": state.instance_id,
                "time": state.time.isoformat() if isinstance(state.time, datetime.datetime) else str(state.time),
                "timeout": state.timeout,
                "step": state.step
            }
        }

        file_path = os.path.join(self.path, str(state.instance_id) + ".json")
        log(f"[INFO] Writing instance {state.instance_id} to file: {file_path}")
        try:
            os.makedirs(self.path, exist_ok=True)
            f = open(file_path, "w")
            f.write(jsonpickle.dumps(data))
            f.close()
            log(f"[INFO] Instance {state.instance_id} saved successfully to {file_path}")
        except Exception as e:
            log(f"[ERROR] Failed to write instance {state.instance_id} to file {file_path}: {str(e)}")
            raise


    def _load_state(self) -> list[InstanceState]:
        instances = []
        instance_paths = os.listdir(self.path)

        for instance_uuid in instance_paths:
            if instance_uuid.endswith('.json'):
                uuid = instance_uuid.split(".")[0]
                instance = self._load_instance(uuid)
                if instance:
                    if(instance.state is not None):
                        self._restore_time_keys(instance.state, uuid)
                    instances.append(instance)

        return instances

    def _load_instance(self, instance_uuid: str) -> InstanceState:
        file_path = os.path.join(self.path, str(instance_uuid) + ".json")
        try:
            f = open(file_path, "r")
            instance_data = jsonpickle.loads(f.read())
            f.close()

            decoded_data = jsonpickle.loads(instance_data["data"]["state"])
            instance_id = instance_data["data"]["instance_id"]
            time_str = instance_data["data"]["time"]
            timeout = instance_data["data"]["timeout"]
            step = instance_data["data"]["step"]

            # Parse the time back from string
            try:
                if isinstance(time_str, str):
                    time = datetime.datetime.fromisoformat(time_str)
                else:
                    time = time_str
            except ValueError:
                # Fallback for old format or parsing issues
                time = datetime.datetime.now()

            if self.compress and decoded_data is not None:
                self._decompress_logs(decoded_data)

            result = InstanceState(decoded_data, instance_id, time, timeout, step)
            return result
        except Exception as e:
            log(f"[ERROR] Error loading instance {instance_uuid}: {str(e)}")
            return None

    def delete_instance(self, instance_uuid: str):
        file_path = os.path.join(self.path, str(instance_uuid) + ".json")
        log(f"[INFO] Deleting instance {instance_uuid}, file: {file_path}")
        try:
            os.remove(file_path)
            log(f"[INFO] Instance {instance_uuid} deleted successfully")
        except FileNotFoundError as e:
            # Check if the directory exists - if not, this is a configuration error
            if not os.path.exists(self.path):
                log(f"[ERROR] Error deleting instance {instance_uuid}: {str(e)}")
                raise
            # Otherwise, the file just doesn't exist (instance was in-memory only)
            log(f"[INFO] Instance {instance_uuid} not found in file adapter (may have been in-memory only)")
        except Exception as e:
            log(f"[ERROR] Error deleting instance {instance_uuid}: {str(e)}")
            raise
