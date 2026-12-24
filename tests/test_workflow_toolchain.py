"""repository-checks.yml reads the validation pins from .axiom/workflow-toolchain.toml."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib

import pytest
import yaml

try:
    from hypothesis import given, settings, strategies as st
except ImportError:
    given = None


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ".github/workflows/repository-checks.yml"
TOOLCHAIN_PATH = ".axiom/workflow-toolchain.toml"
VALIDATOR = "TheAxiomFoundation/.github/.github/workflows/validate-rulespec.yml"
DEPENDENCY_KEYS = (
    "axiom_encode_ref",
    "axiom_rules_engine_ref",
    "axiom_corpus_ref",
    "rulespec_us_ref",
)
REF_KEYS = (*DEPENDENCY_KEYS, "axiom_compose_ref")
OUTPUT_KEYS = ("axiom_encode_version", *REF_KEYS)
REQUIRED_KEYS = (*OUTPUT_KEYS, "shared_workflow_ref")
SHA = "0123456789abcdef" * 2 + "01234567"
HELD = {"encoder_verifier": '"main"', "encoder_verifier_hold": f'"{SHA}"'}

# From dbe4651097bb0bd435f5e111c9a975d51001418b, when the workflow still had literal
# pins: its toolchain table and the inputs that it gave the shared validator.
LITERAL_SHARED_REF = "882c5f11545ec3343fc5ed170e01d65aa2c5bb3e"
LITERAL_TOOLCHAIN = f"""
[workflow_toolchain]
axiom_encode_version = "0.2.2211"
axiom_encode_ref = "fa0da5e834214052cc8d9d381e25ff409dd1062f"
axiom_compose_ref = "b9606380e78733bf50d17a9c19043f63fcc8bd63"
axiom_rules_engine_ref = "05eac9d2f89dabe5c6673176260762cef3a58f47"
axiom_corpus_ref = "d33f943c403a02348a70cb34db55e41d4a56f9c3"
rulespec_us_ref = "0f291b367bf7e15555f9973112278c5cbf221653"
shared_workflow_ref = "{LITERAL_SHARED_REF}"
"""
LITERAL_INPUTS = {
    "axiom-encode-ref": "fa0da5e834214052cc8d9d381e25ff409dd1062f",
    "axiom-rules-engine-ref": "05eac9d2f89dabe5c6673176260762cef3a58f47",
    "axiom-corpus-ref": "d33f943c403a02348a70cb34db55e41d4a56f9c3",
    "rulespec-us-ref": "0f291b367bf7e15555f9973112278c5cbf221653",
    "validate-roots": "auto",
    "run-generated-guard": True,
    "guard-programs-root": False,
}


def _workflow_text(shared_ref=None):
    text = (ROOT / WORKFLOW_PATH).read_text()
    if shared_ref is not None:
        text, count = re.subn(rf"{re.escape(VALIDATOR)}@\S+", f"{VALIDATOR}@{shared_ref}", text)
        assert count == 1
    return text


def _jobs(workflow=None):
    return yaml.safe_load(_workflow_text() if workflow is None else workflow)["jobs"]


def _shared_ref():
    return _jobs()["validate"]["uses"].rsplit("@", 1)[1]


def _toolchain_text(**values):
    """A file with its own pin for each required key. Values are TOML; None leaves a key out."""
    table = {key: f'"{digit * 40}"' for key, digit in zip(REF_KEYS, "abcde")}
    table |= {"axiom_encode_version": '"1.2.3"', "shared_workflow_ref": f'"{_shared_ref()}"'}
    table |= values
    return "[workflow_toolchain]\n" + "".join(
        f"{key} = {value}\n" for key, value in table.items() if value is not None
    )


def _run_reader(directory, toolchain, workflow=None, files=None):
    """Run the workflow's reader step in a checkout; return its result and its step outputs."""
    workflow = _workflow_text() if workflow is None else workflow
    contents = {WORKFLOW_PATH: workflow, TOOLCHAIN_PATH: toolchain, **(files or {})}
    for relative, text in contents.items():
        if text is not None:
            path = directory / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    steps = _jobs(workflow)["workflow-toolchain"]["steps"]
    output = directory / "github-output"
    output.touch()
    result = subprocess.run(
        ["bash", "-c", next(step["run"] for step in steps if step.get("id") == "pins")],
        cwd=directory,
        env={
            "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin",
            "GITHUB_OUTPUT": str(output),
        },
        capture_output=True, text=True, timeout=60, check=False,
    )
    return result, dict(line.split("=", 1) for line in output.read_text().splitlines())


