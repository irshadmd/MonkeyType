# Copyright (c) 2017-present, Facebook, Inc.
# All rights reserved.
#
# This source code is licensed under the BSD-style license found in the
# LICENSE file in the root directory of this source tree.
import _frozen_importlib
import sysconfig

import pytest

from monkeytype import config
from monkeytype.config import (
    DEFAULT_SOURCE_ENCODING,
    DefaultConfig,
    validate_encoding,
)


class TestDefaultCodeFilter:
    def test_excludes_stdlib(self):
        assert not config.default_code_filter(sysconfig.get_path.__code__)

    def test_excludes_site_packages(self):
        assert not config.default_code_filter(pytest.skip.__code__)

    def test_includes_otherwise(self):
        assert config.default_code_filter(config.default_code_filter.__wrapped__.__code__)

    def test_excludes_frozen_importlib(self):
        assert not config.default_code_filter(_frozen_importlib.spec_from_loader.__code__)

    def test_includes_stdlib_in_MONKEYTYPE_TRACE_MODULES(self, monkeypatch):
        monkeypatch.setenv('MONKEYTYPE_TRACE_MODULES', 'sysconfig')
        assert config.default_code_filter(sysconfig.get_config_vars.__code__)
        monkeypatch.delenv('MONKEYTYPE_TRACE_MODULES')


class TestSourceEncoding:
    """Tests for source_encoding configuration."""

    def test_default_encoding_is_utf8(self):
        """Default source encoding should be UTF-8."""
        assert DEFAULT_SOURCE_ENCODING == "utf-8"

    def test_default_config_returns_utf8(self):
        """DefaultConfig.source_encoding() returns UTF-8."""
        cfg = DefaultConfig()
        assert cfg.source_encoding() == "utf-8"

    def test_validate_encoding_valid(self):
        """validate_encoding accepts known encodings."""
        assert validate_encoding("utf-8") == "utf-8"
        assert validate_encoding("latin-1") == "iso8859-1"  # normalized
        assert validate_encoding("UTF-8") == "utf-8"  # case insensitive
        assert validate_encoding("ascii") == "ascii"
        assert validate_encoding("utf-8-sig") == "utf-8-sig"

    def test_validate_encoding_invalid(self):
        """validate_encoding raises LookupError for unknown encodings."""
        with pytest.raises(LookupError):
            validate_encoding("not-a-codec")
        with pytest.raises(LookupError):
            validate_encoding("fake-encoding-123")

    def test_custom_config_encoding(self):
        """Custom config can override source_encoding."""
        class Latin1Config(DefaultConfig):
            def source_encoding(self) -> str:
                return "latin-1"

        cfg = Latin1Config()
        assert cfg.source_encoding() == "latin-1"
