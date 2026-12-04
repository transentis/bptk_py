#                                                       /`-
# _                                  _   _             /####`-
# | |                                | | (_)           /########`-
# | |_ _ __ __ _ _ __  ___  ___ _ __ | |_ _ ___       /###########`-
# | __| '__/ _` | '_ \/ __|/ _ \ '_ \| __| / __|   ____ -###########/
# | |_| | | (_| | | | \__ \  __/ | | | |_| \__ \  |    | `-#######/
# \__|_|  \__,_|_| |_|___/\___|_| |_|\__|_|___/  |____|    `- # /
#
# Copyright (c) 2018-2026 transentis labs GmbH
# MIT License

import itertools
import re
import sys

import json

import pandas as pd
import numpy as np
import BPTK_Py.config.config as default_config
import BPTK_Py.logger.logger as logmod
from .exceptions import RustBackendError, ScenarioValueError
from .util import floating_point as fp
from .logger import log
from .scenariomanager import ScenarioManagerFactory
from .scenariomanager import ScenarioManagerSd
from .scenariomanager import ScenarioManagerHybrid
from .scenariomanager.run_context import scenario_snapshot, session_context
from .scenariorunners import HybridRunner
from .scenariorunners import SdRunner
from .scenariorunners.sd_runner import index_equations
from .util.didyoumean import didyoumean
from .visualizations import visualizer
from copy import deepcopy


def _as_list(value):
    """A comma-separated string as the list of names it holds; a list as it is; None,
    the default of every list parameter, as an empty list."""
    if value is None:
        return []
    return value if isinstance(value, list) else value.split(",")


def _agent_arguments_valid(agents, agent_states, agent_properties, agent_property_types):
    """Log an error and return False if an agent argument is given without the one it needs."""
    if len(agent_states) > 0 and len(agents) == 0:
        log("[ERROR] You may only use the agent_states parameter if you also set the agents parameter!")
        return False

    if len(agent_properties) > 0 and len(agents) == 0:
        log("[ERROR] You may only use the agent_properties parameter if you also set the agents parameter!")
        return False

    if len(agent_properties) > 0 and len(agent_property_types) == 0:
        log("[ERROR] You must set the relevant property types if you specify an agent_property!")
        return False

    if len(agent_property_types) > 0 and len(agent_properties) == 0:
        log(
            "[ERROR] You may only use the agent_property_types parameter if you also set the agent_properties parameter!")
        return False

    return True


def _report_not_found(message, name, candidates):
    """Log `message` as an error, with the nearest of `candidates` as a suggestion."""
    nearest = didyoumean(name, candidates, 3)
    if len(nearest) > 0:
        log("[ERROR] {}! Did you maybe mean one of \"{}\"?".format(message, ", ".join(nearest)))
    else:
        log("[ERROR] {}!".format(message))



class conf:
    def __init__(self):
        self.loglevel = default_config.loglevel
        self.matplotlib_rc_settings = deepcopy(default_config.matplotlib_rc_settings)

        cfg = default_config.configuration
        layout = cfg.pop("slider_layout", None) # Remove Widget since it can not be deepcopied
        self.configuration = deepcopy(cfg)  
        if layout is not None:
            self.configuration["slider_layout"] = layout

def _on_grid(distance, dt):
    """Whether `distance` is a whole number of steps of `dt`, up to floating point."""
    steps = distance / dt
    return abs(steps - round(steps)) < 1e-9 * max(1.0, abs(steps))


def _session_timing(snapshots, starttime, dt):
    """The start time and the dt of a session over the scenarios in `snapshots`.

    Without a start time, the session starts with the scenario that starts last; without
    a dt, it steps by the scenarios' largest dt. A start before a scenario's start time,
    or between two of its steps, and a dt that is no multiple of a scenario's dt are
    refused: the engines would compute a time the scenario has no step at.
    """
    runspecs = [(scenario, snapshot["runspecs"]) for manager in snapshots.values()
                for scenario, snapshot in manager.items()]
    if not runspecs:
        return (0.0 if starttime is None else starttime), (1.0 if dt is None else dt)
    if starttime is None:
        starttime = max(specs["starttime"] for _, specs in runspecs)
    if dt is None:
        dt = max(specs["dt"] for _, specs in runspecs)
    for scenario, specs in runspecs:
        if starttime < specs["starttime"] or not _on_grid(starttime - specs["starttime"], specs["dt"]):
            raise ScenarioValueError(
                "The session cannot start at {}: scenario '{}' starts at {} and steps by {}. Start "
                "it at one of the scenario's steps, or leave starttime out.".format(
                    starttime, scenario, specs["starttime"], specs["dt"]))
        if dt <= 0 or not _on_grid(dt, specs["dt"]) or round(dt / specs["dt"]) < 1:
            raise ScenarioValueError(
                "The session cannot step by {}: scenario '{}' steps by {}. A session steps by a "
                "multiple of its scenarios' dt, or by theirs if dt is left out.".format(
                    dt, scenario, specs["dt"]))
    return float(starttime), float(dt)


