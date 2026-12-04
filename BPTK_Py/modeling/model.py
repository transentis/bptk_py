#                                                       /`-
# _                                  _   _             /####`-
# | |                                | | (_)           /########`-
# | |_ _ __ __ _ _ __  ___  ___ _ __ | |_ _ ___       /###########`-
# | __| '__/ _` | '_ \/ __|/ _ \ '_ \| __| / __|   ____ -###########/
# | |_| | | (_| | | | \__ \  __/ | | | |_| \__ \  |    | `-#######/
# \__|_|  \__,_|_| |_|___/\___|_| |_|\__|_|___/  |____|    `- # /
#
# Copyright (c) 2019-2026 transentis labs GmbH
# MIT License

import json
import numbers
import random
import threading
from contextlib import contextmanager

import numpy as np
from scipy.interpolate import interp1d

from ..util import floating_point as fp

# Which thread is already inside an evaluation. A cold evaluation deep into a run
# recurses once per timestep and can exhaust the stack; the outermost call answers that
# by computing forward instead, and the calls it makes itself must not each try the same.
# Module level rather than an attribute, so that nothing about a Model has to be copied
# or serialized for it, and thread-local because the schedulers evaluate in parallel.
#
# `_evaluation.pending` holds the equations this thread is computing right now, in call
# order. A request for one of them again, at the same time, is a loop that cannot finish,
# and the order is the loop's path. Thread-local and not a mark in the memo, because
# other threads read the same memo and would see another thread's work as a loop.
_evaluation = threading.local()

# Set while a user-defined function is running inside the Rust engine. Such a function may
# not evaluate the model: the engine is mid-step, and the Python evaluator it would reach
# is a second, independent one - it knows nothing of the constants or runspecs set on the
# loaded engine model, so the answer would be quietly computed from a different model.
_rust_callback = threading.local()

# The run context each model computes in on this thread, by the model's id. A run makes its
# context active for its duration (`Model.running`); while it is, the model reads its
# runspecs, memo, held draws, constants and tables from there. Per thread, so that two
# requests running the same model at once each see their own.
_active_contexts = threading.local()
# How many contexts are active, on all threads. While none is, the model's attributes are
# read without asking the thread-local - the case of every run that is not a scenario's.
_contexts_running = [0]


def _active_context(model):
    if not _contexts_running[0]:
        return None
    by_model = getattr(_active_contexts, "by_model", None)
    return by_model.get(id(model)) if by_model else None


from .agent import Agent
from .event import Event
from ..logger import log
from ..exceptions import CyclicDependencyError, rust_backend_error
from ..sddsl import Constant, Converter, Conveyor, Flow, Biflow, NaryOperator, Stock
from ..sddsl.operators import Operator
from ..sddsl.sddsl_builtins import division_by_zero_message, invalid_argument_message, nan_flow_message
from ..util.lookup_data import lookup_points


def load_rust_model(model, context=None):
    """Load `model` into a fresh Rust engine and return the engine's model.

    `context` is the `RunContext` of the run: its constants, tables and runspecs are set
    on the engine's model one by one, so the engine computes with them whatever the model
    itself holds. Without a context the model runs as it is.

    A table the model reads but does not hold - one only the scenario supplies - goes
    into the model's JSON, since the engine refuses to load a lookup of a table it does
    not know.

    Raises `RustBackendError` for every reason the engine cannot take the model - no
    engine installed, a model without serialization, specs it cannot run. A value that
    is no number, or a name the model does not have, does not get this far: the run
    context refuses it.
    """
    try:
        from BPTK_Py._rust_engine import RustSdEngine

        source = model.to_json()
        supplied = {name: {"points": points} for name, points in (context.points if context else {}).items()
                    if name not in model.points}
        if supplied:
            data = json.loads(source)
            data.setdefault("graphical_functions", {}).update(supplied)
            source = json.dumps(data)
        rust_model = RustSdEngine().load_model(source)
        model.register_rust_functions(rust_model)
    except (ValueError, AttributeError, ImportError) as error:
        raise rust_backend_error(error) from error

    if context is None:
        return rust_model

    set_rust_points(rust_model, context.points)
    try:
        for name, value in context.constants.items():
            rust_model.set_constant(name, float(value))
        rust_model.set_runspecs(*(float(spec) for spec in context.runspecs))
    except ValueError as error:
        raise rust_backend_error(error) from error

    return rust_model


def set_rust_points(rust_model, points):
    """Set every table of `points` on the engine's model `rust_model`.

    The engine takes a table as (x, y) tuples; settings that came through JSON carry
    lists. The points are numbers already: the run context refuses anything else before
    a value gets this far.
    """
    for name, table in points.items():
        pairs = [(float(x), float(y)) for x, y in table]
        try:
            rust_model.set_points(name, pairs)
        except ValueError as error:
            raise rust_backend_error(error) from error


def _leaf_list(leaves, quote):
    """Sub-element names for a message: all of a short list, the first five of a long one."""
    shown = ", ".join("{0}{1}{0}".format(quote, leaf) for leaf in leaves[:5])
    return shown if len(leaves) <= 5 else "{} and {} more".format(shown, len(leaves) - 5)


def rust_frame(raw):
    """The result of `RustSdModel.simulate()` as the frame the Python engine returns."""
    import pandas as pd

    df = pd.DataFrame({eq: {float(t): v for t, v in series.items()} for eq, series in raw.items()})
    df.index.name = "t"
    return df.sort_index()


