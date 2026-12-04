#                                                       /`-
# _                                  _   _             /####`-
# | |                                | | (_)           /########`-
# | |_ _ __ __ _ _ __  ___  ___ _ __ | |_ _ ___       /###########`-
# | __| '__/ _` | '_ \/ __|/ _ \ '_ \| __| / __|   ____ -###########/
# | |_| | | (_| | | | \__ \  __/ | | | |_| \__ \  |    | `-#######/
# \__|_|  \__,_|_| |_|___/\___|_| |_|\__|_|___/  |____|    `- # /
#
# Copyright (c) 2021-2026 transentis labs GmbH
# MIT License

import datetime
import os

import pandas as pd

from ..logger import log

from ..util import timerange

class SdSimulation():
    """Wraps a Model and applies the scenario to it.

    Run the given simulation model from start to the model's stoptime or any other specified stoptime
    Will store all results in a dict, even for subsequent runs. This means, you  can run from t=0 to 500, then change a constant and continue running from 501 to 1000.
    You can then collect the whole results in a DataFrame using the output variable and adding "frame".Output as a DataFrame to external classes
    """

    def __init__(self, model=None, name="Simulation"):
        """

        :param model: the model object
        :param name: Name of the scenario
        """
        self.mod = model  # The simulation model.

        self.until = self.mod.stoptime
        self.starttime = self.mod.starttime
        self.dt = self.mod.dt

        # self.results will store the results. Structure is a dict of a dict:
        # { 'equation' : {0 : result, 1 : result ... t: result }
        self.results = {}


        # Setting a None object for my result_frame.
        self.result_frame = None
        self.finished_simulations_count = 0
        self.name = name

    #rename this to run or to simulate?
    def start(self, start=None, until=None, dt=None, output=("frame",), equations=None):
        """
        start and until parameters only settable for debugging purposes. Do rather configure all these in your model config!

        :param start:  start time of simulation (usually t=1)
        :param until:  stpo time
        :param dt:  delta time
        :param output:  list. possible values: "csv" (writes ./results/) / "frame"
        :param equations: equations to simulate
        :return: dataFrame of results if "frame" in output
        """
        equations = [] if equations is None else equations
        # ensure all internal variables are initialised (important for run_step)
        self.results={}
        self.result_frame = None
        self.finished_simulations_count = 0

        # Take Values from model if not given
        if start == None: start = self.mod.starttime
        if until == None: until = self.mod.stoptime

        if len(equations) == 0:
            log(
                "[WARN] {}: No equation to simulate for given model! Check your scenario config of method parameters!".format(
                    self.name))
            return None

        log("[INFO] Starting simulation of model {}. starttime={}, stoptime={}".format(self.name, str(start),
                                                                                       str(until)))

        if not os.path.exists("./results/") and "csv" in output:
            os.makedirs("./results/")

        log("[INFO] {}: Starting {} simulations".format(self.name, (until - start) * len(equations)))

        # Starting the simulations equation-wise
        self.__simulate_equations(start=start, until=until, equations=equations)

        ## Results stored in a dataFrame in case the user decided to

        if not output is None:
            self.result_frame = pd.DataFrame(self.results)
            self.result_frame.index.name = "t"

            ## If you supplied "csv", I will output a CSV file with all results
            if "csv" in output:
                log("[INFO] {}: Simulations finished. Persisting results into CSV.".format(self.name))
                self.__write_results_to_csv(self.result_frame)

            ## If you supplied "frame", I will generate a DataFrame. Suggestion: Always overwrite the "output" to an empty list "[]" if you do multiple simulations with modifiying constants
            if "frame" in output:
                return self.result_frame

    def __simulate_equations(self, start=0, until=0, equations=None):
        """
        Private method that coordinates the equation simulation
        :param start: the model's start time (usually t=1)
        :param until: the model's stop time
        :param equations: equation(s) to simulate
        :return: None
        """
        equations = [] if equations is None else equations
        
        # One equation after the other. Threads bought nothing here - the equations
        # share one memo and mostly depend on each other - and made a stochastic run
        # depend on which thread drew first. For speed the answer is the Rust engine.
        for equation in equations:
            self.__simulate(equation, until, start)

    ## Actual Simulation. Simply call the equation in the simulation model!
    def __simulate(self, equation, until, start):
        """
        Simulates one equation from start to until
        :param equation: equation to simulate
        :param until: stoptime
        :param start: starttime
        :return:
        """

        # A name the model does not have, and an arrayed element, which has no values
        # beside its cells, are the caller's to report, with suggestions; asking for the
        # first here would raise, the second would answer zeros. A KeyError from inside
        # an equation that does exist is a real error and reaches the caller.
        if equation not in self.mod.equations:
            return
        leaves_of = getattr(self.mod, "_arrayed_leaves", None)
        if leaves_of is not None and leaves_of(equation) is not None:
            return

        ## To avoid tail-recursion, start at 0 and use memoization to store the results and build results from the bottom
        # Up to and including `until`: `until + dt` lands past the next step for a dt of 0.1
        for i in timerange(start, until, self.mod.dt, exclusive=False):
            result = self.mod.equation(equation, i)

            if not equation in self.results.keys():
                self.results[equation] = {}
            dic_t = self.results[equation]

            ## For the current t, set the value to my result!
            ## On parsing, Pandas will use the structure to automatically set the index.
            dic_t[i] = result

        self.finished_simulations_count += 1
        log("[INFO] Finished simulation of stock {} for t={} to {}".format(str(equation), str(start), str(until)))

    def __write_results_to_csv(self, df):
        """
        Write dataFrame to csv if user specified to receive csv results
        :param df: dataFrame
        :return:  None
        """
        datestring = str(datetime.datetime.now().day) + "_" + str(datetime.datetime.now().month) + "_" + str(
            datetime.datetime.now().year)
        filename = "results/results_{}_{}.csv".format(self.name, datestring)
        df.to_csv(filename)

### END OF SIMULATOR CLASS
