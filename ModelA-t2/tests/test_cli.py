# Copyright (c) 2017-present, Facebook, Inc.
# All rights reserved.
#
# This source code is licensed under the BSD-style license found in the
# LICENSE file in the root directory of this source tree.
from contextlib import contextmanager
import codecs
import io
import os
import os.path
import pytest
import sqlite3
import sys
import tempfile
import textwrap
from typing import Iterator

from unittest import mock

from libcst import parse_module
from libcst.codemod.visitors import ImportItem

from monkeytype import cli
from monkeytype.config import DefaultConfig
from monkeytype.db.sqlite import (
    create_call_trace_table,
    SQLiteStore,
    )
from monkeytype.exceptions import MonkeyTypeError
from monkeytype.tracing import CallTrace
from monkeytype.typing import NoneType

from .testmodule import Foo
from .test_tracing import trace_calls


def func_foo():
    Foo(arg1='string', arg2=1)


def func(a, b):
    pass


def func2(a, b):
    pass


def func_anno(a: int, b: str) -> None:
    pass


def func_anno2(a: str, b: str) -> None:
    pass


def super_long_function_with_long_params(
    long_param1: str,
    long_param2: str,
    long_param3: str,
    long_param4: str,
    long_param5: str,
) -> None:
    pass


class LoudContextConfig(DefaultConfig):
    @contextmanager
    def cli_context(self, command: str) -> Iterator[None]:
        print(f"IN SETUP: {command}")
        yield
        print(f"IN TEARDOWN: {command}")


@pytest.fixture
def store_data():
    with tempfile.NamedTemporaryFile(prefix='monkeytype_tests') as db_file:
        conn = sqlite3.connect(db_file.name)
        create_call_trace_table(conn)
        with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
            yield SQLiteStore(conn), db_file


@pytest.fixture
def store(store_data):
    store, __ = store_data
    yield store


@pytest.fixture
def db_file(store_data):
    __, db_file = store_data
    yield db_file


@pytest.fixture
def stdout():
    return io.StringIO()


@pytest.fixture
def stderr():
    return io.StringIO()


def test_generate_stub(store, db_file, stdout, stderr):
    traces = [
        CallTrace(func, {'a': int, 'b': str}, NoneType),
        CallTrace(func2, {'a': int, 'b': int}, NoneType),
    ]
    store.add(traces)
    ret = cli.main(['stub', func.__module__], stdout, stderr)
    expected = """def func(a: int, b: str) -> None: ...


def func2(a: int, b: int) -> None: ...
"""
    assert stdout.getvalue() == expected
    assert stderr.getvalue() == ''
    assert ret == 0


def test_print_stub_ignore_existing_annotations(store, db_file, stdout, stderr):
    traces = [
        CallTrace(func_anno, {'a': int, 'b': int}, int),
    ]
    store.add(traces)
    with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
        ret = cli.main(['stub', func.__module__, '--ignore-existing-annotations'],
                       stdout, stderr)
    expected = """def func_anno(a: int, b: int) -> int: ...
"""
    assert stdout.getvalue() == expected
    assert stderr.getvalue() == ''
    assert ret == 0


def test_get_diff(store, db_file, stdout, stderr):
    traces = [
        CallTrace(func_anno, {'a': int, 'b': int}, int),
        CallTrace(func_anno2, {'a': str, 'b': str}, None),
    ]
    store.add(traces)
    with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
        ret = cli.main(['stub', func.__module__, '--diff'], stdout, stderr)
    expected = """- def func_anno(a: int, b: str) -> None: ...
?                          ^ -     ^^ ^
+ def func_anno(a: int, b: int) -> int: ...
?                          ^^      ^ ^
"""
    assert stdout.getvalue() == expected
    assert stderr.getvalue() == ''
    assert ret == 0


def test_get_diff2(store, db_file, stdout, stderr):
    traces = [
        CallTrace(super_long_function_with_long_params, {
            'long_param1': str,
            'long_param2': str,
            'long_param3': int,
            'long_param4': str,
            'long_param5': int,
        }, None),
        CallTrace(func_anno, {'a': int, 'b': int}, int),
    ]
    store.add(traces)
    with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
        ret = cli.main(['stub', func.__module__, '--diff'], stdout, stderr)
    expected = """- def func_anno(a: int, b: str) -> None: ...
?                          ^ -     ^^ ^
+ def func_anno(a: int, b: int) -> int: ...
?                          ^^      ^ ^


  def super_long_function_with_long_params(
      long_param1: str,
      long_param2: str,
-     long_param3: str,
?                  ^ -
+     long_param3: int,
?                  ^^
      long_param4: str,
-     long_param5: str
?                  ^ -
+     long_param5: int
?                  ^^
  ) -> None: ...
"""
    assert stdout.getvalue() == expected
    assert stderr.getvalue() == ''
    assert ret == 0


