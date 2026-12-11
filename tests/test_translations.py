"""Every error a flow can show has a translation, so users never see a raw key."""

import inspect
import json
import re
from pathlib import Path

import pytest

from custom_components.wrtmanager import config_flow
from custom_components.wrtmanager.config_flow import ConfigFlow, OptionsFlowHandler

TRANSLATIONS = json.loads(
    (Path(config_flow.__file__).parent / "translations" / "en.json").read_text()
)


def _errors_set_by(cls):
    """The error keys a flow class puts in errors["base"]."""
    names = re.findall(r'errors\["base"\] = (\w+)', inspect.getsource(cls))
    return {getattr(config_flow, name) for name in names}


@pytest.mark.parametrize("cls, section", [(ConfigFlow, "config"), (OptionsFlowHandler, "options")])
def test_flow_errors_are_translated(cls, section):
    errors = _errors_set_by(cls)
    missing = errors - set(TRANSLATIONS[section]["error"])
    assert not missing, f"{section}.error lacks {missing}"
