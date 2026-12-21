from pathlib import Path

import pytest

SETUP = Path(__file__).resolve().parents[2] / "ansible" / "setup.yml"
DEV = {"yukimiru_api_url": "https://dev.example.org/api/v1/readings"}
ALLOW = {"yukimiru_allow_unauthenticated_upload": True}
AUTH_ERROR = "valid yukimiru_ingest_token"


@pytest.mark.parametrize(
    ("config", "error"),
    [
        ({}, AUTH_ERROR),
        (ALLOW, AUTH_ERROR),
        (
            {
                **ALLOW,
                "yukimiru_api_url": "https://API.YUKIMIRU.IY0306.COM.:443/api/v1/readings",
            },
            AUTH_ERROR,
        ),
        ({"yukimiru_ingest_token": None}, AUTH_ERROR),
        ({"yukimiru_ingest_token": "  "}, AUTH_ERROR),
        ({"yukimiru_ingest_token": "=="}, AUTH_ERROR),
        ({"yukimiru_ingest_token": "test-secret\n"}, AUTH_ERROR),
        ({"yukimiru_ingest_token": "test-secret_1+/=="}, None),
        ({"yukimiru_upload_enabled": False}, None),
        (DEV, AUTH_ERROR),
        ({**DEV, **ALLOW}, None),
        ({**DEV, **ALLOW, "yukimiru_ingest_token": "test-secret!"}, AUTH_ERROR),
        ({**ALLOW, "yukimiru_api_url": ""}, "yukimiru_api_url"),
        ({**ALLOW, "yukimiru_api_url": "https://:443/api/v1/readings"}, "yukimiru_api_url"),
        (
            {"yukimiru_device_id": "", "yukimiru_ingest_token": "test-secret"},
            "yukimiru_device_id",
        ),
    ],
)
def test_upload_authentication(run_playbook, tmp_path, config, error):
    inventory = tmp_path / "inventory.ini"
    inventory.write_text("[raspberry_pi]\nlocalhost\n")
    # Invalid settings must stop even an untagged run before artifact checks.
    # For valid settings run only the validation tasks.
    tags = () if error else ("--tags", "validate_upload")
    result = run_playbook(
        SETUP,
        "--check",
        *tags,
        "--skip-tags",
        "always",
        "-v",
        inventory=inventory,
        variables={"yukimiru_wheels": [], "yukimiru_upload_enabled": True, **config},
    )

    assert "test-secret" not in result.stdout
    if error:
        assert result.returncode != 0, result.stdout
        assert error in result.stdout, result.stdout
    else:
        assert result.returncode == 0, result.stdout