@pytest.mark.parametrize(
    "encoding,strategy,expected_in_output",
    [
        ("utf-8", "replicate", "def func(a: int, b: str)"),
        ("utf-8", "ignore", "def func(a: int, b: str)"),
        ("latin-1", "replicate", "def func(a: int, b: str)"),
        ("latin-1", "ignore", "def func(a: int, b: str)"),
    ],
)
def test_encoding_with_annotation_strategies(
    store, db_file, stdout, stderr, encoding, strategy, expected_in_output
):
    """Test encoding works with different annotation strategies."""
    src = f"# -*- coding: {encoding} -*-\ndef func(a, b):\n    return a + b\n"
    with tempfile.TemporaryDirectory(prefix='monkeytype_matrix') as tempdir:
        module = f'matrix_module_{encoding.replace("-", "_")}_{strategy}'
        src_path = os.path.join(tempdir, module + '.py')
        with open(src_path, 'w', encoding=encoding) as f:
            f.write(src)
        with mock.patch('sys.path', sys.path + [tempdir]):
            import importlib
            mod = importlib.import_module(module)
            traces = [CallTrace(mod.func, {'a': int, 'b': str}, str)]
            store.add(traces)
            args = ['apply', '--encoding', encoding, module]
            if strategy == 'ignore':
                args.insert(1, '--ignore-existing-annotations')
            with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
                ret = cli.main(args, stdout, stderr)
            del sys.modules[module]
    assert ret == 0
    assert expected_in_output in stdout.getvalue()


class TestEncodingErrorMessages:
    """Tests for improved encoding error messages."""

    def test_error_includes_file_path(self, store, db_file, stdout, stderr):
        """Error message should include the file path."""
        src = "def func():\n    x = '\xe9'\n    return x\n"
        src_bytes = src.encode('latin-1')
        with tempfile.TemporaryDirectory(prefix='monkeytype_err') as tempdir:
            module = 'err_path_module'
            src_path = os.path.join(tempdir, module + '.py')
            with open(src_path, 'wb') as f:
                f.write(b'# -*- coding: latin-1 -*-\n' + src_bytes)
            with mock.patch('sys.path', sys.path + [tempdir]):
                import importlib
                mod = importlib.import_module(module)
                traces = [CallTrace(mod.func, {}, str)]
                store.add(traces)
                with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
                    ret = cli.main(['apply', module], stdout, stderr)
                del sys.modules[module]
        assert ret == 1
        err_output = stderr.getvalue()
        assert src_path in err_output or module in err_output

    def test_error_includes_byte_position(self, store, db_file, stdout, stderr):
        """Error message should include byte position of the error."""
        src = "def func():\n    x = '\xe9'\n    return x\n"
        src_bytes = src.encode('latin-1')
        with tempfile.TemporaryDirectory(prefix='monkeytype_byte') as tempdir:
            module = 'err_byte_module'
            src_path = os.path.join(tempdir, module + '.py')
            with open(src_path, 'wb') as f:
                f.write(b'# -*- coding: latin-1 -*-\n' + src_bytes)
            with mock.patch('sys.path', sys.path + [tempdir]):
                import importlib
                mod = importlib.import_module(module)
                traces = [CallTrace(mod.func, {}, str)]
                store.add(traces)
                with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
                    ret = cli.main(['apply', module], stdout, stderr)
                del sys.modules[module]
        assert ret == 1
        err_output = stderr.getvalue()
        assert 'byte' in err_output.lower()

    def test_error_suggests_encoding_flag(self, store, db_file, stdout, stderr):
        """Error message should suggest using --encoding."""
        src = "def func():\n    x = '\xe9'\n    return x\n"
        src_bytes = src.encode('latin-1')
        with tempfile.TemporaryDirectory(prefix='monkeytype_suggest') as tempdir:
            module = 'err_suggest_module'
            src_path = os.path.join(tempdir, module + '.py')
            with open(src_path, 'wb') as f:
                f.write(b'# -*- coding: latin-1 -*-\n' + src_bytes)
            with mock.patch('sys.path', sys.path + [tempdir]):
                import importlib
                mod = importlib.import_module(module)
                traces = [CallTrace(mod.func, {}, str)]
                store.add(traces)
                with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
                    ret = cli.main(['apply', module], stdout, stderr)
                del sys.modules[module]
        assert ret == 1
        err_output = stderr.getvalue()
        assert '--encoding' in err_output

    def test_error_mentions_solutions(self, store, db_file, stdout, stderr):
        """Error message should list possible solutions."""
        src = "def func():\n    x = '\xe9'\n    return x\n"
        src_bytes = src.encode('latin-1')
        with tempfile.TemporaryDirectory(prefix='monkeytype_sol') as tempdir:
            module = 'err_solutions_module'
            src_path = os.path.join(tempdir, module + '.py')
            with open(src_path, 'wb') as f:
                f.write(b'# -*- coding: latin-1 -*-\n' + src_bytes)
            with mock.patch('sys.path', sys.path + [tempdir]):
                import importlib
                mod = importlib.import_module(module)
                traces = [CallTrace(mod.func, {}, str)]
                store.add(traces)
                with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
                    ret = cli.main(['apply', module], stdout, stderr)
                del sys.modules[module]
        assert ret == 1
        err_output = stderr.getvalue()
        assert 'solution' in err_output.lower() or 'Possible' in err_output