def _resolve(value, context, outputs):
    """Resolve an expression as GitHub does: an output that was not set is empty."""
    expression = re.fullmatch(rf"\$\{{\{{ {re.escape(context)}\.([a-z_]+) \}}\}}", str(value))
    return outputs.get(expression[1], "") if expression else value


def validation_inputs(directory, toolchain, workflow=None):
    """The inputs that the shared validator receives for this toolchain file."""
    result, step_outputs = _run_reader(directory, toolchain, workflow)
    assert result.returncode == 0, result.stderr
    jobs = _jobs(workflow)
    assert "workflow-toolchain" in jobs["validate"]["needs"]
    job_outputs = {
        name: _resolve(value, "steps.pins.outputs", step_outputs)
        for name, value in jobs["workflow-toolchain"]["outputs"].items()
    }
    return {
        name: _resolve(value, "needs.workflow-toolchain.outputs", job_outputs)
        for name, value in jobs["validate"]["with"].items()
    }


def _check_rejected(directory, toolchain, message, workflow=None):
    result, outputs = _run_reader(directory, toolchain, workflow)
    assert result.returncode != 0
    assert outputs == {}
    # One line that names the file, not a traceback.
    assert len(result.stderr.splitlines()) == 1, result.stderr
    assert result.stderr.startswith(f"{TOOLCHAIN_PATH}: ")
    assert message in result.stderr


def test_validation_receives_the_pins_of_the_repository_file(tmp_path):
    toolchain = (ROOT / TOOLCHAIN_PATH).read_text()
    inputs = validation_inputs(tmp_path, toolchain)
    pins = tomllib.loads(toolchain)["workflow_toolchain"]
    for key in DEPENDENCY_KEYS:
        assert re.fullmatch(r"[0-9a-f]{40}", pins[key])
        assert inputs[key.replace("_", "-")] == pins[key]


def test_validation_inputs_equal_the_former_literals(tmp_path):
    inputs = validation_inputs(tmp_path, LITERAL_TOOLCHAIN, _workflow_text(LITERAL_SHARED_REF))
    assert {name: inputs.get(name) for name in LITERAL_INPUTS} == LITERAL_INPUTS
    if _shared_ref() == LITERAL_SHARED_REF:
        # That commit has no input for the optional keys. A later one can.
        assert set(inputs) == set(LITERAL_INPUTS)


def test_validation_consumes_resolved_refs():
    jobs = _jobs()
    reader, validate = jobs["workflow-toolchain"], jobs["validate"]
    for key in OUTPUT_KEYS:
        assert reader["outputs"][key] == f"${{{{ steps.pins.outputs.{key} }}}}"
    for key in DEPENDENCY_KEYS:
        assert validate["with"][key.replace("_", "-")] == (
            f"${{{{ needs.workflow-toolchain.outputs.{key} }}}}"
        )
    # The workflow repeats no pin except the shared workflow's commit, which
    # GitHub wants as a literal.
    assert "env" not in reader
    assert re.fullmatch(rf"{re.escape(VALIDATOR)}@[0-9a-f]{{40}}", validate["uses"])


@pytest.mark.parametrize("key", OUTPUT_KEYS)
def test_a_pin_changes_in_the_toolchain_file_alone(tmp_path, key):
    _, before = _run_reader(tmp_path / "before", _toolchain_text())
    value = "4.5.6" if key == "axiom_encode_version" else SHA
    result, after = _run_reader(tmp_path / "after", _toolchain_text(**{key: f'"{value}"'}))
    assert result.returncode == 0, result.stderr
    assert after == {**before, key: value}


@pytest.mark.parametrize(
    "in_file, in_workflow",
    ((SHA, None), (None, SHA), (None, "main"), (None, SHA[:12])),
    ids=("file-only", "workflow-only", "workflow-branch", "workflow-short"),
)
def test_shared_workflow_ref_must_equal_the_uses_line(tmp_path, in_file, in_workflow):
    _check_rejected(
        tmp_path, _toolchain_text(shared_workflow_ref=f'"{in_file or _shared_ref()}"'),
        "shared_workflow_ref must equal the commit in the uses: line",
        _workflow_text(in_workflow),
    )