class Model:
    """This is the main agent base / System dynamics / Hybrid model class

    It can run manually generated SD models, AB Models or define hybrid models.

    Args:
        name: String.
            Name of the model.
        scheduler: Scheduler.
            Scheduler object (e.g. simultaneousScheduler). This is configurable, so that you can add your own scheduling algorithms.
        data_collector: DataCollector
            Instance of DataCollector. This is configurable, so that you can add your own data collection algorithms.

    """

    # The default for a subclass that does not call Model.__init__
    _memo_filled = False
    # Counts the calls to reset_cache(), which every new equation makes. What is derived
    # from the model's structure - the order a non-negative stock serves its outflows in -
    # is worked out again once the count has moved.
    _structure_version = 0


    def __init__(self, starttime=0.0, stoptime=0.0, dt=1.0,name="", scheduler=None,data_collector=None):

        self._caching_on = False

        # for ABM models
        self.properties = {}
        self.agents = []
        self.next_agent_id=0
        self.name = name
        self.agent_type_map = {}
        self.data_collector = data_collector
        self.scheduler = scheduler
        self.events = []

        # Global Model variables (for SD as well as ABM)
        self.starttime = starttime*1.0
        self.stoptime = stoptime*1.0
        self.dt = dt*1.0
        self.scenario_manager = ""


        ## For Hybrid Models (SD and AB)
        self.memo = {}
        # Whether anything has been computed since the last reset_cache(). Setting an
        # equation resets the cache, so building an array of n cells reset it n times
        # over every equation of the model - quadratic in the model's size, with
        # nothing in the cache to clear.
        self._memo_filled = False
        self.equations = {}
        self.stocks = {}
        self.flows = {}
        self.biflows = {}
        self.converters = {}
        self.constants = {}
        self.points = {}
        self.functions = {}
        self.fn = {}
        self.equation_id = 0  # unique id used for internally generated functions
        # Elements whose builtin has been reported for an invalid argument; once is enough
        # per element until the cache is reset, or a run of many steps repeats one line.
        self.invalid_arguments_reported = set()
        # What the stocks' equations read, for the report of a NaN flow; None until asked
        self._stock_reads = None
        # Unseeded draws held for their sample, by call, cell and the time the sample began
        self._held_draws = {}

        # This is a placeholder. You may define SD model equations in your own 'instantiate_model' method and use them to generate hybrid models
        self.equations = {}

        self.agent_factories = {}

    @property
    def model(self):
        return self

    # The runspecs, the memo and the held draws belong to the run. While a run context is
    # active they are the context's; otherwise the model's own, which hold its defaults.
    # Generated code reads them as `model.dt`, `model.memo` and so on, so they stay
    # attributes to it.

    @property
    def starttime(self):
        if _contexts_running[0]:
            context = _active_context(self)
            if context is not None:
                return context.starttime
        return self._starttime

    @starttime.setter
    def starttime(self, value):
        self._starttime = value

    @property
    def stoptime(self):
        if _contexts_running[0]:
            context = _active_context(self)
            if context is not None:
                return context.stoptime
        return self._stoptime

    @stoptime.setter
    def stoptime(self, value):
        self._stoptime = value

    @property
    def dt(self):
        if _contexts_running[0]:
            context = _active_context(self)
            if context is not None:
                return context.dt
        return self._dt

    @dt.setter
    def dt(self, value):
        self._dt = value

    @property
    def memo(self):
        if _contexts_running[0]:
            context = _active_context(self)
            if context is not None:
                return context.memo
        return self._memo

    @memo.setter
    def memo(self, value):
        self._memo = value

    @property
    def _held_draws(self):
        context = _active_context(self)
        return self._own_held_draws if context is None else context.held_draws

    @_held_draws.setter
    def _held_draws(self, value):
        self._own_held_draws = value

    @contextmanager
    def running(self, context):
        """Compute in `context` for the duration of the block, on this thread.

        The model is read, never written to: what the run overrides, and what it computes,
        stays in the context and is gone with it.
        """
        by_model = getattr(_active_contexts, "by_model", None)
        if by_model is None:
            by_model = _active_contexts.by_model = {}
        previous = by_model.get(id(self))
        by_model[id(self)] = context
        _contexts_running[0] += 1
        try:
            yield context
        finally:
            _contexts_running[0] -= 1
            if previous is None:
                del by_model[id(self)]
            else:
                by_model[id(self)] = previous

    def set_scenario_manager(self, scenario_manager):
        """Set the name of the scenario manager that is handling this model. Used by bptk during scenario registration.
        
        Args:
            scenario_manager: String.
                Name of the scenario manager.
        """

        if not type(scenario_manager) == str:
            raise ValueError("Scenario manager name needs to be of type String")

        self.scenario_manager = scenario_manager

    def register_agent_factory(self, agent_type, agent_factory):
        """Register an agent factory.
        
        Agent factories are used at run-time to populate the model with agents. This method is used to register an agent factory, which is typically just a lambda function which returns an agent.
        
        Args:
            agent_type: String.
                Type of agent to register
            agent_factory: Function.
                Function that returns an agent given an id and the model. Typically a lambda, but not limited to that. Input: agent_id, model -> Output: Agent of agent_type
        """
        log("[INFO] Registering agent factory for {}".format(agent_type))

        if type(agent_type) not in [str]:
            raise ValueError("agent_type param is not String but {}".format(type(agent_type)))


        self.agent_factories[agent_type] = agent_factory
        self.agent_type_map[agent_type] = []


    def to_json(self) -> str:
        """Serialize this SD model to the JSON format used by the Rust engine.

        Returns a JSON string that can be loaded by ``RustSdEngine.load_model()``.

        Arrayed elements are supported: every sub-element becomes an entity of its own,
        named with brackets (``headcount[junior]``, ``allocation[0][1]``), the parent is
        skipped because it holds no equation, and the aggregations become ``arr_*``
        calls. ``dot`` is expanded into a sum of products.

        A user-defined function becomes a node carrying its name, which the engine
        answers by calling back into Python; the callable itself is never serialized.

        Raises ``ValueError`` if the model uses a feature the Rust engine cannot
        express, such as a user-defined function registered with ``elementwise=False``,
        which is handed a whole array and answers once.
        """
        from ..sddsl.json_serializer import model_to_json
        return model_to_json(self)

    def register_rust_functions(self, rust_model):
        """Hand a loaded Rust model the callables for the functions it calls.

        The loaded model is asked what it needs rather than being told what the
        serializer emitted: the names live in the JSON, so a model that was never
        serialized here - one loaded from a file - is handled the same way.

        The model is bound to each callable before it crosses over, so the engine holds
        something it can call with a time and numbers and knows nothing about BPTK.
        """
        needed = rust_model.required_functions()
        for name in needed:
            fn = self.fn.get(name)
            if fn is None:
                raise ValueError(
                    "The model calls a function named '{}', but nothing is registered "
                    "for it. Register it with Model.function().".format(name))
            rust_model.register_function(name, self._bind_for_engine(fn))

        if needed:
            # Said out loud because it is not what was asked for: the run is on the Rust
            # engine, but these nodes are evaluated in Python, once per node and timestep.
            # Nothing is wrong - the results are the same - so this warns and does not
            # stop anything.
            log("[WARN] This model calls {} user-defined Python function(s) ({}). Those "
                "nodes are evaluated in Python while the rest of the model runs on the "
                "Rust engine.".format(len(needed), ", ".join(sorted(needed))))

    def _bind_for_engine(self, fn):
        """Bind this model into `fn` and mark the model while the engine runs it.

        The engine calls what it is given with the time and the argument values; the
        model is bound here so that nothing of BPTK crosses over. The mark is what makes
        an evaluation from inside such a function fail loudly instead of quietly
        answering from a second model - see `memoize`.
        """
        model = self

        def call(t, *args):
            _rust_callback.active = True
            try:
                return fn(model, t, *args)
            finally:
                _rust_callback.active = False

        return call

    def simulate(self, equations: list, backend: str = "python"):
        """Run simulation and return results as a Pandas DataFrame.

        Args:
            equations: List of equation names to include in results.
            backend: ``"python"`` (default) or ``"rust"``.

        Returns:
            Pandas DataFrame with time as index (named ``"t"``) and equations as columns.

        Raises:
            KeyError: if an equation is not part of the model, on either backend.
            RustBackendError: if ``backend="rust"`` was asked for and this model cannot
                run on the engine. It is not computed on the Python engine instead -
                that would look exactly like a run that had used the engine.
        """
        unknown = [equation for equation in equations if equation not in self.equations]
        if unknown:
            from ..util.didyoumean import didyoumean
            nearest = didyoumean(unknown[0], list(self.equations.keys()), 3)
            raise KeyError("The model '{}' has no equation '{}'.{}".format(
                self.name, unknown[0],
                " Did you maybe mean one of '{}'?".format("', '".join(nearest)) if nearest else ""))

        for equation in equations:
            leaves = self._arrayed_leaves(equation)
            if leaves is not None:
                raise KeyError("'{}' is an array and has no values of its own. Did you maybe "
                               "mean one of {}?".format(equation, _leaf_list(leaves, "'")))

        if backend == "rust":
            return self._simulate_rust(equations)
        else:
            return self._simulate_python(equations)

    def _simulate_rust(self, equations: list):
        rust_model = load_rust_model(self)
        try:
            return rust_frame(rust_model.simulate(equations))
        except ValueError as error:
            raise rust_backend_error(error) from error

    def _simulate_python(self, equations: list):
        import pandas as pd
        from ..util import timerange

        self.reset_cache()
        results = {}
        for eq in equations:
            results[eq] = {}
            for t in timerange(self.starttime, self.stoptime + self.dt, self.dt):
                results[eq][t] = self.equation(eq, t)

        df = pd.DataFrame(results)
        df.index.name = "t"
        return df

    def reset(self):
        """Reset the model.
        Cleara out all agents, agent and event statistics and resets the cache of SD equations. Keeps the agent factories though, so you could directly reconfigure the model using the configure method.
        """
        self._remove_agents()

        self.reset_cache()

    def agent_ids(self, agent_type):
        """Get agent IDs.
        
        Retrieve agent IDs for all agents of type agent_type.

        Args:
            agent_type: String.
                Agent type to get IDs for
        
        Returns:
            List of IDs 
        """

        return self.agent_type_map[agent_type]

    def agent(self, agent_id):
        """Get an agent by ID.
        
        Retrieve an agent by its ID

        Args:
            agent_id: Integer.
                ID of agent that is to be retrieved.
        
        Returns:
            Agent object
        """
        for agent in self.agents:
            if agent.id==agent_id:
                return agent

        return None
    

    def create_agents(self, agent_spec):
        """Create agents according to the agent specification.
        
        The agent specification is a dictionary containing the agent name and properties. Internally, this method then uses the registered agent factories to actually create the agents.
        
        Args:
            agent_spec: Dict.
                Specification of an agent using a dictionary with format {"name":<agent name>, "count": <initial count>}
        """
        log("[INFO] Creating {} agents of type {}".format(agent_spec["count"], agent_spec["name"]))

        for _ in range(agent_spec["count"]):
            self.create_agent(agent_spec["name"], agent_spec.get("properties"))

    def create_agent(self, agent_type, agent_properties):
        """Create one agent of the given type and with the given properties.
        
        Internally this method then uses the registered agent factories to actually create an agent.

        Args:
            agent_type: String.
                Type of agent
            agent_properties: Dict.
                The properties to initialize the agent with.
        """

        class NotAnAgentException(Exception):
            pass

        agent = self.agent_factories[agent_type](self.next_agent_id, self, agent_properties)

        self.next_agent_id += 1

        if not isinstance(agent,Agent):
            raise NotAnAgentException("{} is not an instance of BPTK_Py.Agent. Please only use subclasses of Agent".format(agent))

        agent.initialize()
        self.agents.append(agent)
        self.agent_type_map[agent_type].append(agent.id)
        return agent

    def delete_agent(self,agent_id):
        self.delete_agents([agent_id])

    def delete_agents(self,agent_ids):
        temp_agents=[]
        agent_types=[]

        for agent in self.agents:
            if agent.id not in agent_ids:
                temp_agents.append(agent)
            else:
                agent_types.append(agent.agent_type)

        self.agents=temp_agents

        for agent_type in agent_types:
            self.agent_type_map[agent_type]=[]
            for agent in self.agents:
                if agent.agent_type == agent_type:
                    self.agent_type_map[agent_type].append(agent.id)
            
        
                    

    def set_property(self, name, property_spec):
        """Configure a property of the model itself, as opposed to the properties of individual agents.

        Properties set via this mechanism are stored internally in a dictionary of properties, the value of the property directly can be access directly as an object attribute, i.e. as self.<name of property>.

        A property set this way is not collected by the standard data collector and cannot be plotted directly - `collect_agent_statistics` sees the agents, not the model. Reading it back through `get_property`, or as an attribute, is what it is for.

        Args:
            name: String.
                Name of the property to set.
            property_spec: Dict.
                Specification of property: {"type":<type of property, free form string>,"value":<value of property>}. In principle the property can store any kind of value, the type is currently not evaluated by the framework.
        """
        self.properties[name] = property_spec

    def get_property(self, name):
        """
        Get a property of the model by name.
        
        The value of the model properties can also be accessed directly as a model attribute, i.e. as self.<name of property>

        Args:
            name: String.
                Name of property

        Returns:
            Dictionary for property
        """

        try:
            return_val = self.properties[name]
            return return_val
        except KeyError as e:
            return None

    def set_property_value(self, name, value):
        """Set the value of a model property by name.
        
        Model properties can also be set directly via the model attributes, i.e. as self.<nname of property>=<value of property>

        Args:
            name: String.
                Name of property.
            value: Any.
                Value of the property to set.
        """
        self.properties[name]["value"] = value

    def get_property_value(self, name):
        """
        Get a property of the model by name.
        
        The value of the model properties can also be accessed directly as a model attribute, i.e. as self.<name of property>

        Args:
            name: String.
                Name of property

        Returns:
            Value of the property.
        """

        return self.properties[name]["value"]

    # overriding getattr and setattr to ensure that properties in self.properties can be accessed as object attributes

    def __getattr__(self, name):
        if self.__dict__.get("properties") and name in self.__dict__.get("properties"):
            return self.get_property_value(name)
        else:
            if self.__dict__.get(name):
                return self.__dict__.get(name)
            else:
                raise AttributeError('{0}.{1} is invalid.'.format(self.__class__.__name__, name))


    def __setattr__(self, name, value):
        if self.__dict__.get("properties") and name in self.__dict__.get("properties"):
            self.set_property_value(name, value)

            # Lookup properties need to be added to the point dictionary also, for compatibility with SD models
            # this should be reworked once lookup handling is harmonized between sd and abm

            #TODO Harmonize lookup handling between sd and abm
            if self.properties[name]["type"] == "Lookup":
                self.points[name] = value

            # The value lives in self.properties only, as for an agent. A copy in
            # __dict__ would be found before __getattr__ and go stale on the next
            # set_property_value. A real attribute of the same name is still updated -
            # one in __dict__, or one of the class's properties, such as `dt`.
            if name not in self.__dict__ and not isinstance(getattr(type(self), name, None), property):
                return

        super().__setattr__(name, value)

    def run_specs(self, starttime, stoptime, dt):
        """Configure the runspecs of the model.

        Args:
            starttime: Integer.
                The starttime of the model.
            stoptime: Integer.
                The stoptime of the model.
            dt:
                The dt of the model.
        """

        log("[INFO] Setting starttime to {}, stoptime to {} and step to {}".format(starttime, stoptime, dt))
        self.starttime = starttime
        self.stoptime = stoptime
        self.dt = dt

    def run(self, show_progress_widget=False, collect_data=True):
        """Run the simulation.
        
        This esssentially just calls the run method of the models scheduler.
        
        Args:
            show_progress_widget: Boolean (Default=False).
                If True, shows a progress bar. Since 3.0.0 this is tqdm-backed and
                renders in the terminal, in marimo and in Jupyter alike.
            collect_data: Boolean (Default=True).
                If True, data is automatically collected in the models DataCollector, e.g. for plotting the model behaviour. If you are training the model e.g. using reinforcement learning, it might be useful to turn data collection of.

        """
        if show_progress_widget:
            from ..util import ProgressBar

            with ProgressBar(description='Running {}'.format(self.name)) as progress_widget:
                self.scheduler.run(self, progress_widget, collect_data)
        else:
            self.scheduler.run(self, None, collect_data)


    def run_step(self, step, show_progress_widget=False, collect_data=True):
        """Run a simulation step.
        
        This esssentially just calls the run method of the models scheduler.
        
        Args:
            step: Int.
                The step to run
            show_progress_widget: Boolean (Default=False).
                If True, shows a progress bar. Since 3.0.0 this is tqdm-backed and
                renders in the terminal, in marimo and in Jupyter alike.
            collect_data: Boolean (Default=True).
                If True, data is automatically collected in the models DataCollector, e.g. for plotting the model behaviour. If you are training the model e.g. using reinforcement learning, it might be useful to turn data collection of.

        """
        if show_progress_widget:
            from ..util import ProgressBar

            with ProgressBar(description='Running {}'.format(self.name)) as progress_widget:
                return self.scheduler.run_step(self, 0, step, progress_widget, collect_data)

        return self.scheduler.run_step(self, 0, step, None, collect_data)
        

    def begin_round(self, time, sim_round, step):
         """Called at the beginning of a simulation round.

        Should be called by the Scheduler at the beginning of each round, before the agents act methods are called. Add any logic here that is needed to update dynamic properties.

        Args:
            time: Integer.
                The current timestep of the simulation, i.e.(round+step*dt)
            sim_round: Integer
                The current round of the simulation.
            step:  Integer.
                The step number of round
        """

    def end_round(self, time, sim_round, step):
         """Called at end of a simulation round.

        Should be called by the Scheduler at the end of each round, before the agents act methods are called. Add any logic here that is needed to update dynamic properties.
        
        Args:
            time: Integer.
                The current timestep of the simulation, i.e.(round+step*dt)
            sim_round: Integer
                The current round of the simulation.
            step:  Integer.
                The step number of round

        """
    def begin_episode(self, episode_no):
        """Called at beginning of an episode.

        When running a simulation repeatedly in episodes (e.g. because you are training the model using reinforcement learning), this method is called by the framework to allow tidy up at the beginning of an episode, e.g. a "soft" reset of the simulation.
        
        The default implementation calls begin_episode on each agent.
        
        Args:
            episode_no: Integer.
                The number of the episode
        """

        for agent in self.agents:
            agent.begin_episode(episode_no)

    def end_episode(self, episode_no):
        """Called at the end of an episode.

        When running a simulation repeatedly in episodes, this method is called by the framework to allow tidy up at the end of an episode.
        
        The default implementation calls end_episode on each agent.

        Args:
            episode_no: Integer.
                The number of the episode
        """

        for agent in self.agents:
            agent.end_episode(episode_no)

    def instantiate_model(self):
        """Set properties during model initialization.

        This method does nothing in the parent class and can be overriden in child classes. It is called by the frame directly after the model is instantiated.
        
        Implement this method in your model to perform any kind of initialization you may need. Typically you would register your agent factories hier and set up model properties.
        """

    def enqueue_event(self, event):
        """Called by the framework to enqueue events.
        
        In general you don't need to override this method or call it directly.

        Args:
            event: Event.
                Instance of the event.
        """

        if isinstance(event, Event):
            self.events.append(event)
        else:
            from BPTK_Py.exceptions import WrongTypeException
            raise WrongTypeException("{} is not an instance of BPTK_Py.Event".format(event))

    def next_agent(self, agent_type, state):
        """Get the next agent by type and state.

        Runs through the internal agent store and retrieves the first agent that matches in type and state.

        Args:
            agent_type: String.
                Agent type
            state: String.
                State the agent is in

        Returns:
            The first agent object that matches the criterian None otherwise.
        """

        for agent in self.agents:

            if agent.agent_type == agent_type and agent.state == state:
                return agent

        return None

    def random_agents(self, agent_type, num_agents):
        """Retrieve a number of random agents

        Args:
            agent_type: String.
                Type of agent to retrieve.
            num_agents:
                Number of agents of this type to retreive. 

        Returns:
            List of agent IDs. The number of IDs might be less then num_agents if fewer agents are available.
        """

        agent_map = self.agent_type_map[agent_type]

        num_agents_in_map = len(agent_map)

        actual_num_agents = min(num_agents, num_agents_in_map)

        agent_ids = []

        for _ in range(actual_num_agents):
            agent_ids.append(agent_map[Model.get_random_integer(0, num_agents_in_map - 1)])

        return agent_ids

    def random_events(self, agent_type, num_agents, event_factory):
        """Distribute events to a number of random agents

        Args:
            agent_type: String.
                Agent type that is to receive the event
            num_agents: Integer.
                Number of random agents that should receive the event
            event_factory: Function.
                The factory (typicalla a lambda function) that generates the desired event for a given target agent type. The function receives the agent_id as its parameter.
        """
        agent_ids = self.random_agents(agent_type, num_agents)

        for agent_id in agent_ids:
            self.enqueue_event(event_factory(agent_id))

    def broadcast_event(self, agent_type, event_factory):
        """
        Broadcast an event to all agents of a particular agent_type

        Args:
            agent_type: String.
                Agent type that is to receive the event
            event_factory: Function.
                The factory (typicalla a lambda function) that generates the desired event for a given target agent type. The function receives the agent_id as its parameter.
        """

        if not type(agent_type) == str:
            from BPTK_Py.exceptions import  WrongTypeException
            raise WrongTypeException("param {} for agent_type is not of type str".format(agent_type))

        for agent_id in self.agent_type_map[agent_type]:
            self.enqueue_event(event_factory(agent_id))

    def configure_properties(self,properties):
        """
        Called to configure model proerties using a dictionary. 
        Args:
            config: Dict.
                Dictionary containing the config: {"runspecs":<dictionary of runspecs>,"properties":<dictionary of properties>,"agents":<list of agent-specs>}.
        """
         
        for name, property in properties.items():
            self.set_property(name, property)

            #Lookup properties need to be added to the point dictionary also, for compatibilty with SD models

            if property["type"] == "Lookup":
                self.points[name] = property["value"]


    def configure_agents(self,config):
        """
        Called to configure agent proerties using a dictionary. This removes all agents first.1 
        Args:
            config: Dict.
                Dictionary containing the config: {"runspecs":<dictionary of runspecs>,"properties":<dictionary of properties>,"agents":<list of agent-specs>}.
        """

        self._remove_agents()

        for agent in config:
            self.create_agents(agent)

    def _remove_agents(self):
        for agent_type in self.agent_type_map:
            self.agent_type_map[agent_type] = []

        self.agents = []
        # With the agent list emptied, the id counter has to start over with it. Left
        # running, the next agent got id 10 while `agents` was a fresh list of ten, so
        # `model.agents[event.receiver_id]` in the scheduler raised IndexError. The events
        # still queued from the last run go too: they are addressed to the agents removed
        # here, and the first step of the next run would deliver them to whoever now
        # holds those ids - or to nobody, which raised the same IndexError.
        self.next_agent_id = 0
        self.events = []
        
         
    def configure(self, config):
        """
        Called to configure the model using a dictionary. This method is called by the framework if you instantiate models from scenario files. But you can also call the method directly.

        Args:
            config: Dict.
                Dictionary containing the config: {"runspecs":<dictionary of runspecs>,"properties":<dictionary of properties>,"agents":<list of agent-specs>}.
        """
        self.run_specs(config["runspecs"]["starttime"], config["runspecs"]["stoptime"], config["runspecs"]["dt"])

        properties = config["properties"]

        self.configure_properties(properties)

        agents = config["agents"]

        self.configure_agents(agents)

       

    def agent_count(self, agent_type):
        """Get count of agents of a given type.

        Args:
            agent_type: String.
                Agent type to get count for
        
        Returns:
            Integer. Number of agents (Integer)
        """
        return len(self.agent_type_map[agent_type])

    def agent_count_per_state(self, agent_type, state):
        """
        Get number of agents in a specific state
         
        Args:
            agent_type: String.
                Agent type to get count for
            state: String.
                The state of agents to get count for
        
        Returns:
            Integer.

        """
        agent_count = 0
        agent_ids = self.agent_type_map[agent_type]

        for agent_id in agent_ids:
            if self.agents[agent_id].state == state:
                agent_count += 1

        return agent_count

    def statistics(self):
        """Get statistics from DataCollector
        
        Returns: 
            The DataCollector used to collect the simulation statistics.
        """
        
        try:
            return self.data_collector.statistics()
        except AttributeError as e:
            log("[ERROR] Tried to obtain Agent statistics but no data Collector available!")


    @staticmethod
    def get_random_integer(min_value, max_value):
        """A random integer within bounds

        This method is useful for simulating random behaviour.

        Args:
            min_value: Integer.
                Min value for random integer
            max_value: Integer.
                max value for random integer
        
        Returns:
            Random integer.
        """
        return round(random.random() * (max_value - min_value) + min_value)


    def _lookup(self,x, points, kind="continuous"):
        """Define a lookup function.

        Function that interpolate between set of points. This is used by the SD DSL lookup function.

        Args:
            x: Value.
                x-value to find the y value for
            points: List.
                List of coordinates.
            kind: String (Default "continuous").
                XMILE's type of graphical function: "continuous" holds the end values
                outside the table, "extrapolate" goes on along the first and the last
                segment, "discrete" is a step function - the value of the next lower x.

        Returns: Float.
            Returns the value that has been looked up.
        """

        #This is used internally by SD DSL lookup function / the Lookup operator.

        points = self._lookup_table(points)

        if kind == "discrete":
            if x != x:
                return float("nan")
            below = [y for point_x, y in points if point_x <= x]
            return below[-1] if below else points[0][1]

        x_vals = np.array([x[0] for x in points])
        y_vals = np.array([x[1] for x in points])

        if kind == "extrapolate" and len(points) > 1 and not x_vals[0] <= x <= x_vals[-1]:
            (x0, y0), (x1, y1) = (points[0], points[1]) if x < x_vals[0] else (points[-2], points[-1])
            end_x, end_y = (x0, y0) if x < x_vals[0] else (x1, y1)
            return float(end_y + (x - end_x) * (y1 - y0) / (x1 - x0))

        if x <= x_vals[0]:
            return y_vals[0]

        if x >= x_vals[len(x_vals) - 1]:
            return y_vals[len(x_vals) - 1]

        f = interp1d(x_vals, y_vals)
        return float(f(x))

    def _lookup_table(self, points):
        # A table named in the model, or one written inline - in the order interpolation needs
        if type(points) is str:
            context = _active_context(self)
            if context is not None and points in context.points:
                return lookup_points(points, context.points[points])
            if points not in self.points:
                raise ValueError("Lookup of a table the model does not have: '{}'".format(points))
            return lookup_points(points, self.points[points])
        return lookup_points("inline", points)

    def plot_lookup(self,lookup_names,config=None,format="plot",matplotlib_rc_settings=None):
        """
        Plots lookup functions for the given list of lookup names

        Args:
            lookup_names: String or List.
                A name or list of names of lookup functions. The list can be passed as a Python list or a comma separated string.
            format: String (Default "plot").
                What to return: "plot" draws the diagram and returns nothing, "axes" returns the
                matplotlib Axes, "df" returns the underlying dataframe. Same values as
                bptk.plot_lookup() and Element.plot().
            matplotlib_rc_settings: Dict (Default None).
                matplotlib settings for this one plot, laid over the central plotting
                configuration rather than replacing it.

        Returns:
            Nothing for format="plot", the matplotlib Axes for format="axes", or a Pandas dataframe
            for format="df".

        Note:
            format="plot" relies on the notebook displaying the figure as a side effect, which only
            Jupyter's inline backend does. In marimo, and in a plain script, use format="axes".
        """
        from ..util import lookup_data
        from ..visualizations import visualizer

        if not config:
            from ..config import config

        lookup_names = lookup_names if type(lookup_names) is list else lookup_names.split(",")

        df = lookup_data(self, lookup_names)


        return visualizer(config).plot(df=df,
                                    return_df=False,
                                    format=format,
                                    visualize_from_period=0,
                                    visualize_to_period=0,
                                    # Left as None so visualizer.plot falls back to the
                                    # central plotting configuration - passing the module
                                    # defaults here bypassed it.
                                    stacked=None,
                                    kind=None,
                                    title=str(lookup_names).replace("[","").replace("]","").replace("\'",""),
                                    alpha=None,
                                    x_label="",
                                    y_label="",
                                    start_date="",
                                    freq="",
                                    series_names=None,
                                    matplotlib_rc_settings=matplotlib_rc_settings)





    ################################################################################################################################################
    ### System Dynamics (SD) / Hybrid Simulation handling. Use the following methods for Hybrid models: Agent based models that use SD equations  ##
    ################################################################################################################################################

    @property
    def equation_prefix(self):
        """An id that is unique within this model that can be used to generate unique equation names
        
        Returns: 
            Integer. An id that is unique within the model.
        """
        self.equation_id += 1
        return "bptk_"+str(self.equation_id)+"_"

    def equation(self,equation, t):
        # The same thing `evaluate_equation` does, deliberately kept as a second name:
        # this is what the Python engine calls, once per equation per timestep, and
        # it is the hottest path in the Python engine. Routing it through the other
        # method would buy tidiness with an extra call in that loop.
        return self.memoize(equation,t)

    def memoize(self, equation, arg):
        # Public despite the look of it: the term of every element calls
        # `model.memoize('name', t)` - see sddsl/element.py - so the name is part of the
        # contract with generated code and cannot move behind an underscore.

        if getattr(_rust_callback, "active", False):
            raise RuntimeError(
                "A user-defined function asked the model for the equation '{}' while the "
                "Rust engine was calling it. That is not supported: the engine is in the "
                "middle of a step, and the Python evaluator this would reach is a second "
                "model that knows nothing about the constants and runspecs the engine is "
                "running with, so the answer would come from somewhere else. A function "
                "that needs a model value takes it as an argument.".format(equation))

        context = _active_context(self)
        timed = None
        if context is None:
            dt, starttime, memo = self._dt, self._starttime, self._memo
        else:
            timed = context.timed_constants.get(equation)
            if timed is None:
                constant = context.constants.get(equation)
                if constant is not None:
                    return constant
            dt, starttime, memo = context.dt, context.starttime, context.memo

        normalized_arg = fp.normalize(arg, dt, starttime, max(fp.scale(starttime), fp.scale(dt)))

        if timed is not None:
            # Set by a session's steps: the value in effect at the time asked for - a delay
            # looking back gets the one of its own time. Before the first step that set it,
            # the constant is what the session began with.
            value = None
            for time, set_to in timed:
                if time > normalized_arg:
                    break
                value = set_to
            if value is None:
                value = context.constants.get(equation)
            if value is not None:
                return value
        try:
            mymemo = memo[equation]
        except KeyError:
            # In case the equation does not exist in memo
            mymemo = memo[equation] = {}
        if normalized_arg in mymemo:
            return mymemo[normalized_arg]

        key = (id(self), equation, normalized_arg)

        # Already inside an evaluation: this call is one link of the chain the outermost
        # one started, and it is that one which retries if the chain grows too long.
        if getattr(_evaluation, "active", False):
            pending = _evaluation.pending
            if key in pending:
                raise self._cyclic_dependency_error(pending, key)
            pending[key] = None
            try:
                result = self.equations[equation](normalized_arg)
            finally:
                pending.pop(key, None)
            mymemo[normalized_arg] = result
            if not self._memo_filled:
                self._memo_filled = True
            return result

        _evaluation.active = True
        _evaluation.pending = {key: None}
        try:
            result = self.equations[equation](normalized_arg)
        except RecursionError:
            _evaluation.pending = {}
            # A stock asks for the step before it, which asks for the step before that:
            # a cold evaluation at a late step is a chain as long as the run, and Python
            # runs out of stack at about 330 steps - counted in steps, so a fine `dt`
            # reaches it early in model time. Computing forward keeps every step shallow,
            # because each one finds its predecessor already here.
            result = self._evaluate_forward(equation, normalized_arg)
        finally:
            _evaluation.active = False
            _evaluation.pending = {}

        mymemo[normalized_arg] = result
        if not self._memo_filled:
            self._memo_filled = True
        return result

    def report_invalid_argument(self, builtin, t, reason, parameters, values):
        """Log that `builtin` was given arguments it does not accept, once per element.

        Called by the statistical builtins of the SD DSL, which return NaN in that case.
        The element is the one being evaluated. `[ERROR]` rather than `[WARN]`, because
        `log` prints an error without any setting, and a gap in a series that nobody is
        told about is the silence this report exists to end.
        """
        pending = getattr(_evaluation, "pending", None)
        element = next(reversed(pending))[1] if pending else "an equation"
        if element in self.invalid_arguments_reported:
            return
        self.invalid_arguments_reported.add(element)
        log(invalid_argument_message(builtin, element, t, reason, parameters, values))

    def report_division_by_zero(self, t):
        """Log a division by zero in the element being evaluated, once per element - as an
        invalid argument is, and in the same set, so an element is reported once."""
        pending = getattr(_evaluation, "pending", None)
        element = next(reversed(pending))[1] if pending else "an equation"
        if element in self.invalid_arguments_reported:
            return
        self.invalid_arguments_reported.add(element)
        log(division_by_zero_message(element, t))

    def report_nan_flow(self, flow, t):
        """Log that `flow` gave NaN, once per element and in the same set as an invalid
        argument: its stock is NaN from then on, and nobody would be told why. A flow that
        feeds no stock only computes a value, as a converter does, and is not reported."""
        if flow in self.invalid_arguments_reported or flow not in self._flows_into_stocks():
            return
        self.invalid_arguments_reported.add(flow)
        log(nan_flow_message(flow, t))

    def _flows_into_stocks(self):
        """The names the equations of the stocks read directly, found once per structure."""
        if self._stock_reads is None:
            from ..sddsl.element import Element
            from ..sddsl.operators import Operator

            def names(expression):
                if isinstance(expression, Element):
                    return {expression.name}
                if isinstance(expression, Operator):
                    return set().union(*(names(operand) for operand in expression.operands()))
                return set()
            self._stock_reads = set().union(*(names(stock.equation) for stock in self.stocks.values()))
        return self._stock_reads

    def _uniflow(self, flow, value, t):
        """A uniflow's value: never negative, but NaN stays NaN and is reported."""
        if value != value:
            self.report_nan_flow(flow, t)
            return value
        return max(0, value)

    def _biflow(self, flow, value, t):
        """A biflow's value, reported if it is NaN."""
        if value != value:
            self.report_nan_flow(flow, t)
        return value

    def _cyclic_dependency_error(self, pending, key):
        """The error for a loop that closes at `key`, worded as the Rust engine words it.

        The loop is the part of the pending record from the first request for `key` on.
        It is rotated to start where the Rust engine starts it - at the element that comes
        first in stocks, flows, biflows, converters, constants - so that both engines
        name the same loop the same way, whichever element the evaluation happened to
        begin with.
        """
        chain = list(pending)
        loop = [name for (_, name, _) in chain[chain.index(key):]]

        rank = {}
        for elements in (self.stocks, self.flows, self.biflows, self.converters, self.constants):
            for name in elements:
                rank.setdefault(name, len(rank))
        start = min(range(len(loop)), key=lambda i: (rank.get(loop[i], len(rank)), i))
        loop = loop[start:] + loop[:start]

        return CyclicDependencyError(
            "Cyclic dependency among non-stock entities: " + " → ".join(loop + loop[:1]))

    def _evaluate_forward(self, equation, target):
        """Evaluate `equation` from `starttime` up to `target`, keeping each step shallow.

        Whatever is in the memo already is kept: only the gaps are filled.
        """
        mymemo = self.memo[equation]
        precision = max(fp.scale(self.starttime), fp.scale(self.dt))
        t = self.starttime
        result = None

        try:
            while t <= target:
                if t in mymemo:
                    result = mymemo[t]
                else:
                    result = self.equations[equation](t)
                    mymemo[t] = result
                    if not self._memo_filled:
                        self._memo_filled = True
                t = fp.normalize(t + self.dt, self.dt, self.starttime, precision)
        except RecursionError:
            # Not the timestep chain then, but one evaluation that is itself too deep -
            # a long chain of elements referring to one another. Nothing here can help
            # with that, so say what happened instead of repeating the bare error.
            raise RecursionError(
                "'{}' cannot be evaluated at t={}: even computing from {} upwards, a "
                "single timestep goes deeper than Python's recursion limit. This is a "
                "chain of elements referring to one another rather than a long run - "
                "shorten it, or raise sys.setrecursionlimit().".format(
                    equation, target, self.starttime)
            ) from None

        return result

    def add_equation(self, equation, lambda_method):
        # Public for the same reason as `memoize`: compiled models and hand-written
        # hybrid models both call it.
        
        if equation in self.equations.keys():
            log("[WARN] Hybrid Model {}: Overwriting equation {} ".format(str(self.name), str(equation)))

        self.equations[equation] = lambda_method

        # Initialize memo for equation
        self.memo[equation] = {}

    def stock(self, name):
        """Create a System Dynamics stock

        Args:
            name: String.
                Name of the stock.

        Returns: 
            The stock object.
        """
        if name in self.stocks:
            return self.stocks[name]
        else:
            stock = Stock(self, name)
            self.stocks[name] = stock
            return stock

    def conveyor(self, name):
        """Create a System Dynamics conveyor: a stock that works like a conveyor belt.

        Args:
            name: String.
                Name of the conveyor.

        Returns:
            The conveyor object.
        """
        if name in self.stocks:
            existing = self.stocks[name]
            if not isinstance(existing, Conveyor):
                raise ValueError("'{}' is already a stock of the model, not a conveyor.".format(name))
            return existing
        conveyor = Conveyor(self, name)
        self.stocks[name] = conveyor
        return conveyor

    def function(self, name, fn, elementwise=True):
        """Create a user defined function for System Dynamics.

        Args:
            name:  String.
                Name of the function.
            fn: The callable, which receives the model and the current time followed by
                the arguments of the call site.
            elementwise: Boolean (Default=True).
                What an arrayed argument means. True calls the function once per index,
                so the result is an array of the same shape - the rule every operator
                follows. False hands the whole array over instead: a list for an unnamed
                array, a dict keyed by the labels for a named one, nested for a matrix,
                and the result is a single value.

        Returns: 
        A function which wraps the user defined function for use within System Dynamics.
        """

        # A second definition under the same name replaces the first, as a notebook cell
        # run again expects. Equations look the callable up by name when they are
        # evaluated, so they follow; what they computed with the old one is discarded.
        if name in self.fn:
            self.reset_cache()
        self.functions[name] = lambda *args: NaryOperator(name, *args, elementwise=elementwise)
        self.fn[name] = fn

        return self.functions[name]

    def biflow(self, name):
        """Create a System Dynamics biflow

        Args:
            name: String.
                Name of the biflow
        Returns: 
            A Biflow object
        """
        if name in self.biflows:
            return self.biflows[name]
        else:
            flow = Biflow(self, name)
            self.biflows[name] = flow
            return flow

    def flow(self, name):
        """Create a System Dynamics flow

        Args:
            name: String.
                Name of the flow
        Returns:
            A Flow object
        """
        if name in self.flows:
            return self.flows[name]
        else:
            flow = Flow(self, name)
            self.flows[name] = flow
            return flow

    def constant(self, name):
        """Create a System Dynamics constant

        Args:
            name: String.
                Name of the constant
        
        Returns: Constant.
            A Constant object
        """
        if name in self.constants:
            return self.constants[name]
        else:
            constant = Constant(self, name)
            self.constants[name] = constant
            return constant

    def converter(self, name):
        """Create a System Dynamics converter

        Args:
            name: String.
                Name of the converter

        Returns: 
            A Converter object
        """
        if name in self.converters:
            return self.converters[name]
        else:
            converter = Converter(self, name)
            self.converters[name] = converter
            return converter

    def evaluate_equation(self, name, t):
        """Evaluate an System Dynamics element's equation at timestep t.

        Args:
            name: String.
                Name of the equation.
            t: Float.
                Timestep to evaluate for
        
        Return: Float
            The value of the equation at time t.
        """
        return self.memoize(name,t)

    def _arrayed_leaves(self, name):
        """The names of the scalar sub-elements of the arrayed element `name`, in index
        order and depth-first for a matrix - or None if `name` is no arrayed element.

        An arrayed element holds no value beside its cells, so asking for it by its own
        name is answered with these names rather than with a column of zeros.
        """
        for elements in (self.stocks, self.flows, self.biflows, self.converters, self.constants):
            if name in elements:
                element = elements[name]
                break
        else:
            return None

        if not element.arrayed or element._elements.vector_size() == 0:
            return None

        leaves = []

        def walk(node):
            if node._elements.vector_size() == 0:
                leaves.append(node.name)
                return
            for key in node._elements.equations:
                walk(node._elements[key])

        walk(element)
        return leaves

    def _tables_read(self):
        """The names of every table a lookup of this model reads - whether the model holds
        it or not: a model may read a table only its scenario supplies."""
        names, seen = set(), set()

        def walk(node):
            if id(node) in seen or isinstance(node, (str, numbers.Number)) or node is None:
                return
            seen.add(id(node))
            if isinstance(node, (list, tuple)):
                for item in node:
                    walk(item)
            elif isinstance(node, Operator):
                points = getattr(node, "points", None)
                if isinstance(points, str):
                    names.add(points.strip('"'))
                for value in vars(node).values():
                    walk(value)

        for elements in (self.stocks, self.flows, self.biflows, self.converters, self.constants):
            for element in elements.values():
                for value in vars(element).values():
                    walk(value)
        return names

    def reset_cache(self):
        """Reset cache of all System Dynamics equations and of the ABM data collector
        """
        if self.data_collector:
            self.data_collector.reset()

        for agent in self.agents:
            agent.reset_cache()

        if self._memo_filled:
            for equation in self.memo:
                self.memo[equation] = {}
            self._memo_filled = False

        self.invalid_arguments_reported = set()
        self._stock_reads = None
        # Unseeded draws held for their sample are drawn afresh, as every other value is
        self._held_draws = {}
        self._structure_version += 1