class TestApplyAllCommand:
    """Tests for the apply-all command."""

    def test_apply_all_basic(self, store, db_file, stdout, stderr):
        """apply-all should process all modules with traces."""
        with tempfile.TemporaryDirectory(prefix='monkeytype_all') as tempdir:
            # Create two modules
            mod1_src = "def func1(x):\n    return x\n"
            mod2_src = "def func2(y):\n    return y\n"

            for name, src in [('mod_all_1', mod1_src), ('mod_all_2', mod2_src)]:
                src_path = os.path.join(tempdir, name + '.py')
                with open(src_path, 'w', encoding='utf-8') as f:
                    f.write(src)

            with mock.patch('sys.path', sys.path + [tempdir]):
                import importlib
                mod1 = importlib.import_module('mod_all_1')
                mod2 = importlib.import_module('mod_all_2')
                traces = [
                    CallTrace(mod1.func1, {'x': int}, int),
                    CallTrace(mod2.func2, {'y': str}, str),
                ]
                store.add(traces)
                with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
                    ret = cli.main(['apply-all'], stdout, stderr)
                del sys.modules['mod_all_1']
                del sys.modules['mod_all_2']

        assert ret == 0
        err_output = stderr.getvalue()
        assert 'Applied stubs to mod_all_1' in err_output
        assert 'Applied stubs to mod_all_2' in err_output
        assert '2 applied' in err_output

    def test_apply_all_skip_invalid_encoding(self, store, db_file, stdout, stderr):
        """apply-all --skip-invalid-encoding should skip bad files."""
        with tempfile.TemporaryDirectory(prefix='monkeytype_skip') as tempdir:
            # Create one valid UTF-8 module and one invalid
            good_src = "def good_func(x):\n    return x\n"
            bad_src = "# -*- coding: latin-1 -*-\ndef bad_func():\n    return '\xe9'\n"

            good_path = os.path.join(tempdir, 'good_skip_mod.py')
            bad_path = os.path.join(tempdir, 'bad_skip_mod.py')

            with open(good_path, 'w', encoding='utf-8') as f:
                f.write(good_src)
            with open(bad_path, 'wb') as f:
                f.write(bad_src.encode('latin-1'))

            with mock.patch('sys.path', sys.path + [tempdir]):
                import importlib
                good_mod = importlib.import_module('good_skip_mod')
                bad_mod = importlib.import_module('bad_skip_mod')
                traces = [
                    CallTrace(good_mod.good_func, {'x': int}, int),
                    CallTrace(bad_mod.bad_func, {}, str),
                ]
                store.add(traces)
                with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
                    ret = cli.main(['apply-all', '--skip-invalid-encoding'], stdout, stderr)
                del sys.modules['good_skip_mod']
                del sys.modules['bad_skip_mod']

        assert ret == 0
        err_output = stderr.getvalue()
        assert 'Skipping bad_skip_mod' in err_output
        assert '1 applied' in err_output
        assert '1 skipped' in err_output

    def test_apply_all_without_skip_fails_on_bad_encoding(self, store, db_file, stdout, stderr):
        """apply-all without --skip-invalid-encoding should fail on bad files."""
        with tempfile.TemporaryDirectory(prefix='monkeytype_noskip') as tempdir:
            bad_src = "# -*- coding: latin-1 -*-\ndef bad_func():\n    return '\xe9'\n"
            bad_path = os.path.join(tempdir, 'bad_noskip_mod.py')
            with open(bad_path, 'wb') as f:
                f.write(bad_src.encode('latin-1'))

            with mock.patch('sys.path', sys.path + [tempdir]):
                import importlib
                bad_mod = importlib.import_module('bad_noskip_mod')
                traces = [CallTrace(bad_mod.bad_func, {}, str)]
                store.add(traces)
                with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
                    ret = cli.main(['apply-all'], stdout, stderr)
                del sys.modules['bad_noskip_mod']

        assert ret == 1
        assert 'ERROR' in stderr.getvalue()

    def test_apply_all_no_modules(self, store, db_file, stdout, stderr):
        """apply-all with no traced modules should report appropriately."""
        with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
            ret = cli.main(['apply-all'], stdout, stderr)
        assert ret == 0
        assert 'No modules with traces found' in stderr.getvalue()

    def test_apply_all_with_encoding(self, store, db_file, stdout, stderr):
        """apply-all should respect --encoding flag."""
        with tempfile.TemporaryDirectory(prefix='monkeytype_enc_all') as tempdir:
            # Create a Latin-1 encoded module
            src = "# -*- coding: latin-1 -*-\ndef enc_func():\n    return '\xe9'\n"
            src_path = os.path.join(tempdir, 'enc_all_mod.py')
            with open(src_path, 'wb') as f:
                f.write(src.encode('latin-1'))

            with mock.patch('sys.path', sys.path + [tempdir]):
                import importlib
                mod = importlib.import_module('enc_all_mod')
                traces = [CallTrace(mod.enc_func, {}, str)]
                store.add(traces)
                with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
                    ret = cli.main(['apply-all', '--encoding', 'latin-1'], stdout, stderr)
                del sys.modules['enc_all_mod']

        assert ret == 0
        assert '1 applied' in stderr.getvalue()

    def test_apply_all_summary_format(self, store, db_file, stdout, stderr):
        """apply-all should print a clear summary."""
        with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
            cli.main(['apply-all'], stdout, stderr)
        # Even with no modules, should have some output
        assert 'Summary' in stderr.getvalue() or 'No modules' in stderr.getvalue()

