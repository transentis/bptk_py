# Front matter the .py format cannot carry; injected on export.
# description: Creating persistent external state for the BPTK-Server.
# keywords: agent-based modeling, abm, bptk, bptk-py, python
# The page documents HTTP calls against a running BptkServer; the build has none,
# so every request would fail with an empty response. eval: false shows the code
# and suppresses the output rather than rendering a page full of JSONDecodeError
#.
# eval: false
import marimo

__generated_with = "0.23.13"
app = marimo.App(app_title="External State Adapter")


@app.cell
def _():
    import marimo as mo

    return (mo,)




@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    # ExternalStateAdapter
    """)
    return


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    BPTK-Py offers a way to persist data externally. This allows simulation instances to be fully restored from a save point - one example of how we use this in practice is to persist the current state of a [Beer Distribution Game](https://beergame.transentis.com) session to an external database. This ensures that a game can be resumed in the case of a system failure.
    """)
    return


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## ExternalStateAdapter Constructor

    **ExternalStateAdapter(compress)**

    Abstract base class. A subclass implements three methods and BPTK handles the rest -
    when they are called, and the compression around them.


    * **Parameters**

        **compress** – Boolean.
        Whether BPTK compresses the state on the way to the adapter and decompresses it on
        the way back. Recommended: it reduces the size of an instance considerably.


    ## ExternalStateAdapter.delete_instance

    **delete_instance(instance_uuid)**

    Remove one instance from your storage. Abstract. Called when the `stop-instance`
    endpoint is called.


    * **Parameters**

        **instance_uuid** – String.
        The id of the instance to remove.


    ## ExternalStateAdapter._load_instance

    **\_load_instance(instance_uuid)**

    Read one instance back and return it as an `InstanceState`. Abstract. Called through
    `load_instance` when the server does not find an instance in its own memory. Return
    `None` when there is nothing stored under that id.


    * **Parameters**

        **instance_uuid** – String.
        The id of the instance to read.


    ## ExternalStateAdapter.load_instance

    **load_instance(instance_uuid)**

    Provided by the base class, the counterpart of `save_instance`: it calls your
    `_load_instance` and decompresses what comes back.


    ## ExternalStateAdapter._save_instance

    **\_save_instance(state)**

    Write one instance to your storage. Abstract - a subclass must implement it. Called
    through `save_instance` after every request to an instance - `start-instance`,
    `begin-session`, `run-step` and the others - when the server runs with
    `externalize_state_completely=True`. Without that setting the server never saves.


    * **Parameters**

        **state** – InstanceState.
        The instance to write.


    ## ExternalStateAdapter.save_instance

    **save_instance(state)**

    Provided by the base class, and what `BptkServer` actually calls: it compresses the
    state when compression is on and then calls your `_save_instance`. Override it only if
    your adapter needs to handle compression itself - `FileAdapter` does.


    ## InstanceState

    **InstanceState(state, instance_id, time, timeout, step)**

    The dataclass an adapter reads and writes. `state` is the simulation state itself,
    `instance_id` the id it is stored under, `time` when it was written, `timeout` the
    instance timeout and `step` the step it had reached.

    For how to pass an adapter to the server, run a session that saves its state, and write
    your own adapter, see [Running a BPTK Server](../../concepts/running_a_bptk_server/running_a_bptk_server.md).
    """)
    return


if __name__ == "__main__":
    app.run()
