"""Filesystem layout and publication for saved benchmark runs."""
import json
import re
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RUN_ROOTS = (ROOT / "baseline/runs", ROOT / "prism/runs", ROOT / "integration/tinyagent/runs",
             ROOT / "integration/pi/runs")
ARTIFACTS = ("results.json", "trace.jsonl")


def model_folder(model):
    """Get a filesystem-safe directory name for a model identifier."""
    label = re.sub(r"[^a-z0-9._-]+", "-", model.lower()).strip(".-")[:60].rstrip(".") or "model"
    reserved = re.fullmatch(r"con|prn|aux|nul|(?:com|lpt)[0-9]", label.partition(".")[0])
    return f"model-{label}" if reserved or label in {"archive", "history"} else label


def check_model_folder(directory, model):
    for summary in directory.glob("*/results.json"):
        if summary.parent.name.lower() in {"archive", "history"} or summary.parent.name.startswith("."):
            continue
        try:
            stored_model = json.loads(summary.read_text(encoding="utf-8"))["run"]["model"]
        except (KeyError, TypeError, ValueError):
            raise RuntimeError(f"Could not identify the saved model in {summary}") from None
        if stored_model != model:
            raise RuntimeError(f"{directory} contains results for {stored_model}. Choose a different --output-dir.")


def _replace_artifacts(staged, output):
    # A Windows rename retains the source ACL. Copy into the destination first
    # so neither the new files nor a rollback retain the private staging ACL.
    publish = output / ".publish"
    publish.mkdir()
    try:
        backup = publish / "previous"
        backup.mkdir()
        for name in ARTIFACTS:
            shutil.copyfile(staged / name, publish / name)
            current = output / name
            if current.exists():
                shutil.copy2(current, backup / name)
        updated = []
        try:
            for name in ARTIFACTS:
                (publish / name).replace(output / name)
                updated.append(name)
        except OSError:
            for name in reversed(updated):
                previous = backup / name
                if previous.is_file():
                    previous.replace(output / name)
                else:
                    (output / name).unlink()
            raise
    finally:
        shutil.rmtree(publish)


def _publish_run(staged, output, model):
    lock_dir = output.parent if model is not None else output
    lock_dir.mkdir(exist_ok=True)
    lock = lock_dir / ".run-publish.lock"
    lock.touch(exist_ok=False)
    try:
        if model is not None:
            check_model_folder(lock_dir, model)
        output.mkdir(exist_ok=True)
        _replace_artifacts(staged, output)
    finally:
        lock.unlink()


@contextmanager
def run_destination(output, *, force, model=None):
    if not force:
        yield output
        return
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".run-stage-") as directory:
        staged = Path(directory) / "run"
        yield staged
        _publish_run(staged, output, model)


def _has_run(directory):
    return all((directory / name).is_file() for name in ARTIFACTS)


def run_directories(directory):
    """Yield a run export or the current runs under a model or runner directory."""
    if _has_run(directory):
        yield directory
        return
    if not directory.is_dir():
        return
    for child in sorted(directory.iterdir()):
        if not child.is_dir() or child.name.lower() in {"archive", "history"} or child.name.startswith("."):
            continue
        if _has_run(child):
            yield child
        else:
            for grandchild in sorted(child.iterdir()):
                if (grandchild.name.lower() not in {"archive", "history"} and not grandchild.name.startswith(".")
                        and _has_run(grandchild)):
                    yield grandchild


def read_run(directory):
    results = json.loads((directory / "results.json").read_text(encoding="utf-8"))
    spans = [json.loads(line) for line in (directory / "trace.jsonl").read_text(encoding="utf-8").splitlines()
             if line.strip()]
    return results, spans