def test_display_list_of_modules(store, db_file, stdout, stderr):
    traces = [
        CallTrace(func, {'a': int, 'b': str}, NoneType),
    ]
    store.add(traces)
    with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
        ret = cli.main(['list-modules'], stdout, stderr)

    expected = ""
    assert stderr.getvalue() == expected
    expected = "tests.test_cli\n"
    assert stdout.getvalue() == expected
    assert ret == 0


def test_display_list_of_modules_no_modules(store, db_file, stdout, stderr):
    with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
        ret = cli.main(['list-modules'], stdout, stderr)
    expected = ""
    assert stderr.getvalue() == expected
    expected = "\n"
    assert stdout.getvalue() == expected
    assert ret == 0


def test_display_sample_count(stderr):
    traces = [
        CallTrace(func, {'a': int, 'b': str}, NoneType),
        CallTrace(func, {'a': str, 'b': str}, NoneType),
        CallTrace(func2, {'a': str, 'b': int}, NoneType),
        CallTrace(func2, {'a': int, 'b': str}, NoneType),
        CallTrace(func2, {'a': str, 'b': int}, NoneType)
    ]
    cli.display_sample_count(traces, stderr)
    expected = """Annotation for tests.test_cli.func based on 2 call trace(s).
Annotation for tests.test_cli.func2 based on 3 call trace(s).
"""
    assert stderr.getvalue() == expected


def test_display_sample_count_from_cli(store, db_file, stdout, stderr):
    traces = [
        CallTrace(func, {'a': int, 'b': str}, NoneType),
        CallTrace(func2, {'a': int, 'b': int}, NoneType),
    ]
    store.add(traces)
    with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
        ret = cli.main(['stub', func.__module__, '--sample-count'], stdout, stderr)
    expected = """Annotation for tests.test_cli.func based on 1 call trace(s).
Annotation for tests.test_cli.func2 based on 1 call trace(s).
"""
    assert stderr.getvalue() == expected
    assert ret == 0


def test_quiet_failed_traces(store, db_file, stdout, stderr):
    traces = [
        CallTrace(func, {'a': int, 'b': str}, NoneType),
        CallTrace(func2, {'a': int, 'b': int}, NoneType),
    ]
    store.add(traces)
    with mock.patch("monkeytype.encoding.CallTraceRow.to_trace", side_effect=MonkeyTypeError("the-trace")):
        ret = cli.main(['stub', func.__module__], stdout, stderr)
    assert "2 traces failed to decode" in stderr.getvalue()
    assert ret == 0


def test_verbose_failed_traces(store, db_file, stdout, stderr):
    traces = [
        CallTrace(func, {'a': int, 'b': str}, NoneType),
        CallTrace(func2, {'a': int, 'b': int}, NoneType),
    ]
    store.add(traces)
    with mock.patch("monkeytype.encoding.CallTraceRow.to_trace", side_effect=MonkeyTypeError("the-trace")):
        ret = cli.main(['-v', 'stub', func.__module__], stdout, stderr)
    assert "WARNING: Failed decoding trace: the-trace" in stderr.getvalue()
    assert ret == 0


