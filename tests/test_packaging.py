"""Tests for the dependency layout itself.

The ordinary suite runs against the working tree with everything installed, so
it cannot see a packaging mistake: a dependency declared in the wrong group, an
extra silently dropped from CI, or a module-level import that pulls an optional
package back into `import BPTK_Py`. These tests cover that seam.

What they cannot cover is what a wheel actually contains - that needs a clean
venv and belongs in CI.

At the end, one check on the package's source as a whole: no function takes a list or
a dict as its default.
"""

import ast
import re
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path

import pytest


PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"
PUBLISH_WORKFLOW = (Path(__file__).resolve().parent.parent
                    / ".github" / "workflows" / "publish.yml")

EXPECTED_BASE = {"pandas", "scipy", "numpy", "tqdm", "xlsxwriter", "jsonpickle"}

EXPECTED_EXTRAS = {
    "plotting": {"matplotlib"},
    "server": {"flask", "psycopg", "redis"},
    "observability": {"logfire"},
}

# Optional packages that must never be reached by `import BPTK_Py`, even when
# they are installed. flask, psycopg, redis and logfire are absent from
# this list on purpose: BptkServer and the state adapters are exported eagerly
# from BPTK_Py/__init__.py, so installing those extras does put them in the
# import path. Only the install shrinks, not the import.
MUST_STAY_LAZY = ["matplotlib"]


def _requirement_name(requirement):
    """The distribution name out of a requirement string.

    "psycopg[binary,pool]==3.3.2" -> "psycopg"
    """
    for separator in ("[", "==", ">=", "<=", "~=", ">", "<", ";", " "):
        requirement = requirement.split(separator)[0]
    return requirement.strip().lower()


@pytest.fixture(scope="module")
def pyproject():
    if not PYPROJECT.is_file():
        pytest.skip("pyproject.toml not available - running against an install")
    with PYPROJECT.open("rb") as handle:
        return tomllib.load(handle)


class TestDependencyGroups:
    def test_base_dependencies_are_the_agreed_set(self, pyproject):
        declared = {_requirement_name(r) for r in pyproject["project"]["dependencies"]}
        assert declared == EXPECTED_BASE

    def test_extras_are_the_agreed_set(self, pyproject):
        extras = pyproject["project"]["optional-dependencies"]
        assert set(extras) == set(EXPECTED_EXTRAS) | {"test"}

        for extra, expected in EXPECTED_EXTRAS.items():
            declared = {_requirement_name(r) for r in extras[extra]}
            assert declared == expected, f"extra [{extra}] drifted"

    def test_no_optional_package_leaks_into_the_base(self, pyproject):
        base = {_requirement_name(r) for r in pyproject["project"]["dependencies"]}
        for extra, packages in EXPECTED_EXTRAS.items():
            leaked = base & packages
            assert not leaked, f"{leaked} belongs in [{extra}], not in the base install"

    def test_test_extra_covers_every_extra(self, pyproject):
        """Otherwise CI quietly stops exercising whichever extra was forgotten."""
        test_extra = " ".join(pyproject["project"]["optional-dependencies"]["test"])
        for extra in EXPECTED_EXTRAS:
            assert extra in test_extra, f"[{extra}] is not covered by the test extra"


    def test_the_marimo_pin_agrees_with_the_readers_requirements(self, pyproject):
        """One version in two files, and the site is a different site if they differ.

        The `docs` group is what a checkout renders with; `website-tutorial/requirements.txt`
        is what a reader installs to run the notebooks. The marimo release decides which
        islands runtime the pages embed - unpinned, CI once rendered 437 files where a
        laptop rendered 405 from the same sources.
        """
        requirements = PYPROJECT.parent / "website-tutorial" / "requirements.txt"
        if not requirements.is_file():
            pytest.skip("documentation sources not available - public checkout")

        group = pyproject.get("dependency-groups", {}).get("docs", [])
        in_group = [r for r in group if _requirement_name(r) == "marimo"]
        in_file = [
            line.strip() for line in requirements.read_text().splitlines()
            if _requirement_name(line) == "marimo" and not line.startswith("#")
        ]

        assert len(in_group) == 1 and len(in_file) == 1
        assert in_group[0] == in_file[0], (
            f"pyproject pins {in_group[0]}, requirements.txt pins {in_file[0]}"
        )

    def test_the_engine_crate_carries_the_package_version(self, pyproject):
        """The engine reports its crate version, and it is released with the package."""
        cargo_toml = PYPROJECT.parent / "Cargo.toml"
        if not cargo_toml.is_file():
            pytest.skip("Cargo.toml not available - running against an install")
        with cargo_toml.open("rb") as handle:
            crate_version = tomllib.load(handle)["package"]["version"]

        assert crate_version == pyproject["project"]["version"], (
            f"Cargo.toml declares {crate_version}, pyproject.toml "
            f"{pyproject['project']['version']}. Bump both.")