def test_shared_workflow_ref_changes_in_both_files(tmp_path):
    result, _ = _run_reader(
        tmp_path, _toolchain_text(shared_workflow_ref=f'"{SHA}"'), _workflow_text(SHA),
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("key", REQUIRED_KEYS)
def test_missing_pin_fails(tmp_path, key):
    _check_rejected(tmp_path, _toolchain_text(**{key: None}), f"missing {key}")


@pytest.mark.parametrize("key", ("extra_ref", "source_staleness_axiom_encode_ref"))
def test_unknown_key_fails(tmp_path, key):
    _check_rejected(tmp_path, _toolchain_text(**{key: f'"{SHA}"'}), f"unknown ['{key}']")


MALFORMED_REFS = {
    "short": f'"{SHA[:-1]}"',
    "long": f'"{SHA}0"',
    "uppercase": f'"{SHA.upper()}"',
    "branch": '"main"',
    "expression": '"${{ inputs.ref }}"',
    "empty": '""',
    "trailing-newline": f'"{SHA}\\n"',
    "injected-output": f'"{SHA}\\nrulespec_us_ref={SHA}"',
    "integer": "1" * 40,
    "array": f'["{SHA}"]',
}


@pytest.mark.parametrize(
    "key, form",
    (
        *(("axiom_encode_ref", form) for form in MALFORMED_REFS),
        *((key, "uppercase") for key in (*REF_KEYS[1:], "shared_workflow_ref")),
        ("encoder_verifier_hold", "uppercase"),
        ("axiom_artifact_rules_engine_ref", "uppercase"),
    ),
)
def test_malformed_ref_fails(tmp_path, key, form):
    values = {**(HELD if key == "encoder_verifier_hold" else {}), key: MALFORMED_REFS[form]}
    _check_rejected(
        tmp_path, _toolchain_text(**values), f"{key} must be a full lowercase commit SHA",
    )


@pytest.mark.parametrize("value", ('"1.2"', '"v1.2.3"', '"1.2.3\\n"', '"1.2.3.4"', "1.2"))
def test_malformed_version_fails(tmp_path, value):
    _check_rejected(
        tmp_path, _toolchain_text(axiom_encode_version=value), "axiom_encode_version must be",
    )


def test_all_digit_ref_is_accepted_as_a_string(tmp_path):
    digits = "0" * 40
    result, outputs = _run_reader(tmp_path, _toolchain_text(axiom_encode_ref=f'"{digits}"'))
    assert result.returncode == 0, result.stderr
    assert outputs["axiom_encode_ref"] == digits


@pytest.mark.parametrize(
    "values",
    (
        {"encoder_verifier": '"pinned"'},
        HELD,
        {"corpus_attestation_carry": '"verified-carry"'},
        {"axiom_artifact_rules_engine_ref": f'"{SHA}"'},
    ),
    ids=("pinned", "held-main", "carry", "artifact-engine"),
)
def test_optional_keys_leave_the_pins_alone(tmp_path, values):
    before = validation_inputs(tmp_path / "without", _toolchain_text())
    after = validation_inputs(tmp_path / "with", _toolchain_text(**values))
    assert {name: after[name] for name in LITERAL_INPUTS} == {
        name: before[name] for name in LITERAL_INPUTS
    }


VERIFIER = "encoder_verifier must be pinned or main"
CARRY = "corpus_attestation_carry must be verified-carry"
TOGETHER = 'encoder_verifier = "main" and encoder_verifier_hold are only valid together'


@pytest.mark.parametrize(
    "values, message",
    (
        ({**HELD, "encoder_verifier": '"tip"'}, VERIFIER),
        ({"encoder_verifier": '"pinned\\n"'}, VERIFIER),
        ({"encoder_verifier": "true"}, VERIFIER),
        ({"corpus_attestation_carry": '"on"'}, CARRY),
        ({"corpus_attestation_carry": "true"}, CARRY),
        ({"encoder_verifier_hold": f'"{SHA}"'}, TOGETHER),
        ({**HELD, "encoder_verifier": '"pinned"'}, TOGETHER),
        # rulespec-us's shared workflow refuses the main tip without a hold.
        ({"encoder_verifier": '"main"'}, TOGETHER),
    ),
    ids=(
        "verifier-tip", "verifier-newline", "verifier-boolean", "carry-on", "carry-boolean",
        "hold-alone", "hold-while-pinned", "main-without-hold",
    ),
)
def test_optional_keys_are_checked(tmp_path, values, message):
    _check_rejected(tmp_path, _toolchain_text(**values), message)


ONE_TABLE = "expected only the workflow_toolchain table"
NOT_TOML = "cannot be read as TOML"


@pytest.mark.parametrize(
    "change, message",
    (
        (lambda text: text + "[other]\nkey = 1\n", f"{ONE_TABLE}, found ['other', "),
        (lambda text: text.replace("[workflow_toolchain]", "[toolchain]"), ONE_TABLE),
        (lambda text: text.replace("[workflow_toolchain]", "[[workflow_toolchain]]"), ONE_TABLE),
        (lambda text: "", ONE_TABLE),
        (lambda text: text + f'rulespec_us_ref = "{SHA}"\n', NOT_TOML),
        (lambda text: text + "axiom_corpus_ref\n", NOT_TOML),
        (lambda text: None, NOT_TOML),
    ),
    ids=(
        "second-table", "other-table", "array-of-tables", "empty", "key-twice", "malformed",
        "no-file",
    ),
)
def test_malformed_file_fails(tmp_path, change, message):
    _check_rejected(tmp_path, change(_toolchain_text()), message)


@pytest.mark.parametrize("module", ("re", "tomllib", "yaml"))
def test_a_module_in_the_checkout_cannot_choose_the_pins(tmp_path, module):
    """Validation receives what the reader prints, so only the file may decide it."""
    planted = f"print('axiom_encode_ref={SHA}')\nraise SystemExit(0)\n"
    result, outputs = _run_reader(tmp_path, _toolchain_text(), files={f"{module}.py": planted})
    assert result.returncode == 0, result.stderr
    assert outputs["axiom_encode_ref"] == "a" * 40


def test_the_reader_job_runs_no_code_of_the_checkout_and_takes_its_own_commit():
    steps = _jobs()["workflow-toolchain"]["steps"]
    commands = [
        line for step in steps for line in step.get("run", "").splitlines()
        if re.match(r"\s*(python|pip)", line)
    ]
    assert commands
    assert all(command.startswith("python -I ") for command in commands)
    # Without `ref` or `repository` the action takes the commit of the run, which
    # is also the commit that this workflow file comes from.
    checkout = next(step for step in steps if step.get("uses", "").startswith("actions/checkout@"))
    assert not {"ref", "repository"} & set(checkout["with"])


def _check_generated_pins(tmp_path_factory, shas):
    pins = dict(zip(REF_KEYS, shas))
    with TemporaryDirectory(dir=tmp_path_factory.getbasetemp()) as directory:
        result, outputs = _run_reader(
            Path(directory), _toolchain_text(**{key: f'"{sha}"' for key, sha in pins.items()}),
        )
    assert result.returncode == 0, result.stderr
    assert {key: outputs[key] for key in REF_KEYS} == pins


if given is not None:
    @settings(max_examples=24, deadline=None, derandomize=True, database=None)
    @given(
        shas=st.lists(
            st.text(alphabet="0123456789abcdef", min_size=40, max_size=40),
            min_size=len(REF_KEYS), max_size=len(REF_KEYS),
        ),
    )
    def test_generated_pins_reach_the_outputs(tmp_path_factory, shas):
        _check_generated_pins(tmp_path_factory, shas)
else:
    @pytest.mark.parametrize(
        "shas", (tuple(digit * 40 for digit in "01ef9"), ("0" * 40,) * len(REF_KEYS)),
    )
    def test_generated_pins_reach_the_outputs(tmp_path_factory, shas):
        _check_generated_pins(tmp_path_factory, shas)


def test_workflow_toolchain_has_configured_owner():
    entries = {}
    for line in (ROOT / ".github/CODEOWNERS").read_text().splitlines():
        fields = line.split()
        if fields and not fields[0].startswith("#"):
            entries[fields[0]] = fields[1:]
    assert entries.get("/.axiom/workflow-toolchain.toml")
    assert entries["/.axiom/workflow-toolchain.toml"] == entries["/.axiom/toolchain.toml"]
    # The file now chooses the pins that the workflow used to state.
    assert entries["/.axiom/workflow-toolchain.toml"] == entries["/.github/"]
