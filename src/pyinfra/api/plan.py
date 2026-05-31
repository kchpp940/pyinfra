"""
Unified deployment plan data structures.

This module provides a single source of truth for deployment plans, used by:
- CLI dry-run output
- Regular deploy output
- JSON output
- Operation metadata

All consumers read from the same DeployPlan object.  During execution,
``op_data.plan_entry`` holds a direct reference to the ``OperationPlan``,
so execution results are written directly to the plan entry (no op_hash lookup).

Fact dependency recording uses ``FactRecorder``, a first-class context object
stored per-host during plan generation — no monkey-patching of host methods.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from collections.abc import Iterable, Iterator

if TYPE_CHECKING:
    from pyinfra.api.state import State
    from pyinfra.api.command import PyinfraCommand
    from pyinfra.api.host import Host


@dataclass
class FactInfo:
    name: str
    args: tuple[Any, ...] = field(default_factory=tuple)
    kwargs: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "args": list(self.args),
            "kwargs": self.kwargs,
        }


@dataclass
class CommandInfo:
    type: str
    representation: str
    sudo: bool = False
    sudo_user: str | None = None
    su_user: str | None = None
    dzdo: bool = False
    dzdo_user: str | None = None

    @classmethod
    def from_command(cls, command: PyinfraCommand, global_arguments: dict) -> CommandInfo:
        connector_args = command.connector_arguments
        return cls(
            type=command.__class__.__name__,
            representation=repr(command),
            sudo=connector_args.get("_sudo", global_arguments.get("_sudo", False)),
            sudo_user=connector_args.get("_sudo_user", global_arguments.get("_sudo_user")),
            su_user=connector_args.get("_su_user", global_arguments.get("_su_user")),
            dzdo=connector_args.get("_dzdo", global_arguments.get("_dzdo", False)),
            dzdo_user=connector_args.get("_dzdo_user", global_arguments.get("_dzdo_user")),
        )

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "representation": self.representation,
            "sudo": self.sudo,
            "sudo_user": self.sudo_user,
            "su_user": self.su_user,
            "dzdo": self.dzdo,
            "dzdo_user": self.dzdo_user,
        }


@dataclass
class OpExecutionResult:
    success: bool | None = None
    did_change: bool | None = None
    commands_executed: int = 0
    ignored_error: bool = False
    retry_attempts: int = 0
    max_retries: int = 0

    def to_dict(self) -> dict:
        return {
            "success": self.success,
            "did_change": self.did_change,
            "commands_executed": self.commands_executed,
            "ignored_error": self.ignored_error,
            "retry_attempts": self.retry_attempts,
            "max_retries": self.max_retries,
        }


class FactRecorder:
    """
    First-class fact dependency recorder.

    Attached to a Host during plan generation via a context manager.
    ``Host.get_fact`` checks ``host._fact_recorder`` — if set, it records
    the fact dependency before delegating to the real lookup.

    This avoids any monkey-patching of host methods: the recorder is a
    formal attribute that get_fact inspects at call time.
    """

    def __init__(self) -> None:
        self._facts: list[FactInfo] = []

    def record(self, name: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
        self._facts.append(FactInfo(name=name, args=args, kwargs=kwargs))

    @property
    def facts(self) -> list[FactInfo]:
        return list(self._facts)

    def clear(self) -> None:
        self._facts.clear()


@contextmanager
def fact_recording(host: Host) -> Iterator[FactRecorder]:
    """
    Context manager that attaches a FactRecorder to a host for the
    duration of the block.  The recorder is removed on exit.

    Usage::

        with fact_recording(host) as recorder:
            for command in op_data.command_generator():
                ...
        facts = recorder.facts
    """
    recorder = FactRecorder()
    host._fact_recorder = recorder
    try:
        yield recorder
    finally:
        host._fact_recorder = None


@dataclass
class OperationPlan:
    op_hash: str
    names: list[str]
    args: list[str]
    will_change: bool
    is_conditional: bool
    skip_reason: str | None = None
    facts: list[FactInfo] = field(default_factory=list)
    commands: list[CommandInfo] = field(default_factory=list)
    global_arguments: dict[str, Any] = field(default_factory=dict)
    execution: OpExecutionResult = field(default_factory=OpExecutionResult)

    @property
    def requires_sudo(self) -> bool:
        return any(cmd.sudo for cmd in self.commands) or self.global_arguments.get("_sudo", False)

    @property
    def requires_dzdo(self) -> bool:
        return any(cmd.dzdo for cmd in self.commands) or self.global_arguments.get("_dzdo", False)

    @property
    def connector_type(self) -> str | None:
        for cmd in self.commands:
            if cmd.type not in ("StringCommand", "FunctionCommand"):
                return cmd.type
        return None

    def to_dict(self) -> dict:
        d: dict[str, Any] = {
            "op_hash": self.op_hash,
            "names": self.names,
            "args": self.args,
            "will_change": self.will_change,
            "is_conditional": self.is_conditional,
            "skip_reason": self.skip_reason,
            "facts": [f.to_dict() for f in self.facts],
            "commands": [c.to_dict() for c in self.commands],
            "requires_sudo": self.requires_sudo,
            "requires_dzdo": self.requires_dzdo,
            "connector_type": self.connector_type,
            "global_arguments": self.global_arguments,
        }
        if self.execution.success is not None:
            d["execution"] = self.execution.to_dict()
        return d


@dataclass
class HostPlan:
    host_name: str
    host_groups: list[str]
    operations: list[OperationPlan] = field(default_factory=list)
    _op_index: dict[str, OperationPlan] = field(default_factory=dict, repr=False, compare=False)

    def add_operation(self, op: OperationPlan) -> None:
        self.operations.append(op)
        self._op_index[op.op_hash] = op

    def get_operation(self, op_hash: str) -> OperationPlan | None:
        return self._op_index.get(op_hash)

    @property
    def total_operations(self) -> int:
        return len(self.operations)

    @property
    def changing_operations(self) -> int:
        return sum(1 for op in self.operations if op.will_change)

    @property
    def conditional_operations(self) -> int:
        return sum(1 for op in self.operations if op.is_conditional)

    @property
    def requires_sudo(self) -> bool:
        return any(op.requires_sudo for op in self.operations)

    @property
    def requires_dzdo(self) -> bool:
        return any(op.requires_dzdo for op in self.operations)

    def to_dict(self) -> dict:
        return {
            "host_name": self.host_name,
            "host_groups": self.host_groups,
            "total_operations": self.total_operations,
            "changing_operations": self.changing_operations,
            "conditional_operations": self.conditional_operations,
            "requires_sudo": self.requires_sudo,
            "requires_dzdo": self.requires_dzdo,
            "operations": [op.to_dict() for op in self.operations],
        }


@dataclass
class DeployPlan:
    hosts: dict[str, HostPlan] = field(default_factory=dict)
    op_order: list[str] = field(default_factory=list)
    _host_name_index: dict[str, str] = field(default_factory=dict, repr=False, compare=False)

    def add_host_plan(self, host_plan: HostPlan) -> None:
        self.hosts[host_plan.host_name] = host_plan
        self._host_name_index[host_plan.host_name] = host_plan.host_name

    def get_host_plan(self, host_name: str) -> HostPlan | None:
        return self.hosts.get(host_name)

    def get_op_plan(self, host_name: str, op_hash: str) -> OperationPlan | None:
        hp = self.get_host_plan(host_name)
        if hp is None:
            return None
        return hp.get_operation(op_hash)

    def iter_host_plans(self) -> Iterable[HostPlan]:
        return self.hosts.values()

    @property
    def total_hosts(self) -> int:
        return len(self.hosts)

    @property
    def total_operations(self) -> int:
        return sum(hp.total_operations for hp in self.hosts.values())

    @property
    def total_changing_operations(self) -> int:
        return sum(hp.changing_operations for hp in self.hosts.values())

    def to_dict(self) -> dict:
        return {
            "op_order": self.op_order,
            "hosts": {name: hp.to_dict() for name, hp in self.hosts.items()},
            "summary": {
                "total_hosts": self.total_hosts,
                "total_operations": self.total_operations,
                "total_changing_operations": self.total_changing_operations,
            },
        }


def generate_deploy_plan(state: State) -> DeployPlan:
    plan = DeployPlan()
    plan.op_order = state.get_op_order()

    for host in state.inventory.iter_activated_hosts():
        if not state.is_host_in_limit(host):
            continue

        host_plan = HostPlan(
            host_name=host.name,
            host_groups=sorted(list(host.groups)),
        )

        for op_hash in plan.op_order:
            if op_hash not in state.ops[host]:
                continue

            op_data = state.get_op_data_for_host(host, op_hash)
            op_meta = state.get_op_meta(op_hash)
            global_arguments = op_data.global_arguments

            will_change = op_data.operation_meta._maybe_is_change
            is_conditional = bool(global_arguments.get("_if"))

            skip_reason: str | None = None
            if not will_change:
                skip_reason = "No changes required (current state matches desired state)"
            elif is_conditional:
                skip_reason = "Conditional execution (may be skipped at runtime)"

            # Use cached commands/facts from the @operation registration phase
            # if available — avoids re-consuming the generator and repeating
            # fact lookups or function side effects.
            if op_data._cached_commands is not None and op_data._cached_facts is not None:
                fact_infos = op_data._cached_facts
                commands = [
                    CommandInfo.from_command(cmd, dict(global_arguments))
                    for cmd in op_data._cached_commands
                ]
            elif will_change or state.should_check_for_changes():
                # Fallback: regenerate if cache is unavailable (e.g. in API
                # mode where should_check_for_changes was False during
                # registration).
                fact_infos = []
                commands = []
                with fact_recording(host) as recorder:
                    for command in op_data.command_generator():
                        commands.append(
                            CommandInfo.from_command(command, dict(global_arguments)),
                        )
                fact_infos = recorder.facts
            else:
                fact_infos = []
                commands = []

            operation_plan = OperationPlan(
                op_hash=op_hash,
                names=sorted(list(op_meta.names)),
                args=list(op_meta.args),
                will_change=bool(will_change) if will_change is not None else False,
                is_conditional=is_conditional,
                skip_reason=skip_reason,
                facts=fact_infos,
                commands=commands,
                global_arguments={
                    k: v
                    for k, v in global_arguments.items()
                    if k
                    in (
                        "_sudo",
                        "_sudo_user",
                        "_su_user",
                        "_dzdo",
                        "_dzdo_user",
                        "_timeout",
                        "_retries",
                    )
                },
            )

            op_data.plan_entry = operation_plan
            host_plan.add_operation(operation_plan)

        plan.add_host_plan(host_plan)

    return plan
