from __future__ import annotations

import json

from pyinfra.api.facts import FactBase

from .exceptions import CliError
from .util import parse_cli_arg, parse_cli_kwarg, try_import_module_attribute


def get_func_and_args(commands):
    operation_name = commands[0]

    op, _ = try_import_module_attribute(operation_name, prefix="pyinfra.operations")

    operation_args = commands[1:]

    if len(operation_args) == 1:
        try:
            json_args, json_kwargs = json.loads(operation_args[0])
            return op, (json_args or (), json_kwargs or {})
        except ValueError:
            pass

    args: list = []
    kwargs: dict = {}

    for arg in operation_args:
        kv = parse_cli_kwarg(arg, strict=True)
        if kv is not None:
            kwargs[kv[0]] = parse_cli_arg(kv[1])
        else:
            args.append(arg)

    return op, (args, kwargs)


def get_facts_and_args(commands):
    facts: list[tuple[FactBase, tuple, dict]] = []

    current_fact = None

    for command in commands:
        kv = parse_cli_kwarg(command, strict=True)
        if kv is not None:
            if not current_fact:
                raise CliError(f"Invalid fact commands: `{commands}`")

            current_fact[2][kv[0]] = parse_cli_arg(kv[1])
            continue

        if current_fact:
            facts.append(current_fact)
            current_fact = None

        if "." not in command:
            raise CliError(f"Invalid fact: `{command}`, should be in the format `module.cls`")

        fact_cls, _ = try_import_module_attribute(command, prefix="pyinfra.facts")
        assert fact_cls is not None
        current_fact = (fact_cls, (), {})

    if current_fact:
        facts.append(current_fact)

    return facts
