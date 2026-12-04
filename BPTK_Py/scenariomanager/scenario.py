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

### IMPORTS
from copy import deepcopy
###

###############################
## ClASS SIMULATION_SCENARIO ##
###############################


#TODO rename this to SdScenario to better reflect its nature.

class SimulationScenario():
    """
    This class stores the settings for each scenario for pure SD models (SD DSL and XMILE)

    Args:
        dictionary:
            Scenario dictionary from the source JSON file
        name:
            Name of the scenario
        model:
            Simulation_model object
        scenario_manager_name:
            Name of scenario manager

    """

    def __init__(self, dictionary, name, model, scenario_manager_name):
        

        # A copy, and the constants and points below are copies of their own: settings
        # applied to the scenario would otherwise change the caller's dict, and this one
        # is what a reload compares the scenario file against.
        self.dictionary = deepcopy(dictionary)
        self.scenario_manager = scenario_manager_name
        self.model = model

        # Rust backend stepping state. Populated by SdRunner._run_scenario_step_rust
        # on the first step of a Rust-backed session; cleared in bptk.end_session.
        self.rust_model = None
        self._rust_initial = None
        self._rust_initial_returned = False

        # The runspecs the scenario sets itself; the others are its model's
        self.runspecs = {}

        if "constants" in dictionary:
            # Overwrite base constants (if any)
            self.constants = deepcopy(dictionary["constants"])
        else:
            self.constants = {}

        if "points" in dictionary:
            self.points = deepcopy(dictionary["points"])
        else:
            self.points = {}

        self._apply_runspecs(dictionary)

        self.name = name
        self.result = None  # Stores the result of a simulation run

        self._refuse_stocks_among_constants()

    def _refuse_stocks_among_constants(self):
        """Raise when a constant of this scenario names a stock of its model.

        A constant replaces an element's equation, and a stock's equation is what moves
        it: set as a constant, the stock stayed at that value for the whole run, with no
        error and no warning. What was meant is almost always the start value, which a
        scenario sets through a constant the stock's `initial_value` refers to.
        """
        if self.model is None:
            return
        stocks = set(getattr(self.model, "stocks", None) or ())
        named = sorted(name for name in self.constants if name in stocks)
        if named:
            raise ValueError(
                "Scenario '{}' of '{}' sets the stock{} {} as a constant. A constant "
                "replaces the equation, so the stock would not move at all. To start it "
                "from another value, make its initial value a constant - "
                "stock.initial_value = model.constant(...) - and set that one.".format(
                    self.name, self.scenario_manager, "s" if len(named) > 1 else "",
                    ", ".join("'{}'".format(name) for name in named)))

    def _apply_runspecs(self, dictionary):
        """Take starttime, stoptime and dt from the dictionary's runspecs, where it has them."""
        for spec in ("starttime", "stoptime", "dt"):
            if spec in dictionary.get("runspecs", {}):
                self.runspecs[spec] = dictionary["runspecs"][spec]

    def _runspec(self, spec):
        """The scenario's own value of `spec`, else its model's - read on every access, so
        a model instantiated after the scenario was registered is honoured as well."""
        if spec in self.runspecs:
            return self.runspecs[spec]
        return getattr(self.model, spec, 0.0) if self.model is not None else 0.0

    @property
    def starttime(self):
        return self._runspec("starttime")

    @starttime.setter
    def starttime(self, value):
        self.runspecs["starttime"] = value

    @property
    def stoptime(self):
        return self._runspec("stoptime")

    @stoptime.setter
    def stoptime(self, value):
        self.runspecs["stoptime"] = value

    @property
    def dt(self):
        return self._runspec("dt")

    @dt.setter
    def dt(self, value):
        self.runspecs["dt"] = value

    # needed to provide interface compatibility with abm scenarios (i.e. abm model class)
    def set_property_value(self, name, value):
        """
        Set the property with given name to given value
            :param name: The name of the property to set
            :type name: String
            :param value: The value to set the property to
            :type value: A numerical value
        """
        self.constants[name] = value

    # needed to provide interface compatibility with abm scenarios (i.e. abm model class)
    def get_property_value(self, name):
        """
        Retrieve the current value of a property.
            :param name: The name of the property whose value you want to retrieve.
            :type name: String
            :return: Returns the value of the property
            :rtype: A numerical value
        """
        return self.constants[name]
