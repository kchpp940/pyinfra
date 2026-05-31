import os
import sys
from datetime import datetime, timezone
from io import StringIO
from unittest import TestCase

import pytest

from pyinfra.operations import server
from pyinfra_cli.commands import get_facts_and_args, get_func_and_args
from pyinfra_cli.exceptions import CliError
from pyinfra_cli.util import json_encode, parse_cli_arg, parse_cli_kwarg, try_import_module_attribute


class TestCliUtil(TestCase):
    def test_json_encode_function(self):
        assert json_encode(get_func_and_args) == "Function: get_func_and_args"

    def test_json_encode_datetime(self):
        now = datetime.now(timezone.utc)
        assert json_encode(now) == now.isoformat()

    def test_json_encode_file(self):
        file = StringIO()
        assert json_encode(file) == "In memory file: "

    def test_json_encode_set(self):
        assert json_encode({1, 2, 3}) == [1, 2, 3]

    def test_setup_no_module(self):
        with self.assertRaises(CliError) as context:
            get_func_and_args(("no.op",))
        assert context.exception.message == "No such module: no"

    def test_setup_no_op(self):
        with self.assertRaises(CliError) as context:
            get_func_and_args(("server.no",))

        assert context.exception.message == "No such attribute in module server: no"

    def test_setup_op_and_args(self):
        commands = ("pyinfra.operations.server.user", "one", "two", "hello=world")

        assert get_func_and_args(commands) == (
            server.user,
            (["one", "two"], {"hello": "world"}),
        )

    def test_setup_op_and_json_args(self):
        commands = ("server.user", '[["one", "two"], {"hello": "world"}]')

        assert get_func_and_args(commands) == (
            server.user,
            (["one", "two"], {"hello": "world"}),
        )


class TestParseCliArg(TestCase):
    def test_json_true_stays_string(self):
        assert parse_cli_arg("true") == "true"

    def test_json_false_stays_string(self):
        assert parse_cli_arg("false") == "false"

    def test_json_null_stays_string(self):
        assert parse_cli_arg("null") == "null"

    def test_json_int_stays_string(self):
        assert parse_cli_arg("42") == "42"

    def test_json_float_stays_string(self):
        assert parse_cli_arg("3.14") == "3.14"

    def test_json_dict_parsed(self):
        assert parse_cli_arg('{"a": 1}') == {"a": 1}

    def test_json_list_parsed(self):
        assert parse_cli_arg("[1, 2, 3]") == [1, 2, 3]

    def test_plain_string_stays_string(self):
        assert parse_cli_arg("hello") == "hello"

    def test_empty_string_stays_empty(self):
        assert parse_cli_arg("") == ""

    def test_url_string_stays_string(self):
        assert parse_cli_arg("https://example.com?a=b") == "https://example.com?a=b"

    def test_json_string_quoted_stays_string(self):
        assert parse_cli_arg('"hello"') == '"hello"'

    def test_list_of_args_scalars_stay_string(self):
        assert parse_cli_arg(["true", "42", "hello"]) == ["true", "42", "hello"]

    def test_list_of_args_json_objects_parsed(self):
        assert parse_cli_arg(['{"a": 1}', "[1, 2]"]) == [{"a": 1}, [1, 2]]

    def test_whitespace_prefixed_json_parsed(self):
        assert parse_cli_arg('  {"a": 1}') == {"a": 1}

    def test_invalid_json_dict_stays_string(self):
        assert parse_cli_arg('{"a": 1') == '{"a": 1'


class TestParseCliKwarg(TestCase):
    def test_underscore_key(self):
        assert parse_cli_kwarg("user_name=test") == ("user_name", "test")

    def test_hyphen_key_relaxed(self):
        assert parse_cli_kwarg("user-name=test") == ("user-name", "test")

    def test_mixed_hyphen_underscore_key_relaxed(self):
        assert parse_cli_kwarg("user-name_v2=test") == ("user-name_v2", "test")

    def test_key_starting_with_underscore(self):
        assert parse_cli_kwarg("_sudo=true") == ("_sudo", "true")

    def test_key_with_numbers(self):
        assert parse_cli_kwarg("port2=8080") == ("port2", "8080")

    def test_value_with_equals(self):
        assert parse_cli_kwarg("url=https://example.com?a=b") == ("url", "https://example.com?a=b")

    def test_value_empty(self):
        assert parse_cli_kwarg("name=") == ("name", "")

    def test_value_json_dict(self):
        assert parse_cli_kwarg('data={"a": 1}') == ("data", '{"a": 1}')

    def test_no_equals_returns_none(self):
        assert parse_cli_kwarg("hello") is None

    def test_starts_with_number_returns_none(self):
        assert parse_cli_kwarg("123=abc") is None

    def test_key_contains_dot_returns_none(self):
        assert parse_cli_kwarg("a.b=c") is None

    def test_equals_without_valid_key_returns_none(self):
        assert parse_cli_kwarg("=value") is None

    def test_key_with_special_chars_returns_none(self):
        assert parse_cli_kwarg("us$er=test") is None

    def test_strict_python_identifier_key_ok(self):
        assert parse_cli_kwarg("user_name=test", strict=True) == ("user_name", "test")

    def test_strict_underscore_start_ok(self):
        assert parse_cli_kwarg("_sudo=true", strict=True) == ("_sudo", "true")

    def test_strict_hyphen_key_raises(self):
        with self.assertRaises(CliError) as ctx:
            parse_cli_kwarg("user-name=test", strict=True)
        assert "user-name" in ctx.exception.message
        assert "Python identifiers" in ctx.exception.message

    def test_strict_mixed_hyphen_underscore_raises(self):
        with self.assertRaises(CliError):
            parse_cli_kwarg("data-dir_v2=/tmp", strict=True)

    def test_strict_non_kwarg_returns_none(self):
        assert parse_cli_kwarg("hello", strict=True) is None