def test_cli_context_manager_activated(capsys, stdout, stderr):
    ret = cli.main(['-c', f'{__name__}:LoudContextConfig()', 'stub', 'some.module'], stdout, stderr)
    out, err = capsys.readouterr()
    assert out == "IN SETUP: stub\nIN TEARDOWN: stub\n"
    assert err == ""
    assert ret == 0


def test_pathlike_parameter(store, db_file, capsys, stdout, stderr):
    with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
        with pytest.raises(SystemExit):
            cli.main(['stub', 'test/foo.py:bar'], stdout, stderr)
        out, err = capsys.readouterr()
        assert "test/foo.py does not look like a valid Python import path" in err


def test_toplevel_filename_parameter(store, db_file, stdout, stderr):
    filename = 'foo.py'
    with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
        orig_exists = os.path.exists

        def side_effect(x):
            return True if x == filename else orig_exists(x)
        with mock.patch('os.path.exists', side_effect=side_effect) as mock_exists:
            ret = cli.main(['stub', filename], stdout, stderr)
            mock_exists.assert_called_with(filename)
        err_msg = f"No traces found for {filename}; did you pass a filename instead of a module name? " \
                  f"Maybe try just '{os.path.splitext(filename)[0]}'.\n"
        assert stderr.getvalue() == err_msg
        assert stdout.getvalue() == ''
        assert ret == 0


@pytest.mark.usefixtures("collector")
def test_apply_stub_init(store, db_file, stdout, stderr, collector):
    """Regression test for applying stubs to testmodule/__init__.py style module layout"""
    with trace_calls(collector, max_typed_dict_size=0):
        func_foo()

    store.add(collector.traces)

    with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
        ret = cli.main(['apply', Foo.__module__], stdout, stderr)

    assert ret == 0
    assert 'def __init__(self, arg1: str, arg2: int) -> None:' in stdout.getvalue()


def test_apply_stub_file_with_spaces(store, db_file, stdout, stderr):
    """Regression test for applying a stub to a filename containing spaces"""
    src = """
def my_test_function(a, b):
  return a + b
"""
    with tempfile.TemporaryDirectory(prefix='monkey type') as tempdir:
        module = 'my_test_module'
        src_path = os.path.join(tempdir, module + '.py')
        with open(src_path, 'w+') as f:
            f.write(src)
        with mock.patch('sys.path', sys.path + [tempdir]):
            import my_test_module as mtm
            traces = [CallTrace(mtm.my_test_function, {'a': int, 'b': str}, NoneType)]
            store.add(traces)
            with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
                ret = cli.main(['apply', 'my_test_module'], stdout, stderr)
    assert ret == 0
    assert 'warning:' not in stdout.getvalue()


def test_apply_stub_using_libcst():
    source = """
        def my_test_function(a, b):
          return True

        def has_return_type(a, b) -> bool:
          return True

        def uses_forward_ref(d):
          return None

        def no_stub(a):
          return True

        def uses_union(d):
          return None
    """
    stub = """
        from mypy_extensions import TypedDict
        from typing import Union
        def my_test_function(a: int, b: str) -> bool: ...

        def has_return_type(a: int, b: int) -> bool: ...

        def uses_forward_ref(d: 'Foo') -> None: ...

        def uses_union(d: Union[int, bool]) -> None: ...

        class Foo: ...

        class Movie(TypedDict):
          name: str
          year: int
    """
    expected = """
        from mypy_extensions import TypedDict
        from typing import Union

        class Foo: ...

        class Movie(TypedDict):
          name: str
          year: int

        def my_test_function(a: int, b: str) -> bool:
          return True

        def has_return_type(a: int, b: int) -> bool:
          return True

        def uses_forward_ref(d: 'Foo') -> None:
          return None

        def no_stub(a):
          return True

        def uses_union(d: Union[int, bool]) -> None:
          return None
    """
    assert cli.apply_stub_using_libcst(
        textwrap.dedent(stub),
        textwrap.dedent(source),
        overwrite_existing_annotations=False,
    ) == textwrap.dedent(expected)


def test_apply_stub_using_libcst__exception(stdout, stderr):
    erroneous_source = """
        def my_test_function(
    """
    stub = """
        def my_test_function(a: int, b: str) -> bool: ...
    """
    with pytest.raises(cli.HandlerError):
        cli.apply_stub_using_libcst(
            textwrap.dedent(stub),
            textwrap.dedent(erroneous_source),
            overwrite_existing_annotations=False,
        )


