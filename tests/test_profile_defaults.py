from __future__ import annotations

import pytest

from xnatctl.cli.common import Context
from xnatctl.cli.common.profile_defaults import get_profile
from xnatctl.core.config import Config, Profile
from xnatctl.core.exceptions import NoConfigurationError


def _ctx(config: Config | None, profile_name: str | None = None) -> Context:
    ctx = Context()
    ctx.config = config
    ctx.profile_name = profile_name
    return ctx


class TestGetProfile:
    def test_returns_the_active_profile(self) -> None:
        profile = Profile(url="https://xnat.example.org")
        config = Config(profiles={"default": profile})

        assert get_profile(_ctx(config)) is profile

    def test_none_without_a_loaded_config(self) -> None:
        assert get_profile(_ctx(None)) is None

    def test_none_for_an_unknown_profile(self) -> None:
        config = Config(profiles={"default": Profile(url="https://xnat.example.org")})

        assert get_profile(_ctx(config, "other")) is None

    def test_a_config_with_no_profiles_raises(self) -> None:
        with pytest.raises(NoConfigurationError):
            get_profile(_ctx(Config()))