class bptk():
    """
    The Main entry point for managing simulation scenarios for Agent-based models, hybrid models, SD-DSL models and XMILE models.

    Upon instantiation, the class automatically reads all scenario files located in the scenarios folder and instantiates the scenarios defined there. The location of the scenarios folder can be set via the configuration passed to the initializer, default is "./scenarios".

    The class also provides methods to register new scenario managers and scenarios dynamically.

    Once all scenarios are set up, you can run them and plot the results.

    Args:
        loglevel: String.
            Configures the loglevel, which can be either ERROR, WARN (Default) or INFO. Logfile is stored in the root directory under bptk_py.log
        configuration: Conf.
            Defaults to None. Containts settings for loglevels, maplotlib and colors.

    """

    #: PyPI's JSON API. It replaced the XML-RPC search endpoint distlib used
    #: until 2.4.1 - PyPI switched that off, so `update` could only ever raise.
    PYPI_URL = "https://pypi.org/pypi/bptk-py/json"

    @staticmethod
    def _version_tuple(version):
        """Parse a dotted version string into a tuple of integers.

        BPTK versions are plain X.Y.Z, so comparing numeric tuples is enough and
        saves a dependency for what is a single `<`. Any non-numeric suffix on a
        component (`2.5.0rc1`) is cut off, and so are the components after it.
        """
        parts = []
        for component in str(version).split("."):
            digits = re.match(r"\d+", component)
            if not digits:
                break
            parts.append(int(digits.group()))
        return tuple(parts)

    @classmethod
    def update(cls):
        """Update BPTK to latest version

        This method updates BPTK to the newest version that's available on PyPi.

        """
        def isnotebook():
            try:
                shell = get_ipython().__class__.__name__
                if shell == 'ZMQInteractiveShell':
                    return True  # Jupyter notebook or qtconsole
                elif shell == 'TerminalInteractiveShell':
                    return False  # Terminal running IPython
                else:
                    return False  # Other type (?)
            except NameError:
                return False  # Probably standard Python interpreter

        import BPTK_Py
        import subprocess
        import urllib.error
        import urllib.request

        try:
            with urllib.request.urlopen(cls.PYPI_URL, timeout=10) as response:
                package_version = json.load(response)["info"]["version"]
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as e:
            print("Could not reach the Python Packaging Index (PyPI): {}".format(e))
            return

        print(
            "Available version from Python Packaging Index (PyPI): {}. Your version is: {}".format(package_version,
                                                                                                   BPTK_Py.__version__))

        if cls._version_tuple(BPTK_Py.__version__) < cls._version_tuple(package_version):
            print("Attempting to update to newer version. This may take a little while.")
            errorCode = subprocess.check_call([sys.executable, '-m', 'pip', 'install', "-U", 'BPTK-Py'])
            if errorCode == 0:
                print("Update successfully completed!")
                if isnotebook():
                    print(
                        "It seems like you are working in a Jupyter Notebook/Lab environment. Please restart your kernel now to use the newest version!")
            else:
                print("Error Updating!")
        else:
            print("Nothing to do. BPTK_Py is up to date!")

    def __init__(self, loglevel="WARN", configuration=None):
        """Initialize BPTK.

        Configures the loglevel and the matplotlib config. Set up the scenario manager factory and instantiates the scenario manager factory and visualizer

        Args:
            loglevel: String.
                Configures the loglevel, which can be either ERROR, WARN (Default) or INFO. Logfile is stored in the root directory under bptk_py.log
            configuration: Conf.
                Defaults to None. Containts settings for loglevels, maplotlib and colors.
        """
        config = conf()
        import BPTK_Py
        self.version = BPTK_Py.__version__

        if configuration and isinstance(configuration, dict):

            for key in config.configuration.keys():
                if key in configuration.keys():
                    config.configuration[key] = configuration[key]

            if "matplotlib_rc_settings" in configuration.keys():
                config.matplotlib_rc_settings = configuration["matplotlib_rc_settings"]
            else:
                configuration["matplotlib_rc_settings"] = default_config.matplotlib_rc_settings
                config.matplotlib_rc_settings = default_config.matplotlib_rc_settings

        self.config = config

        if loglevel in ["WARN", "ERROR", "INFO"]:
            self.config.loglevel = loglevel
        else:
            log("[ERROR] Invalid log level {}, using {} instead. Valid loglevels: {}".format(
                loglevel, self.config.loglevel, str(["INFO", "WARN", "ERROR"])))

        logmod.logmodes = self.config.configuration["log_modes"]
        logmod.loglevel = self.config.loglevel
        logmod.logfile = self.config.configuration["log_file"]

        # Default execution backend for SD scenarios. The value is
        # copied from `configuration` into config.configuration by the generic loop
        # above (default "python", from config.py); validate it here — after logging
        # is configured — so an invalid value is reported through the configured
        # logger and falls back. Every method of this instance that takes a backend -
        # run_scenarios(), plot_scenarios(), begin_session() - uses this one unless
        # it is given another. Model.simulate() is the model's, not the instance's,
        # and stays "python".
        self.default_backend = self.config.configuration.get("default_backend", "python")
        if self.default_backend not in ("python", "rust"):
            log("[ERROR] Invalid default_backend '{}' — falling back to 'python'".format(self.default_backend))
            self.default_backend = "python"

        # Configure Logfire if specified in configuration
        if self.config.configuration.get("logfire_config") and isinstance(self.config.configuration["logfire_config"], dict):
            try:
                if logmod.configure_logfire(**self.config.configuration["logfire_config"]):
                    log("[INFO] Pydantic Logfire configured successfully")
            except ImportError:
                # The observability extra is missing. Asking for Logfire and
                # getting silence would be worse than the error.
                raise
            except Exception as e:
                log(f"[WARN] Failed to configure Logfire: {e}")

        # Plot settings belong to this instance. They are neither written into the global
        # plt.rcParams - that restyled every chart in the process, ours or not - nor into
        # the package-wide configuration, which made two cells of a notebook restyle each
        # other: whichever was run last decided how both looked.
        #
        # The package-wide `plotting_config` stays the default and the look of the two
        # paths with no bptk() in reach, Element.plot() and plot_agent_stats().
        #
        # visualizations imports matplotlib lazily, so this is safe on a headless install.
        from BPTK_Py.visualizations import plotting_config as package_plotting_config
        self.plotting_config = package_plotting_config.copy()
        if configuration and isinstance(configuration, dict):
            self.plotting_config.update(configuration)

        self.scenario_manager_factory = ScenarioManagerFactory(self.config.configuration["set_scenario_monitor"],
                                                               self.config.configuration["set_model_monitor"],
                                                               self.config.configuration["scenario_storage"])

        import sys
        from pathlib import Path
        scenario_storage_path = Path(self.config.configuration["scenario_storage"]).resolve()
        base_path = scenario_storage_path.parent
        if str(base_path) not in sys.path:
            sys.path.append(str(base_path))
        self.scenario_manager_factory.get_scenario_managers()

        self.visualizer = visualizer(config=self.config, plot_config=self.plotting_config)
        self.session_state = None

    def train_scenarios(self, scenarios, scenario_managers, episodes=1, agents=None, agent_states=None,
                          agent_properties=None, agent_property_types=None, series_names=None, return_df=False,
                          progress_bar=False):
        """Used to run a scenario repeatedly in episodes.

        Ensures that the begin_epsiode and end_epsisode methods are called on the underlying model.

        The method plots the agent states and properties that are passed to the method ... this will typically be data used to evaluate whether training was successful.

        Once the scenario has been trained, it can be used in plot_scenarios like any other scenario.

        This method only works for agent-based and hybrid models.

        Args:
            scenarios: List.
                The scenarios to run.
            scenario_managers: List.
                The scenario managers to select the scenarios from
            episodes: Integer (Default=1).
                The number of episodes to run
            agents: List (Default=None).
                The agents containing the results we want to measure.
            agent_states: List (Default=None).
                The agent state information we are interested in.
            agent_properties: List (Default=None).
                The agent property information we are interested in.
            agent_property_types: List (Default=None).
                The agent property type we are interested in.
            series_names: Dictionary (Default=None).
                Allows renaming of variables in the plots
            return_df: Boolean (Default=False).
                Defines whether to plot the results (default) or return results as a dataframe.
            progress_bar: Boolean (Default=False).
                If true, display a progress bar that tracks the epsiode number.

        Returns:
            dataframe: If return_df is true it returns a dataframe of the results, otherwise the results are plotted directly.
        """
        agents = [] if agents is None else agents
        agent_states = [] if agent_states is None else agent_states
        agent_properties = [] if agent_properties is None else agent_properties
        agent_property_types = [] if agent_property_types is None else agent_property_types

        # Avoid a shared mutable default: series_names is mutated below (renaming
        # rule), so a dict default would leak state across calls.
        series_names = series_names if series_names is not None else {}

        log("[INFO] Starting model training")

        if not progress_bar:
            return self._train_scenarios(scenarios, scenario_managers, episodes, agents, agent_states,
                                           agent_properties, agent_property_types, series_names, return_df)

        # Run in the calling thread: the bar updates without one, and a thread would
        # lose the result and any exception, and plot outside the main thread.
        from .util import ProgressBar

        progress_widget = ProgressBar(description='Running')
        try:
            return self._train_scenarios(scenarios, scenario_managers, episodes, agents, agent_states,
                                           agent_properties, agent_property_types, series_names, return_df,
                                           progress_widget)
        finally:
            progress_widget.close()

    def _set_state(self, state):
        if(state is not None and not "lock" in state.keys()):
            state["lock"] = False
        self.session_state = state

    def lock(self):
        if self.session_state is not None:
            self.session_state["lock"] = True
    def unlock(self):
        if self.session_state is not None:
            self.session_state["lock"] = False
    def is_locked(self):
        if self.session_state is not None:
            if(not "lock" in self.session_state.keys()):
                return False
            return self.session_state["lock"]
        return False

    def _train_scenarios(self, scenarios, scenario_managers, episodes=1, agents=None, agent_states=None,
                           agent_properties=None, agent_property_types=None, series_names=None, return_df=False,
                           progress_widget=None):
        """
        Used to run a simulation repeatedly in episodes. Ensures that the begin_epsiode and end_epsisode methds are called on the underlying model. Currently this method only works on agent-based-models
            :param episodes: the number of episodes to run
            :param scenarios: the scenarios to run
            :param scenario_managers: the scenario managers to select the scenarios from
            :param agents: the agents containing the results we want to measure.
            :param agent_states: the agent state information we are interested in
            :param agent_properties: the agent property information we are interested in
            :param agent_property_types: the agent property type we are interested in
            :param series_names: allows renaming of variables in the plots
            :param progressBar: shows a progress bar that tracks the epsiode number
            :return: If return_df is true it returns a dataframe of the results, otherwise the results are plotted directly.
        """

        # Avoid a shared mutable default: series_names is mutated below (renaming
        # rule), so a dict default would leak state across calls.
        series_names = series_names if series_names is not None else {}

        scenarios = _as_list(scenarios)
        scenario_managers = _as_list(scenario_managers)
        agents = _as_list(agents)
        agent_states = _as_list(agent_states)
        agent_properties = _as_list(agent_properties)
        agent_property_types = _as_list(agent_property_types)

        # MAKE A SERIES RENAMING RULE IN CASE WE ONLY OBSERVER ONE SCENARIO MANAGER AND SCENARIO
        if len(scenario_managers) == 1 and len(scenarios) == 1:
            if len(agents) > 0:
                for agent in agents:
                    series_names[scenario_managers[0] + "_" + scenarios[0] + "_" + agent] = agent

        if not _agent_arguments_valid(agents, agent_states, agent_properties, agent_property_types):
            return None

        dfs = []
        for _ , manager in self.scenario_manager_factory.scenario_managers.items():

            # Handle abm, sd-dsl and hybrid models (agents)
            if manager.type == "abm" and manager.name in scenario_managers and len(agents) > 0:
                runner = HybridRunner(self.scenario_manager_factory)
                dfs += [runner.train_scenario(
                    scenarios=[scenario for scenario in manager.scenarios.keys() if scenario in scenarios],
                    agents=agents, agent_states=agent_states, agent_properties=agent_properties,
                    agent_property_types=agent_property_types, progress_widget=progress_widget,
                    scenario_managers=[manager.name],
                    episodes=episodes
                )]

        if len(agents) == 0:
            log("[ERROR] No agents given, aborting!")
            return None



        # prepare dataframes
        else:
            if len(dfs) == 0:
                log("[WARN] No output data produced. Hopefully this was your intention.")
                return None

            if len(dfs) > 1:
                df = dfs.pop(0)
                for tmp_df in dfs:
                    df = df.join(tmp_df)
            else:
                df = dfs[0]

            return self.visualizer.plot(df=df,
                                        return_df=return_df,
                                        visualize_from_period=0,
                                        visualize_to_period=0,
                                        stacked=self.config.configuration["stacked"],
                                        kind=self.config.configuration["kind"],
                                        title="Training Results",
                                        alpha=self.config.configuration["alpha"],
                                        x_label="Episodes",
                                        y_label="Results",
                                        start_date="",
                                        series_names=series_names
                                        )


    def begin_session(self, scenarios, scenario_managers, settings=None, equations=None, starttime=None, dt=None,
                      backend=None, seed=None):
        """Begins a session to allow stepwise simulation of System Dynamics scenarios.

        This resets the internal session cache, there can only be one session at any time.

        It also resets the scenario cache for all scenarios that are passed to the session.

        The session starts at the latest start time of its scenarios, or at `starttime` if
        that is later still; it steps by its scenarios' dt, or by `dt` to sample them more
        coarsely.

        The stop time is set internally to be the minimum of all the scenario stop times.

        Args:
            scenarios: List.
                Names of scenarios to plot
            scenario_managers: List.
                Names of scenario managers to plot
            settings: Dict.
                Dictionary of settings that can override default scenario settings
            equations: list.
                Names of equations to simulate. A session runs System Dynamics
                scenarios only; an agent-based model runs with run_scenarios().
            starttime: Float (Default=None)
                Time at which to start: the scenarios' start time if None. A start before
                a scenario's start time, or between two of its steps, is refused with
                ScenarioValueError.
            dt: Float (Default=None)
                How far each run_step advances: the scenarios' dt if None. A larger dt
                samples the scenarios; it has to be a multiple of every scenario's dt,
                and anything else is refused with ScenarioValueError.
            backend: String (Default=None)
                Execution backend for SD scenarios: "python" or "rust". When None
                (the default), the instance's ``default_backend`` is used (itself
                "python" unless configured otherwise), so an explicit value here
                always overrides the instance default. When "rust", each scenario
                lazily initialises a RustSdModel on its first step; if JSON
                serialisation or any Rust call fails, the step raises
                RustBackendError naming the cause - the session does not continue
                on the Python engine.
            seed: Int (Default=None)
                Optional RNG seed for the Rust backend. Pinning it makes a
                stochastic model's trajectory reproducible, which is what lets a
                Rust-backed session be replayed identically after the serving
                process restarts (state externalisation / resume). Leave it None
                (the default) for deterministic models — they have no RNG, so the
                seed never comes into play and resume is exact regardless. A
                stochastic model that needs resume-reproducibility must pass an
                explicit seed. Ignored by the Python backend.

        """
        settings = {} if settings is None else settings
        self.session_state = None
        self._session_held_draws = {}

        # Resolve the backend: an explicit argument wins, otherwise fall back to
        # the instance default (configurable via configuration["default_backend"]).
        backend = backend if backend is not None else self.default_backend

        scenarios = _as_list(scenarios)
        scenario_managers = _as_list(scenario_managers)
        equations = _as_list(equations)
        settings = settings if isinstance(settings,dict) else json.loads(settings)

        if len(equations) == 0:
            log("[ERROR] begin_session: No equations to simulate given! Aborting!")
            return None

        if len(scenario_managers) == 0:
            log(
                "[ERROR] Did not find any of the scenario manager(s) you specified. Maybe you made a typo or did not store the model in the scenarios folder? Scenario folder: \"{}\"".format(
                    self.config.configuration["scenario_storage"]))
            return None

        # Names that matched nothing. run_scenarios reports these with a suggestion;
        # a session that swallows a typo is worse than a run that does, because the
        # caller then steps a session which will never carry the scenario they asked
        # for and nothing ever says why.
        known_managers = self.scenario_manager_factory.scenario_managers
        for scenario_manager_name in scenario_managers:
            if scenario_manager_name not in known_managers:
                _report_not_found("begin_session: scenario manager \"{}\" not found".format(scenario_manager_name),
                                  scenario_manager_name, known_managers)

        #TODO need methods in scenario_manager_factory to make the following easier ...

        available_scenarios = self.scenario_manager_factory.get_scenarios(
            scenario_managers=[name for name in scenario_managers if name in known_managers])
        for scenario_name in scenarios:
            if scenario_name not in available_scenarios:
                _report_not_found("begin_session: scenario \"{}\" not found in any of the scenario managers given".format(
                    scenario_name), scenario_name, available_scenarios)

        # Sessions are System Dynamics only. The cache below asks every scenario for
        # its memo grid, which an agent-based model has no equivalent of, so the call
        # used to die several frames down on `AttributeError: _get_cache is invalid`.
        # The branch in run_step that prints "run_step currently only supports SD
        # scenarios" was unreachable for the same reason: no such session ever began.
        agent_based = [name for name in scenario_managers
                       if name in known_managers and known_managers[name].type != "sd"]
        if len(agent_based) > 0:
            log("[ERROR] begin_session: sessions support System Dynamics scenarios only, and \"{}\" is agent-based. Use run_scenarios() to simulate it.".format(
                ", ".join(agent_based)))
            return None

        index_equations(equations, {name: sc for name, sc in available_scenarios.items() if name in scenarios},
                        caller="begin_session")

        stoptime_ = None

        # The Python engine's memo of each scenario, filled step by step
        scenario_cache = {}
        # Each scenario's values as the session begins, the session's settings on top.
        # The session computes from these, not from the scenario, which it never writes to.
        scenario_snapshots = {}
        # Rust-backed sessions persist the engine's computed memo grid here (analogous
        # to scenario_cache for Python) so a resumed session can rebuild the Rust
        # engine by importing the grid instead of replaying every step. None until the
        # first step of a scenario has run. See _restore_rust_session.
        rust_state = {}
        for _, manager in self.scenario_manager_factory.scenario_managers.items():
            if manager.name in scenario_managers:
                scenario_cache[manager.name]={}
                scenario_snapshots[manager.name]={}
                rust_state[manager.name]={}
                for scenario,scenario_object in manager.scenarios.items():
                    if scenario in scenarios:
                        snapshot = scenario_snapshot(scenario_object, settings.get(manager.name, {}).get(scenario))
                        scenario_snapshots[manager.name][scenario] = snapshot
                        stoptime_ = min(stoptime_, snapshot["runspecs"]["stoptime"]) if stoptime_ is not None \
                            else snapshot["runspecs"]["stoptime"]
                        scenario_cache[manager.name][scenario]={}
                        rust_state[manager.name][scenario]=None

        starttime_, dt = _session_timing(scenario_snapshots, starttime, dt)

        if backend not in ("python", "rust"):
            log("[ERROR] begin_session: invalid backend '{}' — falling back to 'python'".format(backend))
            backend = "python"

        self.session_state = {
            "scenarios": scenarios,
            "scenario_managers": scenario_managers,
            "settings": settings,
            "equations": equations,
            "step": starttime_,
            "starttime": starttime_,
            "stoptime": stoptime_,
            "dt": dt,
            "settings_log":{},
            "results_log":{},
            "scenario_cache":scenario_cache,
            "scenario_snapshots":scenario_snapshots,
            "rust_state":rust_state,
            "lock": False,
            "backend": backend,
            "backend_seed": seed,
        }

    def end_session(self):
        """Ends a session, resets the cache of all relevant scenarios and deletes the session state."""
        if self.session_state is not None:
            for _, manager in self.scenario_manager_factory.scenario_managers.items():
                if manager.name in self.session_state["scenario_managers"]:
                    for scenario, scenario_object in manager.scenarios.items():
                        if scenario in self.session_state["scenarios"]:
                            # Release any Rust stepping state held on the scenario.
                            # Scenario objects outlive sessions, so without this the next
                            # session would inherit a stale rust_model with a wrong cursor.
                            if getattr(scenario_object, "rust_model", None) is not None:
                                try:
                                    scenario_object.rust_model.reset()
                                except Exception as error:
                                    # The state is dropped below either way; a failing reset
                                    # only means there was less to release
                                    log("[WARN] end_session: releasing the Rust state of {} failed: {}".format(
                                        scenario, error))
                                scenario_object.rust_model = None
                                scenario_object._rust_initial = None
                                scenario_object._rust_initial_returned = False
            self.session_state=None



    def progress(self):
        """Returns the progress of a session as float: the share of its steps that have run.

        0.0 before the first step, 1.0 once the step at the stop time has run.
        """
        starttime = float(self.session_state["starttime"])
        stoptime = float(self.session_state["stoptime"])
        dt = float(self.session_state["dt"])
        steps = round((stoptime - starttime) / dt) + 1
        done = round((float(self.session_state["step"]) - starttime) / dt)
        return done / steps



    def run_step(self, settings=None, flat=False):
        """Run the next step of a session.

        Args:
            settings: Dictionary (Default=None)
                The settings to apply to this step.
        """
        if not self.session_state:
            return None

        scenario_managers = self.session_state["scenario_managers"]
        scenarios = self.session_state["scenarios"]
        equations = self.session_state["equations"]
        step = self.session_state["step"]
        stoptime = self.session_state["stoptime"]
        dt=self.session_state["dt"]

        if step>stoptime:
            return {"msg":"Stoptime reached"}

        simulation_results = {manager:{} for manager in scenario_managers}
        flat_results = {manager:{} for manager in scenario_managers}

        # If this is a Rust-backed session that was just restored from external state,
        # the in-memory RustSdModel handles are gone. Rebuild them — by importing the
        # persisted memo grid where available, else by replaying the settings_log — so
        # the engine's cursor reaches the current step before we compute a new value.
        # No-op for in-memory (non-resumed) sessions and for the Python backend.
        if self.session_state.get("backend", "python") == "rust":
            self._restore_rust_session()

        for _ , manager in self.scenario_manager_factory.scenario_managers.items():

            # Sessions are System Dynamics only: begin_session refuses anything else
            if manager.name in scenario_managers and manager.type == "sd" and len(equations) > 0:
                runner = SdRunner(self.scenario_manager_factory)

                simulation_results[manager.name] = runner.run_scenario_step(
                    step=step,
                    scenarios=[scenario for scenario in manager.scenarios.keys() if scenario in scenarios],
                    equations=equations,
                    scenario_manager=manager.name,
                    settings = settings,
                    backend=self.session_state.get("backend", "python"),
                    seed=self.session_state.get("backend_seed"),
                    session=self.session_state,
                    held_draws=self.__dict__.setdefault("_session_held_draws", {}).setdefault(manager.name, {}),
                )

                if(flat):
                    flat_results[manager.name] = dict()

                    for scenario in simulation_results[manager.name]:
                        flat_results[manager.name][scenario] = dict()

                        for value in simulation_results[manager.name][scenario]:
                            value_content = simulation_results[manager.name][scenario][value]
                            flat_results[manager.name][scenario][value] = value_content[list(value_content.keys())[0]]

        # For a Rust-backed session, also persist the engine's memo grid so the
        # session can resume by importing it (no per-round replay). export_state()
        # returns None if the scenario has no live rust_model (it has not run a step yet).
        if self.session_state.get("backend", "python") == "rust":
            for _, manager in self.scenario_manager_factory.scenario_managers.items():
                if manager.name in scenario_managers and manager.type == "sd":
                    for scenario, sc in manager.scenarios.items():
                        if scenario in scenarios and getattr(sc, "rust_model", None) is not None:
                            try:
                                self.session_state["rust_state"][manager.name][scenario] = sc.rust_model.export_state()
                            except Exception as e:
                                log("[WARN] export_state failed for '{}': {} — will fall back to replay on resume".format(scenario, str(e)))
                                self.session_state["rust_state"][manager.name][scenario] = None

            
        # log settings and results
        self.session_state["settings_log"][step] = settings
        self.session_state["results_log"][step] = simulation_results

        # Move the session forward, onto the grid: added up, a dt of 0.1 drifts off it
        starttime = self.session_state["starttime"]
        self.session_state["step"] = fp.normalize(step + dt, dt, starttime, max(fp.scale(starttime), fp.scale(dt)))

        return flat_results if flat else simulation_results

    def _restore_rust_session(self):
        """Rebuild the Rust engine state for a session restored from external state.

        The Python backend recomputes any timestep from scratch on demand (its
        evaluator recurses down to starttime), so it resumes implicitly. The Rust
        engine is a stateful cursor whose live ``RustSdModel`` handle is *not* part
        of the serialised ``session_state``. After a process restart the handle is
        gone and must be rebuilt. Two strategies:

        1. **Import** (fast, default): if the persisted ``rust_state`` holds an
           exported memo grid for the scenario, rebuild the engine by importing that
           grid directly — O(1) in the number of rounds. The per-step overrides from
           ``settings_log`` are folded (last-value-wins) and re-applied so future
           steps evaluate with the correct equations, but the grid itself is NOT
           recomputed. For a stochastic model the mid-stream RNG position is not
           restored, so the resumed run takes a different random path from here on
           (documented trade-off); already-computed values are preserved exactly.
        2. **Replay** (fallback): if there is no exported grid (e.g. export failed,
           or the scenario fell back to the Python backend), replay the recorded
           ``settings_log`` step-by-step to drive the cursor back to the current
           step. This is O(rounds) per resume and, per round, O(rounds^2) overall,
           but it is always correct including bit-identical stochastic replay.

        This is a no-op when the session is still in memory (each scenario already
        holds a live ``rust_model``). It is self-guarding: once a scenario's ``rust_model`` is rebuilt it
        won't be restored again, so calling this on every ``run_step`` is cheap.

        The step grid (``starttime`` / ``dt`` / current ``step``) — not the
        ``settings_log`` keys — drives the replay: state compression drops steps
        whose per-step settings were empty, so the log is not a reliable count.
        """
        starttime = float(self.session_state["starttime"])
        dt = float(self.session_state["dt"])
        current_step = float(self.session_state["step"])

        # Number of steps already computed before the one we're about to run.
        n_done = int(round((current_step - starttime) / dt))
        if n_done <= 0:
            # Still at the first step — nothing has advanced yet, nothing to restore.
            return

        scenario_managers = self.session_state["scenario_managers"]
        scenarios = self.session_state["scenarios"]
        equations = self.session_state["equations"]
        seed = self.session_state.get("backend_seed")
        rust_state = self.session_state.get("rust_state", {})

        # Index the recorded per-step settings by step index so they survive both
        # the compression-dropped-empties case and JSON key stringification.
        settings_by_index = {}
        for k, v in self.session_state.get("settings_log", {}).items():
            idx = int(round((float(k) - starttime) / dt))
            settings_by_index[idx] = v

        for _, manager in self.scenario_manager_factory.scenario_managers.items():
            if manager.name not in scenario_managers or manager.type != "sd":
                continue

            # Scenarios in scope that need their rust_model rebuilt.
            to_restore = [
                sc_name for sc_name, sc_obj in manager.scenarios.items()
                if sc_name in scenarios
                and getattr(sc_obj, "rust_model", None) is None
            ]
            if not to_restore:
                continue

            runner = SdRunner(self.scenario_manager_factory)
            replay_scenarios = []
            for sc_name in to_restore:
                sc = manager.scenarios[sc_name]
                blob = rust_state.get(manager.name, {}).get(sc_name)
                if blob is None:
                    replay_scenarios.append(sc_name)
                    continue
                try:
                    # The session's context as the steps played so far left it - what the
                    # engine's constants and tables would hold after a full replay
                    own = runner._session_of(self.session_state, manager.name, sc_name, sc)
                    context = session_context(own["snapshot"], own["settings_log"], manager.name, sc_name,
                                              current_step, model=sc.model)
                    runner.restore_scenario_state_rust(sc, equations, blob, context, seed=seed)
                except (RustBackendError, ValueError, ImportError, AttributeError) as e:
                    log("[WARN] Rust import_state failed for '{}': {} — replaying instead".format(sc_name, str(e)))
                    sc.rust_model = None
                    sc._rust_initial = None
                    sc._rust_initial_returned = False
                    replay_scenarios.append(sc_name)

            # Fallback: replay any scenario without a usable exported grid.
            for i in range(n_done):
                if not replay_scenarios:
                    break
                runner.run_scenario_step(
                    step=starttime + i * dt,
                    scenarios=replay_scenarios,
                    equations=equations,
                    scenario_manager=manager.name,
                    settings=settings_by_index.get(i),
                    backend="rust",
                    seed=seed,
                    session=self.session_state,
                )

    def session_results(self, index_by_time=True, flat=False):
        """Return the results collected so far within a session

        Args:
            index_by_time: Boolean.
                Indey by time (default) or else by scenario manager,scenario and equation.

        Returns:
            By default this returns a dictionary of the results indexed by timestep – this is essentially just a collection of the results created by run_step. If index_by_time==False, a dictionary is returned that is structure by scenario managers, scenarios and the equations - this resembles the data structure returend by run_scenarios.
        """
        if not self.session_state:
            return {}

        if index_by_time:
            return self.session_state["results_log"]
        else:
            # need to rebuild the structure
            results = {}

            for _, manager in self.scenario_manager_factory.scenario_managers.items():

                if manager.name in self.session_state["scenario_managers"] and manager.type == "sd" and len(self.session_state["equations"]) > 0:
                    for scenario in manager.scenarios.keys():
                        if scenario in self.session_state["scenarios"]:
                            for equation in self.session_state["equations"]:
                                for step, step_result in self.session_state["results_log"].items():
                                    if manager.name not in results:
                                        results[manager.name] = {}
                                    if scenario not in results[manager.name]:
                                        results[manager.name][scenario] = {}
                                    if "equations" not in results[manager.name][scenario]:
                                        results[manager.name][scenario]["equations"]={}
                                    if equation not in results[manager.name][scenario]["equations"]:
                                        if flat:
                                            results[manager.name][scenario]["equations"][equation] = []
                                        else:
                                            results[manager.name][scenario]["equations"][equation] = {}
                                    if flat:
                                        results[manager.name][scenario]["equations"][equation].append(step_result[manager.name][scenario][equation][step])
                                    else:
                                        results[manager.name][scenario]["equations"][equation][step] = step_result[manager.name][scenario][equation][step]

            return results

    def run_scenarios(self, scenarios, scenario_managers, agents=None, agent_states=None, agent_properties=None,
                       agent_property_types=None, equations=None, series_names=None,
                       progress_bar=False,
                       return_format = "df",
                       backend = None,
                       settings = None
                       ):

        """Run a set of scenarios.

        Return the results either as dictionaries or as a dataframe.

        Args:
            scenarios: List.
                Names of scenarios to plot
            scenario_managers: List.
                Names of scenario managers to plot
            agents: List.
                List of agents to plot (Agent based modelling)
            agent_states: List.
                List of agent states to plot, REQUIRES "AGENTS" param
            agent_properties: List.
                List of agent properties to plot, REQUIRES "AGENTS" param
            equations: list.
                Names of equations to plot (System Dynamics).
            series_names: Dict.
                Names of series to rename to, using a dict: {equation_name : rename_to}
            progress_bar: Boolean.
                Set True if you want to show a progress bar (useful for ABM simulations)
            return_format: String.
                The data type of the return, which can either be 'df' for dataframe, 'dict' for a dictionary of dataframes or 'json' for a JSON string.
            backend: String (Default=None).
                Execution backend: 'python' or 'rust'. Only applies to SD scenarios.
                None uses the instance's ``default_backend``, which is 'python' unless
                configured otherwise.
            settings: Dict (Default=None).
                Constants, points and runspecs for this run only, as
                {scenario_manager: {scenario: {"constants": .., "points": .., "runspecs": ..}}}.
                They apply on top of the scenarios' own; the scenarios are not changed.

        Returns:
            Based on the return_format value, results are returned as df, dict, or a json string
        """

        scenarios = _as_list(scenarios)
        scenario_managers = _as_list(scenario_managers)
        equations = _as_list(equations)
        agents = _as_list(agents)
        agent_states = _as_list(agent_states)
        agent_properties = _as_list(agent_properties)
        agent_property_types = _as_list(agent_property_types)


        if len(agents) == len(equations) == 0:
            log("[ERROR] Neither any agents nor equations to simulate given! Aborting!")
            return None

        # Avoid a shared mutable default: a dict default belongs to the function,
        # not to the call, so a renaming rule written into it outlives the call and
        # every bptk() instance in the process.
        series_names = series_names if series_names is not None else {}

        backend = backend if backend is not None else self.default_backend

        # MAKE A SERIES RENAMING RULE IN CASE WE ONLY OBSERVER ONE SCENARIO MANAGER AND SCENARIO
        if len(scenario_managers) == 1 and len(scenarios) == 1:
            if len(agents) > 0:
                for agent in agents:
                    if not scenario_managers[0] + "_" + scenarios[0] + "_" + agent in series_names.keys():
                        series_names[scenario_managers[0] + "_" + scenarios[0] + "_" + agent] = agent
            else:
                for equation in equations:
                    if not scenario_managers[0] + "_" + scenarios[0] + "_" + equation in series_names.keys():
                        series_names[scenario_managers[0] + "_" + scenarios[0] + "_" + equation] = equation

        if not _agent_arguments_valid(agents, agent_states, agent_properties, agent_property_types):
            return

        simulation_results = []

        if len(scenario_managers) == 0:
            log(
                "[ERROR] Did not find any of the scenario manager(s) you specified. Maybe you made a typo or did not store the model in the scenarios folder? Scenario folder: \"{}\"".format(
                    self.config.configuration["scenario_storage"]))
            return None

        consumed_scenarios = []
        consumed_scenario_managers = []
        abm_results_dict = dict()
        sd_results_dict = dict()
        for _ , manager in self.scenario_manager_factory.scenario_managers.items():

            # Handle Hybrid scenarios
            if manager.type == "abm" and manager.name in scenario_managers and len(agents) > 0:

                consumed_scenario_managers += [manager.name]
                consumed_scenarios += [scenario for scenario in manager.scenarios.keys() if scenario in scenarios]


                runner = HybridRunner(self.scenario_manager_factory)

                simulation_results += [runner.run_scenarios(
                    scenarios=[scenario for scenario in manager.scenarios.keys() if scenario in scenarios],
                    agents=agents, agent_states=agent_states, agent_properties=agent_properties,
                    agent_property_types=agent_property_types, progress_bar=progress_bar,
                    scenario_manager=manager.name,
                    abm_results_dict=abm_results_dict,
                    return_format=return_format
                )]

            # Handle SD sceanrios
            elif manager.name in scenario_managers and manager.type == "sd" and len(equations) > 0:
                consumed_scenario_managers += [manager.name]
                runner = SdRunner(self.scenario_manager_factory)

                consumed_scenarios += [scenario for scenario in manager.scenarios.keys() if scenario in scenarios]
                simulation_results += [runner.run_scenarios(
                    scenarios=[scenario for scenario in manager.scenarios.keys() if scenario in scenarios],
                    equations=equations,#should check for valid equations here
                    scenario_manager=manager.name,
                    sd_results_dict=sd_results_dict,
                    return_format=return_format,
                    backend=backend,
                    settings=(settings or {}).get(manager.name)
                )]

        ## Check whether one or many scenarios / scenario managers were not simulated. This means, they were not defined!
        ## Finding the most similar scenarios (managers) for giving hints: "Did you maybe mean one of xyz, abc,..."?
        for scenario_m in scenario_managers:
            if scenario_m not in consumed_scenario_managers:
                _report_not_found("Scenario manager \"{}\" not found".format(scenario_m),
                                  scenario_m, self.scenario_manager_factory.scenario_managers)

        for scenario in scenarios:
            if scenario not in consumed_scenarios:
                _report_not_found("Scenario \"{}\" not found in any scenario manager".format(scenario), scenario,
                                  self.scenario_manager_factory.get_scenarios(scenario_managers=scenario_managers))

        if len(simulation_results) == 0:
            log("[WARN] No output data produced. Hopefully this was your intention.")
            return None

        # Concatenate DataFrames
        if len(simulation_results) > 1:
            if return_format=="df":
                df = simulation_results.pop(0)
                for tmp_df in simulation_results:
                    df = df.join(tmp_df)
            else:
                # this works because in this case the entire data structure is copied a number of times
                df = simulation_results.pop(0)
                if return_format=="json":
                    df = json.dumps(df,indent=2)

        elif len(simulation_results) == 1:
            df = simulation_results[0]
            if return_format=="json":
                df = json.dumps(df,indent=2)

        if len(df) == 0:
            log("[ERROR] No output data produced.")
            return None

        # series_names renames DataFrame columns; the dict and JSON formats keep their names
        if isinstance(df, pd.DataFrame):
            df = df.rename(columns=series_names)


        return df


    def plot_scenarios(self, scenarios, scenario_managers, agents=None, agent_states=None, agent_properties=None,
                       agent_property_types=None, equations=None,
                       kind=None,
                       alpha=None, stacked=None,
                       freq="D", start_date="", title="", visualize_from_period=0, visualize_to_period=0, x_label="",
                       y_label="",
                       series_names=None,
                       progress_bar=False,
                       return_df=False,
                       format="plot",
                       backend=None,
                       matplotlib_rc_settings=None
                      ):

        """Plot scenarios for SD, ABM and hybrid models.

        Args:
            scenarios: List
                Names of scenarios to plot.
            scenario_managers: List
                Names of scenario managers to plot.
            agents: List.
                List of agents to plot (Agent based modeling).
            agent_states: List:
                List of agent states to plot, REQUIRES "AGENTS" param
            agent_properties: List.
                List of agent properties to plot, REQUIRES "AGENTS" param
            agent_property_types: List.
                List of agent property types to plot, REQUIRES "AGENTS" param
            equations: List.
                Names of equations to plot (System Dynamics, SD).
            kind: String.
                Type of graph to plot ("line" or "area").
            alpha: Float.
                Transparency 0 < x <= 1.
            stacked: Boolean
                If trues, use stacked charts (only relevant for kind="bar").
            freq: String.
                Frequency of time series. Uses the pandas offset aliases.
            start_date: String.
                Start date for time series.
            title: String.
                Title of plot
            visualize_from_period: Integer
                Visualize from specific period onwards.
            visualize_to_period: Integer
                Visualize until a specific period.
            x_label: String.
                Label for x axis.
            y_label: String.
                Label for y axis.
            series_names: Dict.
                Names of series to rename to, using the following format {<equation_name> : <rename_to>}.
            progress_bar: Boolean.
                Set True if you want to show a progress bar (useful for ABM simulations).
            return_df: Boolean.
                Set True if you want to receive a dataFrame instead of the plot
            format: string
                Can be either plot (default), axes (matplotlib axes object) or df (pandas dataframe)
            matplotlib_rc_settings: Dict (Default None).
                matplotlib settings for this one plot, laid over the central plotting
                configuration rather than replacing it. The central configuration - set
                through the `configuration` argument of the constructor - is left alone,
                so the next plot is styled centrally again.
            backend: String (Default=None).
                Execution backend: 'python' or 'rust'. Only applies to SD scenarios.
                None uses the instance's ``default_backend``, as run_scenarios() does.

        Returns:
            Dataframe with simulation results if return_df=True.
         """
        agents = [] if agents is None else agents
        agent_states = [] if agent_states is None else agent_states
        agent_properties = [] if agent_properties is None else agent_properties
        agent_property_types = [] if agent_property_types is None else agent_property_types
        equations = [] if equations is None else equations

        # A dict of its own, because `run_scenarios` writes the renaming rule into
        # whatever it is handed and the visualizer below reads it back out. Sharing one
        # dict across calls is what used to carry a rule from an earlier call into a
        # later one; sharing none at all would lose the rule between these two lines.
        series_names = series_names if series_names is not None else {}

        df = self.run_scenarios(scenarios=scenarios,
                                  scenario_managers=scenario_managers,
                                  agents=agents,
                                  agent_states=agent_states,
                                  agent_properties=agent_properties,
                                  agent_property_types=agent_property_types,
                                  equations=equations,
                                  series_names=series_names,
                                  progress_bar=progress_bar,
                                  backend=backend
                                 )

        # run_scenarios() returns None when it produced no rows - a scenario that
        # does not exist, or an ABM whose agents never reached the state asked
        # for. Handing that to the visualizer raised
        # `'NoneType' object has no attribute 'columns'`, which put a traceback on
        # the page where the reason had already been logged one line earlier.
        if df is None:
            log("[ERROR] plot_scenarios: nothing to plot, see the errors above")
            return None

        return self.visualizer.plot(df=df,
                                    return_df=return_df,
                                    format=format,
                                    visualize_from_period=visualize_from_period,
                                    visualize_to_period=visualize_to_period,
                                    stacked=stacked,
                                    kind=kind,
                                    title=title,
                                    alpha=alpha,
                                    x_label=x_label,
                                    y_label=y_label,
                                    start_date=start_date,
                                    freq=freq,
                                    series_names=series_names,
                                    matplotlib_rc_settings=matplotlib_rc_settings
                                    )


    def plot_lookup(self, scenarios, scenario_managers, lookup_names, return_df=False, visualize_from_period=0,
                    visualize_to_period=0, stacked=None, title="", alpha=None, x_label="", y_label="", start_date="",
                    freq="D", series_names=None, kind=None, format="plot",
                    matplotlib_rc_settings=None):
        """Plot lookup functions.

        If they come with  very different indices, do not be surprised that the plot looks weird as I greedily try to plot everything

        Args:
            scenarios: List.
                names of scenarios to plot.
            scenario_managers: List.
                Names of scenario managers to plot.
            lookup_names: List.
                List of lookups to plot.
            kind: String.
                Type of graph to plot ("line" or "area").
            alpha: Float (0 < x <=1).
                Set transparency of plot.
            stacked: Boolean.
                If True, use stacked (only with kind="bar").
            freq: String.
                Frequency of time series.  Uses the pandas offset aliases.
            start_date: String.
                Start date for time series (e.g. 1/11/2017)
            title: String.
                Title of plot.
            visualize_from_period: Integer.
                Visualize from specific period onwards.
            visualize_to_period: Integer.
                Visualize until a specific period.
            x_label: String
                Label for x axis.
            y_label: String
                Label for y axis.
            series_names: Dict.
                Names of series to rename to, using a dict: {equation_name : rename_to}
            return_df: Boolean.
                Set to True if you want to receive a dataFrame instead of the plot. Equivalent to
                format="df", which it overrides when set.
            format: String (Default "plot").
                What to return: "plot" draws the diagram and returns nothing, "axes" returns the
                matplotlib Axes, "df" returns the underlying dataframe. Same values as
                plot_scenarios() and Element.plot().
            matplotlib_rc_settings: Dict (Default None).
                matplotlib settings for this one plot, laid over the central plotting
                configuration rather than replacing it.

        Returns:
            Nothing for format="plot", the matplotlib Axes for format="axes", or a Pandas dataframe
            for format="df" (or return_df=True).

        Note:
            format="plot" relies on the notebook displaying the figure as a side effect, which only
            Jupyter's inline backend does. In marimo, and in a plain script, use format="axes".
        """

        from .util import lookup_data
        if not kind: kind = self.config.configuration["kind"]
        if not alpha: alpha = self.config.configuration["alpha"]
        if not stacked: stacked = self.config.configuration["stacked"]

        scenarios = _as_list(scenarios)
        scenario_managers = _as_list(scenario_managers)
        lookup_names = _as_list(lookup_names)

        managers = [manager for name, manager in self.scenario_manager_factory.scenario_managers.items() if
                    name in scenario_managers]
        models = []

        dfs = []
        for scenario in scenarios:
            for manager in managers:
                if scenario in manager.scenarios.keys():
                    models += [manager.scenarios[scenario].model]
                    df = lookup_data(manager.scenarios[scenario].model, lookup_names,
                                     points=manager.scenarios[scenario].points)
                    columns = {}
                    for column in df.columns:
                        columns[column] = manager.name + "_" + scenario + "_" + column

                    df.rename(columns=columns, inplace=True)

                    dfs += [df]

        if len(dfs) > 1:
            df = dfs.pop(0)
            for elem in dfs:
                df = df.combine_first(elem)

        else:
            df = dfs.pop(0)

        df = df.fillna(0)

        return self.visualizer.plot(df=df,
                                    return_df=return_df,
                                    format=format,
                                    visualize_from_period=visualize_from_period,
                                    visualize_to_period= min(visualize_to_period,len(df)),
                                    stacked=stacked,
                                    kind=kind,
                                    title=title,
                                    alpha=alpha,
                                    x_label=x_label,
                                    y_label=y_label,
                                    start_date=start_date,
                                    freq=freq,
                                    series_names=series_names,
                                    matplotlib_rc_settings=matplotlib_rc_settings)

    def destroy(self):
        """ Destroy the BPTK object without stopping the Python Kernel.

        Kills all the file monitors. A script does not need this to end - the
        monitors are daemon threads and do not hold the interpreter open - but a
        long-lived kernel does, to stop watching files it no longer cares about.
        """
        log("[INFO] BPTK API: Got destroy signal. Stopping all threads that are running in background")
        self.scenario_manager_factory.destroy()

    def reset_scenario(self, scenario_manager, scenario):
        """Reset a scenario

        Reload a scenario from its file. All scenarios for the relevant file are reloaded. NOTE: If the scenario wasn't defined via a file, this removes the scenario from the scenario manager.

        Args:
            scenario_manager: String.
                Name of scenario manager
            scenario: String.
                Name of the scenario that should be reset.
        """
        self.scenario_manager_factory.reset_scenario(scenario_manager=scenario_manager, scenario=scenario)

    def reset_all_scenarios(self):
        """Reload all scenarios

        Reload all scenarios from the scenario definition files. If scenarios where not created via a scenario definition file but dynamically, these are lost and must be reconfigured.
        """
        return self.scenario_manager_factory.reset_all_scenarios()

    def list_scenarios(self, scenario_managers=None, scenario_manager_type=""):
        """ List scenarios for selected scenario managers.

        List all scenarios or scenarios from selected scenario managers

        Args:
            scenario_managers: List.
                The list of scenario managers whose scenarios you want to list. Default is an empty list.
            scenario_manager_type: String.
                The type of scenario manager you want to list your scenarios for ("abm"|"sd"|""), default is an empty string, which returns scenario managers of both types.
        """
        scenario_managers = [] if scenario_managers is None else scenario_managers
        managers = self.scenario_manager_factory. \
            get_scenario_managers(
            scenario_managers_to_filter=scenario_managers,
            scenario_manager_type=scenario_manager_type
        )
        for key, manager in managers.items():
            print("")
            print("*** {} ***".format(key))
            for name in manager.get_scenario_names():
                print("\t {}".format(name))

    def get_scenario(self, scenario_manager, scenario):
        """Get a scenario object from a scenario manager

        Args:
            scenario_manager: String.
                Name of the scenario manager
            scenario: String.
                Name of the scenario.

        Returns:
            For a System Dynamics model - SD DSL or XMILE - a SimulationScenario object, which holds the model. For an agent-based or hybrid model, the model itself.
        """
        return self.scenario_manager_factory.get_scenario(scenario_manager, scenario)

    def get_scenario_names(self, scenario_managers=None, format="list", path=None):
        """Returns a concatenated list of all the scenario names from a list of scenario managers

        Args:
            scenario_managers: List.
                List of scenario manager names. Default is an empty list.

            format: String.
                Either "list" (=Default) or "dict"

        Returns:
            List of scenario names or a dictionary.
        """
        scenario_managers = [] if scenario_managers is None else scenario_managers

        if format=="list":
            scenarios = []
            managers = self.scenario_manager_factory.get_scenario_managers(path=path, scenario_managers_to_filter=scenario_managers)
            for manager in managers.values():
                scenarios.extend(manager.get_scenario_names())
            return scenarios

        if format=="dict":
            scenarios={}
            managers = self.scenario_manager_factory.get_scenario_managers(path=path, scenario_managers_to_filter=scenario_managers)
            for manager in managers.values():
                scenarios[manager.name]=manager.get_scenario_names()
            return scenarios

        return []

    def get_scenarios(self, scenario_managers=None, scenarios=None, scenario_manager_type=""):
        """Get a dictionary of scenario objects.

        The keys of the dictionary are the scenario names, unless more than one scenario manager is passed, in which case the name of the scenario manager is used to prefixes the scenario name (i.e. <scenario_manager>_<scenario>).

        Args:
            scenario_managers: List.
                List of scenario managers to get the scenarios from.
            scenarios: List.
                Names of the scenarios to get.
            scenario_manager_type: String.
                Type of the scenario manager, ("sd"|"abm"|""). Default is "".

        Returns:
                Dictionary of scenario objects.
        """
        scenario_managers = [] if scenario_managers is None else scenario_managers
        scenarios = [] if scenarios is None else scenarios

        return self.scenario_manager_factory.get_scenarios(
            scenario_managers=scenario_managers,
            scenarios=scenarios,
            scenario_manager_type=scenario_manager_type
        )

    def list_equations(self, scenario_managers=None, scenarios=None):
        """  Prints all available equations for the given scenario manager(s) and scenario(s)

        Args:
            scenario_managers: List.
                List of scenario managers to pull the scenarios' equations for. If empty, list for all scenario managers (default)
            scenarios: List.
                List of scenarios to pull the equations for. If empty, list for all scenarios of the given scenario managers(s) (default)

        Returns:
            This method prints the equation(s) and doesn't return anything.
        """
        scenario_managers = [] if scenario_managers is None else scenario_managers
        scenarios = [] if scenarios is None else scenarios

        result = {}

        if scenario_managers == []:
            result = {k: v for k, v in self.scenario_manager_factory.scenario_managers.items() if v.type == "sd"}
        else:
            for scenario_manager, manager in self.scenario_manager_factory.scenario_managers.items():
                if scenario_manager in scenario_managers:
                    result[scenario_manager] = manager

        print("Available Equations:\n")

        for key, scenariomanager in result.items():
            print("Scenario Manager: {}".format(key))
            if (scenarios == []):
                searched_scenarios = list(scenariomanager.scenarios.keys())
            else:
                searched_scenarios = scenarios

            for _ , scenario in scenariomanager.scenarios.items():

                if scenario.name in searched_scenarios:
                    print("Scenario: {}".format(scenario.name))
                    print("" + "-" * len(key))

                    # One loop per kind, all at the same level. The converter and
                    # constant loops used to sit *inside* the flow loop, so a model with
                    # two flows printed its converters and constants twice.
                    for equation in sorted(scenario.model.stocks):
                        print("\tstock: \t\t\t{}".format(equation))
                    for equation in sorted(scenario.model.flows):
                        print("\tflow: \t\t\t{}".format(equation))
                    for equation in sorted(scenario.model.converters):
                        print("\tconverter: \t\t{}".format(equation))
                    for equation in sorted(scenario.model.constants):
                        print("\tconstant: \t\t{}".format(equation))
                    print(" ")

    def register_model(self, model, scenario_manager=None, scenario=None):
        """Registers the given model with bptk.

        Automatically creates both a scenario manager and an initial scenario. If no scenario manager or scenario is passed, a scenario manager is created whose name is "sm<Model.name>" along with a scenario named "base". Internally, this method calls register_scenario_manager and then register_scenarios.

        Args:
            model: Model.
                The model that is registered, of type bptk.Model.
            scenario_manager: String.
                The name of the scenario manager
            scenario: Dict.
                A scenario in the dictionary format (see the examples in the InDepth section)
        """
        import os
        # Check whether model is a string and looks like a path
        if type(model) is str and os.path.isfile(model):
            tmp_dir="tmp"
            import os
            if not os.path.isdir(tmp_dir): os.mkdir(tmp_dir)

            if not scenario_manager:
                log("[ERROR] Please define a name for the new scenario manager. The command should look like this: bptk.register_model(\"{}\",\"The Name\")".format(model))
                return

            self.register_scenario_manager({scenario_manager: {"model": "{}/{}".format(tmp_dir, scenario_manager),"source": model}})
            scenario = scenario if scenario is not None else {"base": {}}
            self.register_scenarios(scenario, scenario_manager)

            print("Successfully registered a new scenario manager {} with a scenario \"base\". To add new scenarios, use \"bptk.add_scenario\"".format(scenario_manager))
        else:
            scenario_manager = scenario_manager if scenario_manager is not None else "sm{}".format(model.name.capitalize())
            scenario = scenario if scenario is not None else {"base": {}}
            self.register_scenario_manager({scenario_manager: {"model": model}})
            self.register_scenarios(scenario, scenario_manager)

    def register_scenario_manager(self, scenario_manager):
        """Manually register a scenario manager.

        Register a manually defined Scenario manager using the common dictionary notation. Keep in mind that it HAS TO contain a reference to a live model instance.

        This creates a scenario manager, it does not replace one. A name that is already
        registered is left exactly as it is: the model and any scenarios passed in are
        ignored and an error is logged. To add scenarios to an existing manager, use
        register_scenarios(); to discard everything and register from scratch, call
        reset_all_scenarios() first.

        Args:
            scenario_manager: Dict.
                Dictionary notation as used in the scenarios definitions. The scenario manager definition does not necessarily need to contain scenarios, but it can.

        """

        # TODO refactoring - much of this code should be part of scenario_manager_factory
        for scenario_manager_name, values in scenario_manager.items():
            if scenario_manager_name in self.scenario_manager_factory.scenario_managers.keys():
                # Registering is a create, not an upsert. Doing half the call - dropping
                # the model but still merging the scenarios from the same dictionary -
                # left a freshly added scenario running against the model the caller had
                # just replaced, and logged "[INFO] Successfully registered" right after
                # saying the model was ignored. So do nothing at all, and name the two
                # methods that do what the caller was probably after.
                log(
                    "[ERROR] Scenario manager '{}' is already registered, so nothing was "
                    "changed - neither the model nor any scenarios passed in now. To add "
                    "scenarios to it, use bptk.register_scenarios(); to start over, call "
                    "bptk.reset_all_scenarios() first.".format(
                        scenario_manager_name
                    )
                )
                continue

            model = values["model"] if "model" in values.keys() and type(values["model"]) is not str else None
            model_file = values["model"] if "model" in values.keys() and type(values["model"]) is str else ""
            if "type" in values.keys() and values["type"]=="abm":
                manager = ScenarioManagerHybrid(
                    json_config=values,
                    name=scenario_manager_name,
                    model=model
                )
            else:
                manager = ScenarioManagerSd(
                    scenarios={},
                    model=model,
                    name=scenario_manager_name,
                    base_constants=values["base_constants"] if "base_constants" in values.keys() else {},
                    base_points=values["base_points"] if "base_points" in values.keys() else {},
                    source=values["source"] if "source" in values.keys() else "",
                    model_file=model_file
                )

            # Add scenario if any in the dictionary is found
            if "scenarios" in values.keys():
                manager.add_scenarios(scenario_dictionary=values["scenarios"])

            self.scenario_manager_factory.scenario_managers[scenario_manager_name] = manager

            log("[INFO] Successfully registered scenario manager {}".format(scenario_manager_name))

    def register_scenarios(self, scenarios, scenario_manager):
        """Register a new scenario with an existing scenario manage.

        Uses the usual dictionary format to configure the scenario.

        Args:
            scenarios: Dict.
                Dictionary containing the scenario settings.
            scenario_manager: String.
                Name of scenario manager to add the scenario to.

        """
        if scenario_manager in self.scenario_manager_factory.scenario_managers.keys():
            manager = self.scenario_manager_factory.scenario_managers[scenario_manager]

            manager.add_scenarios(scenario_dictionary=scenarios)

        else:
            log("[ERROR] Scenario manager not found. Did you register it?")


    def export_scenarios(
            self,
            scenario_manager,
            scenarios=None,
            equations=None,
            interactive_scenario=None,
            interactive_equations=None,
            interactive_settings=None,
            time_column_name="time",
            scenario_df_name="scenario",
            scenario_column_name="scenario",
            indicator_df_name="indicator",
            interactive_df_name="interactive",
            filename=None):
        """Export scenario data into a spreadsheet.

        Export data for the given scenarios in a structure that is amenable to analysis in BI tools. By default, the data is returned in a dictionary of dataframes. The first dataframe named scenario_df_name will contain all the data for all the scenarios, indexed by the scenario name. The second dataframe named interactive_df_name will contain all the data for the interactive scenarios. The interactive scenarios are generated by the export function according to the interactive settings. If you provide a filename, the data will not be returned in a dictionary but will be writen directly to an Excel (.xlsx) file. The data will be split into two tabs, one named <scenario_df_name> for the scenario data and one named <interactive_df_name> for the interactive data. Currently the export function only works for System Dynamics models (both XMILE and SD DSL).

        Args:
            scenario_manager: string.
                Name of the scenario manager
            scenarios: list, default None.
                List of scenarios to export
            equations: list, default None.
                List of equations to export. Required: without it the method raises ValueError.

        Returns:
            If passed a filename, then the data is exported to the file and nothing is returned. Else the method returns a dictionary of dataframes.
        """

        #TODO it might be better to find a new place for this, closer to the XMILE handling classes
        if not equations:
            raise ValueError("export_scenarios needs the equations to export")

        # if no scenarios are passed we export all scenarios
        if not scenarios:
            scenarios = self.get_scenario_names(scenario_managers=[scenario_manager])
        # create a new dataframe with a column for each equation/indicator, indexed by time and scenario
        scenario_dfs = []
        for scenario in scenarios:
            df = self.plot_scenarios(
                scenario_managers=[scenario_manager],
                scenarios=[scenario],
                equations=equations,
                return_df=True)
            df[scenario_column_name] = [scenario] * len(df.index)
            df[time_column_name] = df.index
            scenario_dfs += [df]
        scenarios_tab = pd.concat(scenario_dfs, ignore_index=True, sort=False)
        scenarios_tab.index.name = "id"

        # create a new dataframe with a column for each scenario, indexed by time and indicator
        indicator_dfs = []
        for scenario_no, scenario in enumerate(scenarios):
            scenario_dfs = []
            # loop through the equations
            for equation in equations:
                # add a column which will contain the name of the indicator
                df = self.plot_scenarios(
                    scenario_managers=[scenario_manager],
                    scenarios=[scenario],
                    equations=[equation],
                    return_df=True)
                df.rename(columns={equation: scenario}, inplace=True)
                if scenario_no == len(scenarios) - 1:
                    df["indicator"] = [equation] * len(df.index)
                    df[time_column_name] = df.index
                scenario_dfs += [df]

            # concatenate the indicators for the scenario (i.e. along axis 0)
            indicators_scenario_tab = pd.concat(scenario_dfs, axis=0, ignore_index=True, sort=False)
            # create a new column which will contain the time step

            indicator_dfs += [indicators_scenario_tab]

        # concatenate all the scenario columns (i.e. along axis 1)
        indicators_tab = pd.concat(indicator_dfs, axis=1, sort=False)
        indicators_tab.index.name = "id"

        # now generate the data for the interactive scenarios
        if interactive_scenario:
            # generate all combinations of the settings
            dimensions = [interactive_settings[key] for key in interactive_settings]
            settings = list(itertools.product(*tuple(itertools.starmap(np.arange, dimensions))))
            # each combination is a run of its own; the scenario stays as it is
            interactive_dfs = []
            for setting in settings:
                constants = {key: setting[setting_index] for setting_index, key in enumerate(interactive_settings)}
                df = self.run_scenarios(
                    scenario_managers=[scenario_manager],
                    scenarios=[interactive_scenario],
                    equations=interactive_equations,
                    settings={scenario_manager: {interactive_scenario: {"constants": constants}}}
                )
                # add columns for the settings
                for setting_index, key in enumerate(interactive_settings):
                    df[key] = [setting[setting_index]] * len(df.index)
                # explicitly set a time column
                df[time_column_name] = df.index
                interactive_dfs += [df]

            # concatenate the interactive scenarios
            interactive_tab = pd.concat(interactive_dfs, ignore_index=True, sort=False)
            interactive_tab.index.name = "id"
        else:
            interactive_tab = pd.DataFrame([])
        if filename:
            with pd.ExcelWriter(filename) as writer:
                scenarios_tab.to_excel(writer, sheet_name=scenario_df_name)
                indicators_tab.to_excel(writer, sheet_name=indicator_df_name)
                interactive_tab.to_excel(writer, sheet_name=interactive_df_name)
            return None
        else:
            return {scenario_df_name: scenarios_tab, indicator_df_name: indicators_tab,
                    interactive_df_name: interactive_tab}