def test_apply_stub_using_libcst__overwrite_existing_annotations():
    source = """
        def has_annotations(x: int) -> str:
          return 1 in x
    """
    stub = """
        from typing import List
        def has_annotations(x: List[int]) -> bool: ...
    """
    expected = """
        from typing import List

        def has_annotations(x: List[int]) -> bool:
          return 1 in x
    """
    assert cli.apply_stub_using_libcst(
        textwrap.dedent(stub),
        textwrap.dedent(source),
        overwrite_existing_annotations=True,
    ) == textwrap.dedent(expected)


def test_apply_stub_using_libcst__confine_new_imports_in_type_checking_block():
    source = """
        def spoof(x):
            return x.get_some_object()
    """
    stub = """
        from some.module import (
            AnotherObject,
            SomeObject,
        )

        def spoof(x: AnotherObject) -> SomeObject: ...
    """
    expected = """
        from __future__ import annotations
        from typing import TYPE_CHECKING

        if TYPE_CHECKING:
            from some.module import AnotherObject, SomeObject

        def spoof(x: AnotherObject) -> SomeObject:
            return x.get_some_object()
    """

    assert cli.apply_stub_using_libcst(
        textwrap.dedent(stub),
        textwrap.dedent(source),
        overwrite_existing_annotations=True,
        confine_new_imports_in_type_checking_block=True,
    ) == textwrap.dedent(expected)


def test_get_newly_imported_items():
    source = """
        import q
        from x import Y
    """
    stub = """
        from a import (
            B,
            C,
        )
        import d
        import q, w, e
        from x import (
            Y,
            Z,
        )
        import z as t
    """
    expected = {
        ImportItem('a', 'B'),
        ImportItem('a', 'C'),
        ImportItem('d'),
        ImportItem('w'),
        ImportItem('e'),
        ImportItem('x', 'Z'),
        ImportItem('z', None, 't'),
    }

    assert expected == set(cli.get_newly_imported_items(
        parse_module(textwrap.dedent(stub)),
        parse_module(textwrap.dedent(source)),
    ))


