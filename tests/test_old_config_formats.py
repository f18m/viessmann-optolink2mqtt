import os
import sys

import pytest
import yamale

THIS_SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
SRC_DIR = os.path.realpath(THIS_SCRIPT_DIR + "/../src")
sys.path.append(SRC_DIR)
from optolink2mqtt.config import Config  # noqa: E402

OLD_FORMATS_DIR = os.path.realpath(THIS_SCRIPT_DIR + "/../docs/old_config_formats")


@pytest.mark.parametrize("version", range(1, Config.CONFIG_VERSION))
def test_old_format_example_conforms_to_its_schema(version):
    format_dir = os.path.join(OLD_FORMATS_DIR, f"v{version}")
    schema = yamale.make_schema(os.path.join(format_dir, "optolink2mqtt.schema.yaml"))
    data = yamale.make_data(os.path.join(format_dir, "optolink2mqtt.yaml"))
    yamale.validate(schema, data)
    assert data[0][0].get("config_version", 1) == version


@pytest.mark.parametrize("version", range(1, Config.CONFIG_VERSION))
def test_old_format_example_is_refused_with_a_pointer_to_the_upgrade_tool(version):
    with pytest.raises(ValueError, match=f"config_version {version}") as e:
        Config().load(
            os.path.join(OLD_FORMATS_DIR, f"v{version}", "optolink2mqtt.yaml")
        )
    assert Config.CONFIG_UPGRADE_URL in str(e.value)
