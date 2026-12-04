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

import pandas as pd

class ScenarioRunner():
    """
    Generic class for scenario unners. A scenario runner implements the "run_scenarios" method and stores the scenario manager factory, so that it can access the scenario objects by name.

    It is essentally an adapter for a scenario manager factory that handles running of scenarios and merging of the results into a consistent data structure.
    """

    def __init__(self, scenario_manager_factory):
        """

        :param scenario_manager_factory: the scenario manager factory of bptk
        """
        self.scenario_manager_factory = scenario_manager_factory
        self.df = pd.DataFrame()

    def run_scenarios(self, scenarios, equations, agents, scenario_manager=None):
        """
        Run the scenarios of one scenario manager and return a DataFrame storing the simulation results
            :param scenarios:
            :param agents:
            :param scenario_manager: name of the scenario manager
            :return:
        """
        print("IMPLEMENT THIS METHOD IN A SUBCLASS")

        return pd.DataFrame()
        
    
    def train_scenario(self, scenarios, agents, episodes=1, scenario_managers=None, progressBar=False, agent_states=None, agent_properties=None, agent_property_types=None):
        """
        Trains a simulation over the given number of episodes.
            :param scenarios:
            :param agents:
            :param scenario_managers:
            :return:
        """
        print("IMPLEMENT THIS METHOD IN A SUBCLASS")