class TestSdistExcludesInternalFiles:
    """`just publish` builds the sdist from this *internal* checkout, so the maturin
    exclude is what keeps internal files off Test PyPI. `publish.yml` builds from the
    public repository, where these files do not exist - this guards the laptop path."""

    def test_the_sync_script_is_excluded(self, pyproject):
        exclude = pyproject["tool"]["maturin"]["exclude"]
        assert "scripts/sync-to-public.sh" in exclude, (
            "scripts/sync-to-public.sh is internal and must not land in the sdist; "
            "add it to [tool.maturin] exclude")


class TestChangelog:
    """The release gate.

    The changelog lives in README.md rather than a CHANGELOG.md, deliberately:
    GitHub renders the README on the repository landing page, so that is where
    it stays visible. It is also the only copy - the one on the documentation
    site is generated from it.

    Implemented as a test rather than a separate CI step because publishing is
    already gated on the suite, so this gates it too.
    """

    @staticmethod
    def _readme():
        readme = PYPROJECT.parent / "README.md"
        if not readme.is_file():
            pytest.skip("README.md not available - running against an install")
        return readme.read_text()

    def test_version_has_a_changelog_entry(self, pyproject):
        version = pyproject["project"]["version"]
        assert f"### {version}" in self._readme(), (
            f"pyproject.toml declares {version}, but README.md has no '### {version}' "
            f"changelog entry. Add one before releasing.")

    def test_the_newest_entry_is_the_declared_version(self, pyproject):
        """A changelog section for a version that does not exist yet.

        The check above asks whether the declared version *has* an entry, which stays
        true while the entry runs ahead: on 2026-09-02 pyproject said 3.0.2 and README
        already carried a `### 3.0.3` section full of release notes. That is the state
        this catches - the newest heading has to be the version being released.
        """
        import re

        changelog = self._readme().split("## Changelog", 1)[1]
        headings = re.findall(r"^### (\S+)", changelog, re.M)

        assert headings, "the changelog has no version headings"
        assert headings[0] == pyproject["project"]["version"], (
            f"README.md's newest changelog entry is {headings[0]}, but pyproject.toml "
            f"declares {pyproject['project']['version']}. Bump one of them.")

    def test_changelog_section_exists(self):
        """A rename would make the check above vacuous rather than failing."""
        assert "## Changelog" in self._readme()


class TestImportStaysLazy:
    """`import BPTK_Py` must not pull the optional packages it can defer.

    Runs in a subprocess: the test process has already imported everything, so
    checking `sys.modules` in-process would prove nothing.
    """

    @staticmethod
    def _modules_after_import():
        script = textwrap.dedent("""
            import sys
            import BPTK_Py
            print("\\n".join(sorted({m.split(".")[0] for m in sys.modules})))
        """)
        result = subprocess.run([sys.executable, "-c", script],
                                capture_output=True, text=True, check=True)
        return set(result.stdout.split())

    @pytest.mark.parametrize("package", MUST_STAY_LAZY)
    def test_optional_package_is_not_imported(self, package):
        pytest.importorskip(package, reason=f"{package} not installed - nothing to prove")
        assert package not in self._modules_after_import(), (
            f"{package} is reachable from `import BPTK_Py`; a module-level import "
            f"crept back in and the extra it belongs to can no longer be optional")

    def test_the_package_itself_still_imports(self):
        assert "BPTK_Py" in self._modules_after_import()