class TestGetFuncAndArgsEdgeCases(TestCase):
    def test_kwarg_value_with_equals(self):
        commands = ("server.shell", "name=https://example.com?a=b")
        op, (args, kwargs) = get_func_and_args(commands)
        assert kwargs == {"name": "https://example.com?a=b"}

    def test_positional_arg_with_equals_not_treated_as_kwarg(self):
        commands = ("server.shell", "https://example.com?a=b")
        op, (args, kwargs) = get_func_and_args(commands)
        assert args == ["https://example.com?a=b"]
        assert kwargs == {}

    def test_kwarg_empty_value(self):
        commands = ("server.shell", "name=")
        op, (args, kwargs) = get_func_and_args(commands)
        assert kwargs == {"name": ""}

    def test_kwarg_json_dict_value(self):
        commands = ("server.shell", 'extra={"a": 1}')
        op, (args, kwargs) = get_func_and_args(commands)
        assert kwargs == {"extra": {"a": 1}}

    def test_kwarg_json_dict_value_with_equals(self):
        commands = ("server.shell", 'extra={"a": "b=c"}')
        op, (args, kwargs) = get_func_and_args(commands)
        assert kwargs == {"extra": {"a": "b=c"}}

    def test_kwarg_boolean_values_stay_string(self):
        commands = ("server.shell", "sudo=true", "no_cache=false")
        op, (args, kwargs) = get_func_and_args(commands)
        assert kwargs == {"sudo": "true", "no_cache": "false"}

    def test_kwarg_int_value_stays_string(self):
        commands = ("server.shell", "port=8080")
        op, (args, kwargs) = get_func_and_args(commands)
        assert kwargs == {"port": "8080"}

    def test_positional_args_not_type_coerced(self):
        commands = ("server.shell", "true", "42", "false")
        op, (args, kwargs) = get_func_and_args(commands)
        assert args == ["true", "42", "false"]

    def test_positional_json_dict_not_split(self):
        commands = ("server.shell", '{"key": "value"}')
        op, (args, kwargs) = get_func_and_args(commands)
        assert args == ['{"key": "value"}']
        assert kwargs == {}

    def test_mixed_positional_and_kwarg(self):
        commands = ("server.shell", "echo", "hello", "name=test")
        op, (args, kwargs) = get_func_and_args(commands)
        assert args == ["echo", "hello"]
        assert kwargs == {"name": "test"}

    def test_underscore_kwarg_key(self):
        commands = ("server.shell", "_sudo=true")
        op, (args, kwargs) = get_func_and_args(commands)
        assert kwargs == {"_sudo": "true"}

    def test_hyphen_kwarg_key_raises(self):
        commands = ("server.shell", "no-cache=true")
        with self.assertRaises(CliError) as ctx:
            get_func_and_args(commands)
        assert "no-cache" in ctx.exception.message

    def test_mixed_hyphen_underscore_key_raises(self):
        commands = ("server.shell", "data-dir_v2=/tmp")
        with self.assertRaises(CliError):
            get_func_and_args(commands)

    def test_non_identifier_before_equals_is_positional(self):
        commands = ("server.shell", "123=abc")
        op, (args, kwargs) = get_func_and_args(commands)
        assert args == ["123=abc"]
        assert kwargs == {}

    def test_kwarg_key_with_dots_is_positional(self):
        commands = ("server.shell", "a.b=c")
        op, (args, kwargs) = get_func_and_args(commands)
        assert args == ["a.b=c"]
        assert kwargs == {}

    def test_override_data_style_parsing_relaxed(self):
        arg = "data-dir=/tmp"
        kv = parse_cli_kwarg(arg)
        assert kv == ("data-dir", "/tmp")
        key, value = kv
        assert (key, parse_cli_arg(value)) == ("data-dir", "/tmp")

    def test_override_data_strict_rejects_hyphen(self):
        with self.assertRaises(CliError):
            parse_cli_kwarg("data-dir=/tmp", strict=True)


