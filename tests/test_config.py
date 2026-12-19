"""Environment-driven configuration."""

import pytest

from edgewise.config import Credentials, Settings, load_env_file


def test_defaults_are_paper(tmp_path):
    """An empty environment yields a paper configuration."""
    s = Settings.from_env({}, dotenv=None)
    assert s.mode == "paper" and not s.live and s.effective_budget == 100.0


def test_live_needs_mode_budget_and_creds(tmp_path, pem):
    """Live is only effective with all three preconditions."""
    key = tmp_path / "k.pem"
    key.write_bytes(pem)
    env = {"EDGEWISE_MODE": "live", "EDGEWISE_DAILY_BUDGET": "37", "KALSHI_KEY_ID": "id", "KALSHI_PRIVATE_KEY_PATH": str(key)}
    assert Settings.from_env(dict(env), dotenv=None).live
    assert not Settings.from_env({**env, "EDGEWISE_DAILY_BUDGET": ""}, dotenv=None).live
    assert not Settings.from_env({**env, "EDGEWISE_MODE": "paper"}, dotenv=None).live
    assert not Settings.from_env({k: v for k, v in env.items() if k != "KALSHI_KEY_ID"}, dotenv=None).live


def test_inline_pem_and_missing_path(pem, tmp_path):
    """PEM contents may come from a variable; a bad path is an error."""
    c = Credentials.from_env({"KALSHI_KEY_ID": "id", "KALSHI_PRIVATE_KEY": pem.decode()})
    assert c.present
    with pytest.raises(FileNotFoundError):
        Credentials.from_env({"KALSHI_PRIVATE_KEY_PATH": str(tmp_path / "missing.pem")})


def test_bad_values_raise():
    """Malformed numbers, modes and params are rejected rather than ignored."""
    with pytest.raises(ValueError):
        Settings.from_env({"EDGEWISE_DAILY_BUDGET": "lots"}, dotenv=None)
    with pytest.raises(ValueError):
        Settings.from_env({"EDGEWISE_MODE": "yolo"}, dotenv=None)
    with pytest.raises(ValueError):
        Settings.from_env({"EDGEWISE_STRATEGY_PARAMS": "[1]"}, dotenv=None)


def test_dotenv_does_not_override(tmp_path):
    """Values already in the environment win over the file."""
    f = tmp_path / ".env"
    f.write_text("# comment\nexport A='file'\nB=\"file\"\n")
    env = {"A": "process"}
    load_env_file(f, env)
    assert env == {"A": "process", "B": "file"}


def test_signing_prefix_follows_base_url():
    """The signed path prefix comes from the configured base URL."""
    s = Settings.from_env({"KALSHI_REST_BASE": "https://demo.example/trade-api/v2/"}, dotenv=None)
    assert s.api_path_prefix == "/trade-api/v2"
