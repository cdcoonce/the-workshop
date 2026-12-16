"""``teeth_check.py --all-anchors`` finds the specs this repo's gate finds (#1371)."""

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CHECKER = REPO_ROOT / "plugins/workbench/skills/detector-teeth-check/scripts/teeth_check.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_all_anchors_discovery_matches_check_teeth_anchors_find_specs() -> None:
    teeth = _load("teeth_check_agreement", CHECKER)
    gate = _load("check_teeth_anchors_agreement", REPO_ROOT / "scripts/check_teeth_anchors.py")
    expected = sorted(p.relative_to(REPO_ROOT).as_posix() for p in gate.find_specs(REPO_ROOT))
    assert expected, "this repository tracks teeth specs"
    specs, skipped = teeth._discover_specs(REPO_ROOT)
    assert specs == expected
    assert skipped == []
