"""Use the submission gate's backward contract during generation as well."""

import importlib.util
import sys
from pathlib import Path

_path = (
    Path(__file__).resolve().parents[1]
    / "skills/flaggems-pr-submit"
    / "scripts/backward_contract.py"
)
_spec = importlib.util.spec_from_file_location("flaggems_backward_contract", _path)
_module = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _module
_spec.loader.exec_module(_module)

resolve_backward_contract = _module.resolve_backward_contract
validate_autograd_contract = _module.validate_autograd_contract
registrations = _module.registrations