class TestEncodingSupport:
    """Tests for source file encoding configuration (issue #341)."""

    def test_apply_utf8_file_default_encoding(self, store, db_file, stdout, stderr):
        """UTF-8 files work by default without specifying encoding."""
        src = "# -*- coding: utf-8 -*-\ndef greet(name):\n    return f'Hello, {name}!'\n"
        with tempfile.TemporaryDirectory(prefix='monkeytype_utf8') as tempdir:
            module = 'utf8_module'
            src_path = os.path.join(tempdir, module + '.py')
            with open(src_path, 'w', encoding='utf-8') as f:
                f.write(src)
            with mock.patch('sys.path', sys.path + [tempdir]):
                import importlib
                mod = importlib.import_module(module)
                traces = [CallTrace(mod.greet, {'name': str}, str)]
                store.add(traces)
                with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
                    ret = cli.main(['apply', module], stdout, stderr)
                # Cleanup imported module
                del sys.modules[module]
        assert ret == 0
        assert 'def greet(name: str) -> str:' in stdout.getvalue()

    def test_apply_latin1_file_with_encoding_flag(self, store, db_file, stdout, stderr):
        """Latin-1 encoded files work when --encoding latin-1 is specified."""
        # Use a character that's valid in Latin-1 but not in UTF-8 when raw
        src = "# -*- coding: latin-1 -*-\ndef greet(name):\n    # Héllo with accent\n    return name\n"
        src_bytes = src.encode('latin-1')
        with tempfile.TemporaryDirectory(prefix='monkeytype_latin1') as tempdir:
            module = 'latin1_module'
            src_path = os.path.join(tempdir, module + '.py')
            with open(src_path, 'wb') as f:
                f.write(src_bytes)
            with mock.patch('sys.path', sys.path + [tempdir]):
                import importlib
                mod = importlib.import_module(module)
                traces = [CallTrace(mod.greet, {'name': str}, str)]
                store.add(traces)
                with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
                    ret = cli.main(['apply', '--encoding', 'latin-1', module], stdout, stderr)
                del sys.modules[module]
            assert ret == 0
            assert 'def greet(name: str) -> str:' in stdout.getvalue()
            # Verify file was written back in latin-1
            with open(src_path, 'rb') as f:
                written_bytes = f.read()
            assert 'Héllo'.encode('latin-1') in written_bytes

    def test_apply_latin1_file_fails_without_encoding(self, store, db_file, stdout, stderr):
        """Latin-1 file with non-UTF-8 bytes fails with helpful error when no encoding specified."""
        # Create a file with bytes invalid in UTF-8
        src = "def func():\n    x = '\xe9'\n    return x\n"  # \xe9 is 'é' in latin-1
        src_bytes = src.encode('latin-1')
        with tempfile.TemporaryDirectory(prefix='monkeytype_latin1_fail') as tempdir:
            module = 'latin1_fail_module'
            src_path = os.path.join(tempdir, module + '.py')
            # Write with explicit encoding declaration so Python can import it
            with open(src_path, 'wb') as f:
                f.write(b'# -*- coding: latin-1 -*-\n' + src_bytes)
            with mock.patch('sys.path', sys.path + [tempdir]):
                import importlib
                mod = importlib.import_module(module)
                traces = [CallTrace(mod.func, {}, str)]
                store.add(traces)
                with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
                    ret = cli.main(['apply', module], stdout, stderr)
                del sys.modules[module]
        assert ret == 1
        err_output = stderr.getvalue()
        assert 'ERROR:' in err_output
        # Check that error message includes file path
        assert 'latin1_fail_module' in err_output or src_path in err_output
        # Check that error message suggests --encoding
        assert '--encoding' in err_output
        # Check that error message suggests --skip-encoding-errors
        assert '--skip-encoding-errors' in err_output

    def test_skip_encoding_errors_skips_bad_file(self, store, db_file, stdout, stderr):
        """--skip-encoding-errors skips files that can't be decoded and prints warning."""
        src = "def func():\n    x = '\xe9'\n    return x\n"
        src_bytes = src.encode('latin-1')
        with tempfile.TemporaryDirectory(prefix='monkeytype_skip') as tempdir:
            module = 'skip_module'
            src_path = os.path.join(tempdir, module + '.py')
            with open(src_path, 'wb') as f:
                f.write(b'# -*- coding: latin-1 -*-\n' + src_bytes)
            with mock.patch('sys.path', sys.path + [tempdir]):
                import importlib
                mod = importlib.import_module(module)
                traces = [CallTrace(mod.func, {}, str)]
                store.add(traces)
                with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
                    ret = cli.main(['apply', '--skip-encoding-errors', module], stdout, stderr)
                del sys.modules[module]
        # Should succeed (return 0) because we're skipping errors
        assert ret == 0
        # Should print a warning
        err_output = stderr.getvalue()
        assert 'WARNING:' in err_output
        assert 'Skipping' in err_output
        # stdout should be empty since the file was skipped
        assert stdout.getvalue() == ''

    def test_skip_encoding_errors_with_valid_file(self, store, db_file, stdout, stderr):
        """--skip-encoding-errors has no effect on valid files."""
        src = "def greet(name):\n    return f'Hello, {name}!'\n"
        with tempfile.TemporaryDirectory(prefix='monkeytype_skip_valid') as tempdir:
            module = 'skip_valid_module'
            src_path = os.path.join(tempdir, module + '.py')
            with open(src_path, 'w', encoding='utf-8') as f:
                f.write(src)
            with mock.patch('sys.path', sys.path + [tempdir]):
                import importlib
                mod = importlib.import_module(module)
                traces = [CallTrace(mod.greet, {'name': str}, str)]
                store.add(traces)
                with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
                    ret = cli.main(['apply', '--skip-encoding-errors', module], stdout, stderr)
                del sys.modules[module]
        assert ret == 0
        assert 'def greet(name: str) -> str:' in stdout.getvalue()
        # No warning should be printed
        assert 'WARNING:' not in stderr.getvalue()

    def test_invalid_encoding_fails_fast(self, store, db_file, stdout, stderr):
        """Invalid encoding name fails immediately with clear error."""
        with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
            ret = cli.main(['apply', '--encoding', 'not-a-real-encoding', 'some.module'], stdout, stderr)
        assert ret == 1
        assert "Unknown encoding: 'not-a-real-encoding'" in stderr.getvalue()

    def test_apply_empty_file(self, store, db_file, stdout, stderr):
        """Empty files can be read and written without error."""
        with tempfile.TemporaryDirectory(prefix='monkeytype_empty') as tempdir:
            module = 'empty_module'
            src_path = os.path.join(tempdir, module + '.py')
            with open(src_path, 'w', encoding='utf-8') as f:
                f.write('')
            with mock.patch('sys.path', sys.path + [tempdir]):
                with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
                    # No traces, so should just report no traces found
                    ret = cli.main(['apply', module], stdout, stderr)
        # No traces means it won't try to apply, but should not crash
        assert ret == 0
        assert 'No traces found' in stderr.getvalue()

    def test_apply_file_with_bom(self, store, db_file, stdout, stderr):
        """Files with UTF-8 BOM are handled correctly."""
        src = "def hello():\n    return 'world'\n"
        with tempfile.TemporaryDirectory(prefix='monkeytype_bom') as tempdir:
            module = 'bom_module'
            src_path = os.path.join(tempdir, module + '.py')
            with open(src_path, 'wb') as f:
                f.write(codecs.BOM_UTF8 + src.encode('utf-8'))
            with mock.patch('sys.path', sys.path + [tempdir]):
                import importlib
                mod = importlib.import_module(module)
                traces = [CallTrace(mod.hello, {}, str)]
                store.add(traces)
                with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
                    ret = cli.main(['apply', '--encoding', 'utf-8-sig', module], stdout, stderr)
                del sys.modules[module]
        assert ret == 0
        assert 'def hello() -> str:' in stdout.getvalue()

    def test_config_source_encoding_override(self, store, db_file, stdout, stderr):
        """Config source_encoding() is used when --encoding not specified."""
        class Latin1Config(DefaultConfig):
            def source_encoding(self):
                return 'latin-1'

        src = "# -*- coding: latin-1 -*-\ndef func():\n    return '\xe9'\n"
        src_bytes = src.encode('latin-1')
        with tempfile.TemporaryDirectory(prefix='monkeytype_config_enc') as tempdir:
            module = 'config_enc_module'
            src_path = os.path.join(tempdir, module + '.py')
            with open(src_path, 'wb') as f:
                f.write(src_bytes)
            with mock.patch('sys.path', sys.path + [tempdir]):
                import importlib
                mod = importlib.import_module(module)
                traces = [CallTrace(mod.func, {}, str)]
                store.add(traces)
                # Use the Latin1Config
                with mock.patch('monkeytype.cli.get_monkeytype_config', return_value=Latin1Config()):
                    ret = cli.main(['apply', module], stdout, stderr)
                del sys.modules[module]
        assert ret == 0
        assert 'def func() -> str:' in stdout.getvalue()

    def test_cli_encoding_overrides_config(self, store, db_file, stdout, stderr):
        """CLI --encoding overrides config.source_encoding()."""
        class WrongEncodingConfig(DefaultConfig):
            def source_encoding(self):
                return 'ascii'  # Would fail on non-ASCII

        src = "# -*- coding: utf-8 -*-\ndef func():\n    return 'héllo'\n"
        with tempfile.TemporaryDirectory(prefix='monkeytype_cli_override') as tempdir:
            module = 'cli_override_module'
            src_path = os.path.join(tempdir, module + '.py')
            with open(src_path, 'w', encoding='utf-8') as f:
                f.write(src)
            with mock.patch('sys.path', sys.path + [tempdir]):
                import importlib
                mod = importlib.import_module(module)
                traces = [CallTrace(mod.func, {}, str)]
                store.add(traces)
                # Config says ascii, but CLI says utf-8 - CLI wins
                with mock.patch('monkeytype.cli.get_monkeytype_config', return_value=WrongEncodingConfig()):
                    ret = cli.main(['apply', '--encoding', 'utf-8', module], stdout, stderr)
                del sys.modules[module]
        assert ret == 0
        assert 'def func() -> str:' in stdout.getvalue()


