# Front matter the .py format cannot carry; injected on export.
# description: BPTK API Documentation for the BptkServer class
# keywords: system dynamics, agent-based modeling, flask, REST, bptk, bptk-py, python, business prototyping
# The page documents HTTP calls against a running BptkServer; the build has none,
# so every request would fail with an empty response. eval: false shows the code
# and suppresses the output rather than rendering a page full of JSONDecodeError
#.
# eval: false
import marimo

__generated_with = "0.23.13"
app = marimo.App(app_title="BptkServer")


@app.cell
def _():
    import marimo as mo

    return (mo,)




@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    # BptkServer
    """)
    return


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    The REST API server is essentially a wrapper around the regular `bptk` class. The server is implemented using Flask and provides all the REST Endpoints / Routes that you need to interact with a simulation scenario.
    """)
    return


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ![Overview](./bptk_rest_api_server.svg)
    """)
    return


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    The `BptkServer` class provides a REST-API using the Flask framework. It is essentially
    a wrapper around the `bptk` class that forwards REST API calls to it.

    This page is the reference for the constructor and every endpoint. For how to write the
    server application, start it, and call it from a client - and how to persist its state -
    see [Running a BPTK Server](../../concepts/running_a_bptk_server/running_a_bptk_server.md).
    """)
    return


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## BptkServer Constructor

    **BptkServer(import_name, bptk_factory=None, external_state_adapter=None, bearer_token=None, externalize_state_completely=False)**

    This class provides a Flask-based server that provides a REST-API for running bptk scenarios. The class inherits the properties and methods of Flask and doesn’t expose any further public methods.


    * **Parameters**


        * **import_name** – String.
        Flask's own first argument; pass `__name__`.


        * **bptk_factory** – Callable.
        Called once per instance to build a `bptk` object with the scenario managers this
        server should serve. It is a factory rather than an instance because every
        simulation instance needs its own: two clients must not share one model's state.
        This is also where a server-wide execution engine is set - see
        [Execution Backends](../../concepts/execution_backends/execution_backends.md).


        * **external_state_adapter** – [ExternalStateAdapter](../api_external_state_adapter/api_external_state_adapter.md).
        Where instance state is kept outside this process. The server writes to it only
        with `externalize_state_completely=True`; without that, it only reads an instance
        it does not hold and deletes one on `stop-instance`, so the state still lives and
        dies with the process.


        * **bearer_token** – String.
        When set, every request must carry it as `Authorization: Bearer …`. One without it,
        or with another token, is answered 401 with `{"Unauthorized": "…"}`. Every response
        carries `Access-Control-Allow-Origin: *`, so a page served from another origin can
        read it - a 401 included.


        * **externalize_state_completely** – Boolean (Default=False).
        Makes the server **stateless**: with `True` an instance is saved to the adapter after
        every request, dropped from memory and read back on the next one. It needs an
        `external_state_adapter`, and it is the only setting under which the adapter is
        written to. What
        that buys: [Keeping the state outside the process](../../concepts/running_a_bptk_server/running_a_bptk_server.md#keeping-the-state-outside-the-process).

    ## agents

    **POST /agents**

    For an agent-based or hybrid model, this endpoint returns all the agents in the model with their corresponding states and properties.

    ## begin-session

    **POST /{instance_uuid}/begin-session**

    This endpoint starts a session for single step simulation. There can only be one session per instance at a time.

    Sessions run System Dynamics scenarios only. The body names the scenario managers, the
    scenarios and the `equations` to simulate; an agent field such as `agents` that carries
    anything is answered 400. Besides these, the body takes three optional fields:

    * **settings** – constants, points and runspecs for the duration of the session, as
      `{scenario_manager: {scenario: {"constants": .., "points": .., "runspecs": ..}}}`. They
      do not change the scenarios; a session computes with the values its scenarios had when
      it began.
    * **backend** – `"python"` or `"rust"`, and it decides the engine for the **whole
      session**: a session keeps the engine it started on for its lifetime. Omit it and the
      server's own default applies. An unknown value is rejected with 400 rather than
      quietly falling back, so a typo is visible.
    * **seed** – pins the Rust engine's random number generator. It matters for a
      **stochastic** session that has to survive a restart: with a seed the resumed session
      replays identically, without one the numbers after the restart are different ones.
      The Python engine ignores it.

    A value in `settings` that is no number, or a name the model does not have, is answered
    400 with a message naming the scenario, the name and, where there is one, the name that
    was probably meant - here and on `run`, `run-step` and `run-steps`; `stream-steps` names
    it in the body. A refused step leaves the session where it was.

    A session asking for `"rust"` on a model the engine cannot take starts, and then fails
    on its **first step** with 400 and a message naming the reason - on `run-step` and
    `run-steps`; `stream-steps` names it in the body instead. A model is not serialised
    until it runs. Which models those are is on the [Execution
    Backends](../../concepts/execution_backends/execution_backends.md) page.

    ```json
    {
      "scenario_managers": ["smSirModel"],
      "scenarios": ["base"],
      "equations": ["infected"],
      "backend": "rust",
      "seed": 42
    }
    ```

    ## end-session

    **POST /{instance_uuid}/end-session**

    This endpoint ends a session for single step simulation and resets the internal cache.

    ## equations

    **POST /equations**

    This endpoint returns all available equations given the name of a scenario manager and of a scenario.

    ## execute

    **POST /execute**

    Runs a model that arrives **in the request body**, rather than one registered on the
    server. Where `/run` picks from the scenario managers the server was started with,
    `/execute` is fully self-contained: it touches neither the server's own `bptk`
    instance, nor the instance manager, nor the external state adapter. Its first
    consumer is the visual modeler, where a model is designed in a browser and posted
    here to be run.

    The body carries the model in the same JSON schema that `Model.to_json()` produces,
    a `scenarios` dict of overrides and the `equations` to return:

    ```json
    {
      "model": { "...": "JSON model, same schema as Model.to_json()" },
      "scenarios": {
        "baseline":     { "constants": { "transmission_prob": 0.001 } },
        "high_contact": { "constants": { "transmission_prob": 0.01 } }
      },
      "equations": ["susceptible", "infected", "recovered"]
    }
    ```

    `scenarios` is optional — without it the model runs once under the name `default`.
    Each scenario gets a fresh model, so overrides do not leak between them.

    The response is `{scenario_name: {equation: {t: value}}}`.

    **This endpoint always runs on the Rust engine.** There is no Python alternative for
    a raw JSON model: the Python engine needs the element graph, not the engine's flat
    node format. A server without the compiled engine answers 500; a malformed body, a
    missing `model` or `equations`, or a model the engine cannot load answers 400 naming
    the field or the problem.

    **A model that carries user-defined functions is refused**, with 400 and the names of
    the functions. Such a model runs on the engine everywhere else, by calling back into
    Python - but here the model arrived over HTTP, and running the Python that goes with
    it is a different decision from running the model. Serve such a model from a process
    that holds the functions, through `/run` and a registered scenario manager, rather
    than by posting the model itself.

    ## flat-session-results

    **GET /{instance_uuid}/flat-session-results**

    Returns the accumulated results of a session, from the first step to the last step that was run in a flat format.

    ## full-metrics

    **GET /full-metrics**

    Returns metrics in JSON format. This endpoint is unprotected.

    The following metrics are returned:

    - Instance count
    - Creation time and current timestep of each instance

    ## healthy

    **GET /healthy**

    Unprotected endpoint useful for health checks, e.g. when running as a Kubernetes pod. It simply returns an HTTP 200 response and doesn't interact with the bptk factory.

    ## keep-alive

    **POST /{instance_uuid}/keep-alive**
    This endpoint sets the “last accessed time” of the instance to the current time to prevent the instance from timing out.

    Arguments: None

    ## metrics

    **GET /metrics**

    Returns metrics in a [Prometheus](https://prometheus.io) compatible format. This endpoint is unprotected.

    ## root

    **GET /**

    The root endpoint returns a simple html page that can be used for test purposes. The root endpoint is unprotected even if bearer token authorization is turned on.

    ## run

    **POST /run**

    Given a JSON dictionary that defines the relevant simulation scenarios and equations, this endpoint runs those scenarios and returns the data generated by the simulations.

    The `settings` of a request - constants, points and runspecs by scenario manager and
    scenario - hold for that request only; they do not stay in the scenario for the next one.

    ## run-step

    **POST /{instance_uuid}/run-step**

    This endpoint advances the relevant scenarios by one timestep and returns the data for that timestep.

    Its `settings` set constants and points from this step on.

    Arguments:

        instance_uuid: string

            The id of the instance to advance.

    ## run-steps

    **POST /{instance_uuid}/run-steps**

    This endpoint advances the relevant scenarios by `numberSteps` timesteps, applying `settings` at each, and returns the data of every step as a list. If a step fails, the answer is an error rather than the steps run so far.

    Arguments:

        instance_uuid: string

            The id of the instance to advance.

    ## scenarios

    **GET /scenarios**

    The endpoint returns all available scenarios for the current simulation.

    ## session-results

    **GET /{instance_uuid}/session-results**

    Returns the accumulated results of a session, from the first step to the last step that was run.

    ## start-instance

    **POST /start-instance**

    This endpoint starts a new instance of BPTK on the server side, so that simulations can run in a “private” session. The endpoint returns an instance_id, which is needed to identify the instance in later calls.

    * __Arguments:__

        * __timeout (dict,optional).__ The timeout period after which the instance is deleted if it is not accessed in the meantime. The timer is reset every time the instance is accessed. The timeout dictionary can have the following keys: weeks, days, hours, minutes, seconds, milliseconds, microseconds. Values must be integers.

    ## start-instances

    **POST /start-instances**

    This endpoint starts a number of new instances of BPTK on the server side, so that simulations can run in “private” sessions. The endpoint returns a list of instance_id's, which are needed to identify the instances in later calls.

    * __Arguments:__

        * __timeout (dict,optional).__ The timeout period after which the instance is deleted if it is not accessed in the meantime. The timer is reset every time the instance is accessed. The timeout dictionary can have the following keys: weeks, days, hours, minutes, seconds, milliseconds, microseconds. Values must be integers.
        * __instances (Integer).__ Number of instances to create
    * __Response:__
       * __instance_uuids.__ List of instance UUIDs.
       * __timeout__:_ The timeouts the instances were started with.

    ## stop-instance

    **POST /{instance_uuid}/stop-instance**

    Deletes the instance and, when the server runs with an external state adapter, its
    stored state as well. Use it to release an instance you are done with rather than
    waiting for it to time out.

    ## stream-steps

    **POST /{instance_uuid}/stream-steps**

    This endpoint is used to stream a simulation. This is useful for long-running simulations, the result of each simulation step is streamed across the API.

    The status 200 is sent before the first step runs, so a step that fails cannot change it: the stream ends with `{"error": "<message>"}` as its last element, and the body is still a valid JSON array.

    Arguments:

    > instance_uuid: string

    >     The id of the instance to stream.
    """)
    return


if __name__ == "__main__":
    app.run()
