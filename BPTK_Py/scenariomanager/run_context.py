#                                                       /`-
# _                                  _   _             /####`-
# | |                                | | (_)           /########`-
# | |_ _ __ __ _ _ __  ___  ___ _ __ | |_ _ ___       /###########`-
# | __| '__/ _` | '_ \/ __|/ _ \ '_ \| __| / __|   ____ -###########/
# | |_| | | (_| | | | \__ \  __/ | | | |_| \__ \  |    | `-#######/
# \__|_|  \__,_|_| |_|___/\___|_| |_|\__|_|___/  |____|    `- # /
#
# Copyright (c) 2026 transentis labs GmbH
# MIT License

"""The values one run computes with, gathered in one place.

A run reads its model's defaults and overrides some of them: the scenario's, and those a
session or a request adds on top. The context holds the overrides only - the model keeps
the defaults and is read, never written to - so the same model serves every run, and two
runs cannot leave values behind for each other.
"""

import difflib
import numbers
from copy import deepcopy
from dataclasses import dataclass, field, replace

from ..exceptions import ScenarioValueError
from ..util import floating_point as fp


@dataclass(frozen=True)
class RunContext:
    """The overrides of one run, the runspecs it runs with, and what it computes.

    `constants` maps a constant's name to its value, `points` a table's name to its
    points; both hold only what differs from the model. `timed_constants` maps a name to
    the [(time, value)] a session's steps set it to, in order of time: each value holds
    from its time on, and before the first one the constant is what it was. `scenario_name`
    names the source in messages. `memo` and `held_draws` are the Python engine's state of
    this run: what it has computed, and the unseeded draws held for their sample.
    """

    starttime: float
    stoptime: float
    dt: float
    constants: dict = field(default_factory=dict)
    points: dict = field(default_factory=dict)
    scenario_name: str = None
    timed_constants: dict = field(default_factory=dict)
    memo: dict = field(default_factory=dict, compare=False, repr=False)
    held_draws: dict = field(default_factory=dict, compare=False, repr=False)

    @property
    def runspecs(self):
        return self.starttime, self.stoptime, self.dt

    def folded(self):
        """The context with every timed constant at the value it was set to last - what an
        engine that keeps its constants as it goes, the Rust engine, has to be given."""
        if not self.timed_constants:
            return self
        latest = {name: entries[-1][1] for name, entries in self.timed_constants.items()}
        return replace(self, constants={**self.constants, **latest}, timed_constants={})


def build_run_context(scenario, settings=None):
    """The context of a run of `scenario`, with `settings` applied on top.

    The order is always the same: the model's defaults, then the scenario's overrides,
    then `settings` - a session's or a request's `{"constants": .., "points": ..,
    "runspecs": ..}` for this scenario. A later source wins over an earlier one. Neither
    the scenario nor `settings` is changed. A value that is no number, or a name the
    model does not have, is refused - see `numeric` and `known`.
    """
    settings = settings or {}
    runspecs = settings.get("runspecs", {})
    return known(numeric(RunContext(
        starttime=runspecs.get("starttime", scenario.starttime),
        stoptime=runspecs.get("stoptime", scenario.stoptime),
        dt=runspecs.get("dt", scenario.dt),
        constants={**scenario.constants, **settings.get("constants", {})},
        points={**scenario.points, **settings.get("points", {})},
        scenario_name=scenario.name,
    )), scenario.model)


def scenario_snapshot(scenario, settings=None):
    """The values of `scenario` with a session's `settings` on top, as plain data.

    A session keeps this for its whole lifetime and with its state, so that a later change
    to the scenario - or a redeploy with a changed scenario file - leaves a session in
    progress as it began.

    A value that is no number is refused here already, see `numeric`, so that a session
    refuses it as it begins rather than at its first step.
    """
    context = build_run_context(scenario, settings)
    return deepcopy({
        "constants": context.constants,
        "points": context.points,
        "runspecs": {"starttime": context.starttime, "stoptime": context.stoptime, "dt": context.dt},
    })