class TestGetFactsAndArgsEdgeCases(TestCase):
    def test_fact_kwarg_value_with_equals(self):
        commands = ("files.File", "path=https://example.com?a=b")
        facts = get_facts_and_args(commands)
        assert len(facts) == 1
        fact_cls, args, kwargs = facts[0]
        assert kwargs == {"path": "https://example.com?a=b"}

    def test_fact_kwarg_empty_value(self):
        commands = ("files.File", "path=")
        facts = get_facts_and_args(commands)
        assert len(facts) == 1
        fact_cls, args, kwargs = facts[0]
        assert kwargs == {"path": ""}

    def test_fact_kwarg_json_dict(self):
        commands = ("files.File", 'data={"a": 1}')
        facts = get_facts_and_args(commands)
        assert len(facts) == 1
        fact_cls, args, kwargs = facts[0]
        assert kwargs == {"data": {"a": 1}}

    def test_fact_kwarg_json_list(self):
        commands = ("files.File", 'items=["a", "b"]')
        facts = get_facts_and_args(commands)
        assert len(facts) == 1
        fact_cls, args, kwargs = facts[0]
        assert kwargs == {"items": ["a", "b"]}

    def test_fact_kwarg_boolean_stays_string(self):
        commands = ("files.File", "follow=true")
        facts = get_facts_and_args(commands)
        assert len(facts) == 1
        fact_cls, args, kwargs = facts[0]
        assert kwargs == {"follow": "true"}

    def test_fact_kwarg_number_stays_string(self):
        commands = ("files.File", "depth=3")
        facts = get_facts_and_args(commands)
        assert len(facts) == 1
        fact_cls, args, kwargs = facts[0]
        assert kwargs == {"depth": "3"}

    def test_fact_hyphen_key_raises(self):
        commands = ("files.File", "follow-symlinks=true")
        with self.assertRaises(CliError) as ctx:
            get_facts_and_args(commands)
        assert "follow-symlinks" in ctx.exception.message

    def test_fact_and_override_data_differ_on_hyphen(self):
        arg = "config-path=/etc/config"
        kv_relaxed = parse_cli_kwarg(arg)
        assert kv_relaxed == ("config-path", "/etc/config")

        with self.assertRaises(CliError):
            parse_cli_kwarg(arg, strict=True)

        with self.assertRaises(CliError):
            get_facts_and_args(("files.File", arg))

        with self.assertRaises(CliError):
            get_func_and_args(("server.shell", arg))

    def test_fact_underscore_key_works_in_both_modes(self):
        arg = "config_path=/etc/config"
        kv_relaxed = parse_cli_kwarg(arg)
        assert kv_relaxed == ("config_path", "/etc/config")

        kv_strict = parse_cli_kwarg(arg, strict=True)
        assert kv_strict == ("config_path", "/etc/config")

        commands = ("files.File", arg)
        facts = get_facts_and_args(commands)
        _, _, fact_kwargs = facts[0]
        assert fact_kwargs == {"config_path": "/etc/config"}

        commands = ("server.shell", arg)
        op, (_, op_kwargs) = get_func_and_args(commands)
        assert op_kwargs == {"config_path": "/etc/config"}

    def test_fact_non_identifier_before_equals_is_not_kwarg(self):
        commands = ("files.File", "123=abc")
        with self.assertRaises(CliError):
            get_facts_and_args(commands)

    def test_multiple_facts_with_kwargs(self):
        commands = ("files.File", "path=/tmp", "server.Os")
        facts = get_facts_and_args(commands)
        assert len(facts) == 2
        _, _, kwargs1 = facts[0]
        assert kwargs1 == {"path": "/tmp"}
        _, _, kwargs2 = facts[1]
        assert kwargs2 == {}


@pytest.fixture(scope="function")
def user_sys_path():
    user_pkg = os.path.dirname(__file__) + "/user"
    sys.path.append(user_pkg)
    yield None
    sys.path.pop()
    to_rm = []
    for k, v in sys.modules.items():
        v = getattr(v, "__file__", "")
        if isinstance(v, str) and v.startswith(user_pkg):
            to_rm.append(k)
    for k in to_rm:
        del sys.modules[k]


# def test_no_user_op():
#     commands = ('test_ops.dummy_op', 'arg1', 'arg2')
#     with pytest.raises(CliError, match='^No such module: test_ops$'):
#         get_func_and_args(commands)


def test_user_op(user_sys_path):
    commands = ("test_ops.dummy_op", "arg1", "arg2")
    res = get_func_and_args(commands)

    import test_ops

    assert res == (test_ops.dummy_op, (["arg1", "arg2"], {}))


def test_try_import_module_attribute_falls_through_when_attr_missing(monkeypatch, tmp_path):
    # Regression for pyinfra-dev/pyinfra#1747: when a top-level module that
    # collides with a pyinfra fact/operation is importable but lacks the
    # requested attribute, the bare candidate must not short-circuit the
    # prefixed candidate.
    stub_pip = tmp_path / "pip"
    stub_pip.mkdir()
    (stub_pip / "__init__.py").write_text("")

    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "pip", raising=False)

    from pyinfra.facts.pip import Pip3Packages

    result, _ = try_import_module_attribute("pip.Pip3Packages", prefix="pyinfra.facts")

    assert result is Pip3Packages