class TestMissingExtrasExplainThemselves:
    """The user-facing behaviour of a base install, checked in a subprocess.

    Blocking the import inside the running interpreter is not enough for
    BptkServer: which class `BPTK_Py.BptkServer` refers to is decided while
    BPTK_Py is imported, so the block has to be in place beforehand.
    """

    # Kept as a flat string rather than an indented block: the body is spliced
    # in at column zero, so any dedent gymnastics here would fight with it.
    PREAMBLE = (
        "import sys\n"
        "class _Blocker:\n"
        "    def __init__(self, names):\n"
        "        self.names = names\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name.split('.')[0] in self.names:\n"
        "            raise ImportError('blocked for test: ' + name)\n"
        "        return None\n"
        "sys.meta_path.insert(0, _Blocker({blocked!r}))\n"
        "import BPTK_Py\n"
    )

    @classmethod
    def _run_with_blocked(cls, blocked, body):
        script = cls.PREAMBLE.format(blocked=set(blocked)) + textwrap.dedent(body).strip() + "\n"
        return subprocess.run([sys.executable, "-c", script],
                              capture_output=True, text=True)

    def test_server_extra_missing(self):
        result = self._run_with_blocked(["flask"], """
            try:
                BPTK_Py.BptkServer(__name__, None)
                print("NO ERROR")
            except ImportError as error:
                print(error)
                print("CAUSE:", error.__cause__)
        """)
        assert result.returncode == 0, result.stderr
        assert "bptk-py[server]" in result.stdout
        # The stub catches every ImportError raised while loading the server, so
        # the original has to survive - otherwise a real failure inside
        # bptkServer.py would be reported as a missing extra.
        assert "flask" in result.stdout

    @pytest.mark.parametrize("adapter", ["PostgresAdapter", "RedisAdapter"])
    def test_state_adapters_name_the_server_extra(self, adapter):
        """psycopg and redis ship as [server], so that is what the stubs must name."""
        result = self._run_with_blocked(["psycopg", "redis"], """
            from BPTK_Py.externalstateadapter import {adapter}
            try:
                {adapter}()
                print("NO ERROR")
            except ImportError as error:
                print(error)
        """.format(adapter=adapter))
        assert result.returncode == 0, result.stderr
        assert "bptk-py[server]" in result.stdout

    def test_plotting_extra_missing(self):
        result = self._run_with_blocked(["matplotlib"], """
            model = BPTK_Py.Model(starttime=1, stoptime=3, dt=1, name="m")
            constant = model.constant("constant")
            constant.equation = 1.0
            print(len(constant.plot(return_df=True)), "rows without matplotlib")
            try:
                constant.plot()
                print("NO ERROR")
            except ImportError as error:
                print(error)
        """)
        assert result.returncode == 0, result.stderr
        assert "3 rows without matplotlib" in result.stdout
        assert "bptk-py[plotting]" in result.stdout

    def test_the_xmile_compiler_needs_no_extra(self):
        """The compiler is part of the base install: blocking every extra leaves it working."""
        source = Path(__file__).resolve().parent / "test_models" / "math_and_names.stmx"
        result = self._run_with_blocked(["matplotlib", "flask", "logfire"], """
            import tempfile, pathlib
            from BPTK_Py.sdcompiler import compile_xmile
            target = pathlib.Path(tempfile.mkdtemp()) / "model.py"
            compile_xmile({source!r}, str(target), "py-sddsl")
            print("class" in target.read_text(encoding="utf-8"))
        """.format(source=str(source)))
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "True"

    def test_observability_extra_missing(self):
        result = self._run_with_blocked(["logfire"], """
            import BPTK_Py.logger.logger as logmod
            try:
                logmod.configure_logfire(environment="test", send_to_logfire=False)
                print("NO ERROR")
            except ImportError as error:
                print(error)
        """)
        assert result.returncode == 0, result.stderr
        assert "bptk-py[observability]" in result.stdout

    def test_base_install_still_simulates(self):
        """Blocking every extra must leave the actual product working."""
        result = self._run_with_blocked(
            ["matplotlib", "flask", "logfire"], """
            model = BPTK_Py.Model(starttime=0.0, stoptime=10.0, dt=1.0, name="base")
            stock = model.stock("population")
            flow = model.flow("growth")
            rate = model.constant("rate")
            stock.initial_value = 100.0
            rate.equation = 0.1
            flow.equation = stock * rate
            stock.equation = flow
            print(round(model.evaluate_equation("population", 10.0), 4))
        """)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "259.3742"