@pytest.mark.parametrize(
    "encoding,strategy,expected_in_output",
    [
        ("utf-8", "replicate", "def func(a: int, b: str)"),
        ("utf-8", "ignore", "def func(a: int, b: str)"),
        ("latin-1", "replicate", "def func(a: int, b: str)"),
        ("latin-1", "ignore", "def func(a: int, b: str)"),
    ],
)
def test_encoding_with_annotation_strategies(
    store, db_file, stdout, stderr, encoding, strategy, expected_in_output
):
    """Test encoding works with different annotation strategies."""
    src = f"# -*- coding: {encoding} -*-\ndef func(a, b):\n    return a + b\n"
    with tempfile.TemporaryDirectory(prefix='monkeytype_matrix') as tempdir:
        module = f'matrix_module_{encoding.replace("-", "_")}_{strategy}'
        src_path = os.path.join(tempdir, module + '.py')
        with open(src_path, 'w', encoding=encoding) as f:
            f.write(src)
        with mock.patch('sys.path', sys.path + [tempdir]):
            import importlib
            mod = importlib.import_module(module)
            traces = [CallTrace(mod.func, {'a': int, 'b': str}, str)]
            store.add(traces)
            args = ['apply', '--encoding', encoding, module]
            if strategy == 'ignore':
                args.insert(1, '--ignore-existing-annotations')
            with mock.patch.dict(os.environ, {DefaultConfig.DB_PATH_VAR: db_file.name}):
                ret = cli.main(args, stdout, stderr)
            del sys.modules[module]
    assert ret == 0
    assert expected_in_output in stdout.getvalue()