def session_context(snapshot, settings_log, scenario_manager, scenario, step, settings=None,
                    memo=None, held_draws=None, model=None):
    """The context a session computes `step` of `scenario` in.

    Built from the session's `snapshot`, then the settings of every step before `step` -
    `settings_log`, keyed by step, its keys strings after a round trip through storage -
    and then `settings`, those of `step` itself; an entry the log may hold for `step` or a
    later one is not read. A constant a step sets holds from that
    step's time on; a table holds from that step on as well, and since every earlier step
    is in `memo` already, the tables are simply taken as they were set last. Built the
    same way in memory and after a restore, so both compute the same. With `model`, a
    name it does not have is refused, see `known`.
    """
    runspecs = snapshot["runspecs"]
    starttime, dt = runspecs["starttime"], runspecs["dt"]
    precision = max(fp.scale(starttime), fp.scale(dt))
    entries = sorted(((float(at), entry) for at, entry in (settings_log or {}).items()
                      if entry and float(at) < float(step)), key=lambda item: item[0])
    if settings:
        entries.append((float(step), settings))

    timed, points = {}, dict(snapshot["points"])
    for at, entry in entries:
        own = entry.get(scenario_manager, {}).get(scenario, {})
        at = fp.normalize(at, dt, starttime, precision)
        for name, value in own.get("constants", {}).items():
            history = timed.setdefault(name, [])
            # Setting the same step twice is a correction, not a second entry
            history[:] = [(time, old) for time, old in history if time != at]
            history.append((at, value))
        points.update(own.get("points", {}))

    return known(numeric(RunContext(
        starttime=starttime, stoptime=runspecs["stoptime"], dt=dt,
        constants=dict(snapshot["constants"]), points=points, scenario_name=scenario,
        timed_constants=timed,
        memo={} if memo is None else memo,
        held_draws={} if held_draws is None else held_draws)), model)


def numeric(context):
    """`context` with every constant a float and every table a list of float pairs.

    A value that is no number is refused with `ScenarioValueError`, naming it: a constant or a
    table holds numbers, and nothing else is evaluated. A numpy number counts as one.
    """
    def number(name, value):
        if isinstance(value, bool) or not isinstance(value, numbers.Real):
            raise ScenarioValueError(
                "Scenario '{}' sets the constant '{}' to {!r}, which is no number. A constant "
                "takes a numeric value only.".format(context.scenario_name, name, value))
        return float(value)

    constants = {name: number(name, value) for name, value in context.constants.items()}
    timed = {name: [(at, number(name, value)) for at, value in entries]
             for name, entries in context.timed_constants.items()}
    points = {}
    for name, table in context.points.items():
        try:
            points[name] = [[float(x), float(y)] for x, y in table]
        except (TypeError, ValueError):
            raise ScenarioValueError(
                "Scenario '{}' sets the table '{}' to {!r}, which is no list of numeric "
                "points. A table takes [x, y] pairs of numbers only.".format(
                    context.scenario_name, name, table)) from None
    return replace(context, constants=constants, points=points, timed_constants=timed)


def known(context, model):
    """`context`, once every name it sets is one `model` has.

    A constant names an equation of the model - a cell of an arrayed one, not the element
    itself, which holds no value beside its cells. A table is one the model holds or one a
    lookup of it reads, since a model may read a table only its scenario supplies. Anything
    else is refused with `ScenarioValueError`, with the names it may have meant: setting it
    would change nothing. A model of the user's own that is no `Model` is not checked.
    """
    equations = getattr(model, "equations", None)
    if equations is None:
        return context

    def refuse(kind, name, candidates):
        close = difflib.get_close_matches(name, list(candidates), n=3)
        raise ScenarioValueError(
            "Scenario '{}' sets the {} '{}', which the model does not have{}".format(
                context.scenario_name, kind, name,
                " - did you mean {}?".format(" or ".join(repr(match) for match in close)) if close else "."))

    for name in {**context.constants, **context.timed_constants}:
        if name not in equations:
            refuse("constant", name, equations)
        leaves = getattr(model, "_arrayed_leaves", lambda _: None)(name)
        if leaves:
            raise ScenarioValueError(
                "Scenario '{}' sets the arrayed element '{}', which holds no value of its own. "
                "Set its cells instead: {}.".format(
                    context.scenario_name, name, ", ".join(repr(leaf) for leaf in leaves)))

    unknown = [name for name in context.points if name not in model.points]
    if unknown:
        tables_read = getattr(model, "_tables_read", None)
        tables = set(model.points) | (tables_read() if tables_read is not None else set())
        for name in unknown:
            if name not in tables:
                refuse("table", name, tables)
    return context