class TestPublishWorkflow:
    """What stops a release from happening by accident.

    Both are conditions on one job, so both are invisible until the day they are
    needed - and one of them has never fired in anger: that a failing test stops the
    upload is the passing direction proven three times over and the failing direction
    never. These read the file instead, so removing a condition fails here rather than
    on a release.
    """

    @staticmethod
    def _publish_job():
        if not PUBLISH_WORKFLOW.is_file():
            pytest.skip("publish.yml not available - running against an install")
        parts = PUBLISH_WORKFLOW.read_text().split("\n  publish:\n", 1)
        assert len(parts) == 2, "publish.yml no longer has a `publish:` job"
        return parts[1]

    def test_only_the_public_repository_publishes(self):
        """The internal repository carries the same file, and the same tag names."""
        assert "github.repository == 'transentis/bptk_py'" in self._publish_job(), (
            "the publish job is no longer confined to the public repository - a "
            "`release-*` tag in the internal repository would try to upload to PyPI")

    def test_only_a_tag_publishes(self):
        assert "startsWith(github.ref, 'refs/tags/')" in self._publish_job(), (
            "the publish job no longer requires a tag - running the workflow by hand "
            "from the Actions tab would upload to PyPI")

    def test_the_test_job_gates_the_upload(self):
        job = self._publish_job()
        needs = [line for line in job.splitlines() if line.strip().startswith("needs:")]
        assert needs, "the publish job has no `needs:` at all - nothing gates the upload"
        assert "test" in needs[0], (
            "the publish job no longer depends on the test job, so a red suite would "
            "not stop the upload: {}".format(needs[0].strip()))


# ── No mutable defaults ────────────────────────────────────────────────────────
#
# A default is built once, when the function is defined, so a list default is one list
# shared by every call that leaves the argument out: the first call that appends to it
# changes what every later call starts from. None as the default and an empty list made
# in the function keep each call apart.

PACKAGE = Path(__file__).resolve().parent.parent / "BPTK_Py"


def _mutable_defaults():
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            positional = function.args.posonlyargs + function.args.args
            pairs = list(zip(positional[len(positional) - len(function.args.defaults):],
                             function.args.defaults))
            pairs += [(arg, default) for arg, default in zip(function.args.kwonlyargs,
                                                             function.args.kw_defaults)
                      if default is not None]
            for arg, default in pairs:
                if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                    yield "{}:{} {}({}=...)".format(path.relative_to(PACKAGE), default.lineno,
                                                    function.name, arg.arg)


def test_no_function_has_a_mutable_default():
    found = list(_mutable_defaults())
    assert found == [], "\n".join(found)


_BANNER = re.compile(r"\A#                                                       /`-\n(#.*\n){6}#\n"
                     r"# Copyright \(c\) (?P<first>\d{4})(-(?P<last>\d{4}))? transentis labs GmbH\n"
                     r"# MIT License\n")


def test_every_module_starts_with_the_banner():
    """The logo, the year of the first release - to the year of the last change, if later -
    and the licence, `__init__.py` included."""
    import datetime
    wrong = []
    for path in sorted(PACKAGE.rglob("*.py")):
        match = _BANNER.match(path.read_text(encoding="utf-8"))
        if match:
            first, last = int(match.group("first")), match.group("last")
            # A span runs forwards; a single year is one with no change after it
            if 2018 <= first <= int(last or first) <= datetime.date.today().year and (last is None or int(last) > first):
                continue
        wrong.append(str(path.relative_to(PACKAGE)))
    assert wrong == [], wrong
