from __future__ import annotations

import json
import platform
import re
import sys
from typing import TYPE_CHECKING
from collections.abc import Callable, Iterator

import click

from pyinfra import __version__, logger
from pyinfra.api.host import Host

from .util import json_encode

if TYPE_CHECKING:
    from pyinfra.api.state import State


ANSI_RE = re.compile(r"\033\[((?:\d|;)*)([a-zA-Z])")


def _strip_ansi(value):
    return ANSI_RE.sub("", value)


def _get_group_combinations(inventory: Iterator[Host]):
    group_combinations: dict[tuple, list[Host]] = {}

    for host in inventory:
        # Tuple for hashability, set to normalise order
        host_groups = tuple(set(host.groups))

        group_combinations.setdefault(host_groups, [])
        group_combinations[host_groups].append(host)

    return group_combinations


def _stringify_host_keys(data):
    if isinstance(data, dict):
        return {
            key.name if isinstance(key, Host) else key: _stringify_host_keys(value)
            for key, value in data.items()
        }

    return data


def jsonify(data, *args, **kwargs):
    data = _stringify_host_keys(data)
    return json.dumps(data, *args, **kwargs)


def print_json(payload) -> None:
    click.echo(jsonify(payload, default=json_encode))


def _host_to_dict(host: Host) -> dict:
    """
    Serialise a host for ``debug-inventory --json``.

    ``data`` is the host's inventory data passed through as-is. It is
    dumped by ``print_json`` (with ``json_encode`` as the fallback
    encoder), so any value that is neither natively JSON-serialisable nor
    handled by ``json_encode`` (arbitrary Python objects, etc.) will raise
    when the payload is written. Keep inventory data JSON-friendly when
    you intend to consume this output.
    """
    return {
        "name": host.name,
        "groups": list(host.groups),
        "data": host.data,
    }


def print_inventory_json(state: State) -> None:
    print_json([_host_to_dict(host) for host in state.inventory])


def print_facts_json(fact_data: dict) -> None:
    print_json(fact_data)


def print_state_operations_json(state: State) -> None:
    state_ops = {host: ops for host, ops in state.ops.items() if state.is_host_in_limit(host)}
    payload = {
        "operations": state_ops,
        "op_meta": state.op_meta,
        "op_order": [
            {
                "op_hash": op_hash,
                "names": sorted(state.op_meta[op_hash].names),
                "hosts": sorted(host.name for host, ops in state.ops.items() if op_hash in ops),
            }
            for op_hash in state.get_op_order()
        ],
    }
    print_json(payload)


def build_plan_json(state: State, detailed: bool = False) -> dict:
    """
    Build JSON plan output using the unified DeployPlan data structure.

    This is the single source of truth for all plan JSON output,
    ensuring consistency between dry-run and regular deploy previews.

    Args:
        state: The pyinfra State object
        detailed: If True, include command details and sudo requirements

    Returns:
        dict: The plan in JSON-serializable format
    """
    deploy_plan = state.get_deploy_plan()
    plan_dict = deploy_plan.to_dict()

    if not detailed:
        for host_plan in plan_dict["hosts"].values():
            for op_plan in host_plan["operations"]:
                del op_plan["commands"]
                del op_plan["facts"]
                del op_plan["global_arguments"]

    return plan_dict


def build_results_json(state: State) -> dict:
    deploy_plan = state.get_deploy_plan()
    operations: list[dict] = []
    totals = {"hosts": 0, "success": 0, "error": 0, "no_change": 0}

    for op_hash in deploy_plan.op_order:
        hosts_in_op = 0
        success: list[str] = []
        error: list[str] = []
        no_change: list[str] = []

        for host_plan in deploy_plan.iter_host_plans():
            op_plan = host_plan.get_operation(op_hash)
            if op_plan is None:
                continue

            hosts_in_op += 1
            exec_result = op_plan.execution

            if exec_result.success is True:
                if exec_result.did_change:
                    success.append(host_plan.host_name)
                else:
                    no_change.append(host_plan.host_name)
            elif exec_result.success is False:
                if exec_result.ignored_error:
                    no_change.append(host_plan.host_name)
                else:
                    error.append(host_plan.host_name)

        meta = state.op_meta[op_hash]
        operations.append(
            {
                "op_hash": op_hash,
                "name": pretty_op_name(meta),
                "names": sorted(meta.names),
                "args": list(meta.args),
                "hosts": hosts_in_op,
                "success": sorted(success),
                "error": sorted(error),
                "no_change": sorted(no_change),
            }
        )

        totals["hosts"] += hosts_in_op
        totals["success"] += len(success)
        totals["error"] += len(error)
        totals["no_change"] += len(no_change)

    return {
        "operations": operations,
        "totals": totals,
        "failed_hosts": sorted(host.name for host in state.failed_hosts),
    }


def print_run_json(state: State, dry: bool, detailed: bool = False) -> None:
    """
    Print run JSON output using the unified DeployPlan data structure.

    This is the single source of truth for all JSON plan output.

    Args:
        state: The pyinfra State object
        dry: Whether this is a dry run
        detailed: If True, include command details in the plan
    """
    payload: dict = {"plan": build_plan_json(state, detailed=detailed)}
    if dry:
        payload["results"] = None
    else:
        payload["results"] = build_results_json(state)
    print_json(payload)


def print_state_operations(state: State):
    state_ops = {host: ops for host, ops in state.ops.items() if state.is_host_in_limit(host)}

    click.echo(err=True)
    click.echo("--> Operations:", err=True)
    click.echo(jsonify(state_ops, indent=4, default=json_encode), err=True)
    click.echo(err=True)
    click.echo("--> Operation meta:", err=True)
    click.echo(jsonify(state.op_meta, indent=4, default=json_encode), err=True)

    click.echo(err=True)
    click.echo("--> Operation order:", err=True)
    click.echo(err=True)
    for op_hash in state.get_op_order():
        meta = state.op_meta[op_hash]
        hosts = set(host for host, operations in state.ops.items() if op_hash in operations)

        click.echo(
            f"    {op_hash} (names={meta.names}, hosts={hosts})",
            err=True,
        )


def print_groups_by_comparison(print_items, comparator=lambda item: item[0]):
    items = []
    last_name = None

    for name in print_items:
        # Keep all facts with the same first character on one line
        if last_name is None or comparator(last_name) == comparator(name):
            items.append(name)

        else:
            click.echo(
                f"    {', '.join(click.style(name, bold=True) for name in items)}",
                err=True,
            )

            items = [name]

        last_name = name

    if items:
        click.echo(
            f"    {', '.join(click.style(name, bold=True) for name in items)}",
            err=True,
        )


def print_fact(fact_data):
    click.echo(jsonify(fact_data, indent=4, default=json_encode), err=True)


def print_inventory(state: State):
    for host in state.inventory:
        click.echo(err=True)
        click.echo(host.print_prefix, err=True)
        click.echo(f"--> Groups: {', '.join(host.groups)}", err=True)
        click.echo("--> Data:", err=True)
        click.echo(jsonify(host.data, indent=4, default=json_encode), err=True)


def print_facts(facts):
    for name, data in facts.items():
        click.echo(err=True)
        click.echo(
            f"--> Fact data for: {click.style(name, bold=True)}",
            err=True,
        )
        print_fact(data)


def print_support_info() -> None:
    from importlib.metadata import PackageNotFoundError, requires, version

    from packaging.requirements import Requirement

    click.echo(
        """
    If you are having issues with pyinfra or wish to make feature requests, please
    check out the GitHub issues at https://github.com/Fizzadar/pyinfra/issues .
    When adding an issue, be sure to include the following:
""",
    )

    click.echo(f"    System: {platform.system()}", err=True)
    click.echo(f"      Platform: {platform.platform()}", err=True)
    click.echo(f"      Release: {platform.uname()[2]}", err=True)
    click.echo(f"      Machine: {platform.uname()[4]}", err=True)
    click.echo(f"    pyinfra: v{__version__}", err=True)

    seen_reqs: set[str] = set()
    for requirement_string in sorted(requires("pyinfra") or []):
        requirement = Requirement(requirement_string)
        if requirement.name in seen_reqs:
            continue
        seen_reqs.add(requirement.name)
        try:
            click.echo(
                f"      {requirement.name}: v{version(requirement.name)}",
                err=True,
            )
        except PackageNotFoundError:
            # package not installed in this environment
            continue

    click.echo(f"    Executable: {sys.argv[0]}", err=True)
    click.echo(
        f"    Python: {platform.python_version()} ({platform.python_implementation()}, {platform.python_compiler()})",
        err=True,
    )


def print_rows(rows):
    # Go through the rows and work out all the widths in each column
    row_column_widths: list[list[int]] = []

    for _, columns in rows:
        if isinstance(columns, str):
            continue

        for i, column in enumerate(columns):
            if i >= len(row_column_widths):
                row_column_widths.append([])

            # Length of the column (with ansi codes removed)
            width = len(_strip_ansi(column.strip()))
            row_column_widths[i].append(width)

    # Get the max width of each column and add 4 padding spaces
    column_widths = [max(widths) + 4 for widths in row_column_widths]

    # Now print each column, keeping text justified to the widths above
    for func, columns in rows:
        line = columns

        if not isinstance(columns, str):
            justified = []

            for i, column in enumerate(columns):
                stripped = _strip_ansi(column)
                desired_width = column_widths[i]
                padding = desired_width - len(stripped)

                justified.append(
                    f"{column}{' '.join('' for _ in range(padding))}",
                )

            line = "".join(justified)

        func(line)


def truncate(text, max_length):
    if len(text) <= max_length:
        return text

    text = text[: max_length - 3]
    return f"{text}..."


def pretty_op_name(op_meta):
    name = list(op_meta.names)[0]

    if op_meta.args:
        name = f"{name} ({', '.join(str(arg) for arg in op_meta.args)})"

    return name


def print_meta(state: State, detailed: bool = False):
    """
    Print deployment meta information using the unified DeployPlan.

    This is the single source of truth for all plan preview output,
    ensuring consistency between dry-run and regular deploy previews.

    Args:
        state: The pyinfra State object
        detailed: If True, include command details and sudo requirements
    """
    deploy_plan = state.get_deploy_plan()

    if detailed:
        _print_detailed_plan(deploy_plan)
    else:
        _print_summary_plan(state, deploy_plan)


def _print_summary_plan(state: State, deploy_plan):
    """Print a summary view of the deployment plan."""
    rows: list[tuple[Callable, list[str] | str]] = [
        (logger.info, ["Operation", "Change", "Conditional Change", "Sudo", "Dzdo"]),
    ]

    for op_hash in deploy_plan.op_order:
        hosts_in_op = []
        hosts_maybe_in_op = []
        requires_sudo = False
        requires_dzdo = False

        for host_plan in deploy_plan.iter_host_plans():
            for op_plan in host_plan.operations:
                if op_plan.op_hash == op_hash:
                    if op_plan.will_change:
                        if op_plan.is_conditional:
                            hosts_maybe_in_op.append(host_plan.host_name)
                        else:
                            hosts_in_op.append(host_plan.host_name)
                    if op_plan.requires_sudo:
                        requires_sudo = True
                    if op_plan.requires_dzdo:
                        requires_dzdo = True

        meta = state.op_meta[op_hash]
        rows.append(
            (
                logger.info,
                [
                    pretty_op_name(meta),
                    (
                        "-"
                        if len(hosts_in_op) == 0
                        else f"{len(hosts_in_op)} ({truncate(', '.join(sorted(hosts_in_op)), 48)})"
                    ),
                    (
                        "-"
                        if len(hosts_maybe_in_op) == 0
                        else f"{len(hosts_maybe_in_op)} ({truncate(', '.join(sorted(hosts_maybe_in_op)), 48)})"
                    ),
                    "Yes" if requires_sudo else "-",
                    "Yes" if requires_dzdo else "-",
                ],
            )
        )

    print_rows(rows)


def _print_detailed_plan(deploy_plan):
    """Print a detailed view of the deployment plan including commands."""
    for host_plan in deploy_plan.iter_host_plans():
        logger.info(f"\n{host_plan.host_name} (groups: {', '.join(host_plan.host_groups) or 'none'})")

        for op_plan in host_plan.operations:
            status = "Change" if op_plan.will_change else "No change"
            if op_plan.is_conditional:
                status = f"Conditional ({status.lower()})"

            exec_info = ""
            if op_plan.execution.success is not None:
                exec_status = "Success" if op_plan.execution.success else "Error"
                if op_plan.execution.success and not op_plan.execution.did_change:
                    exec_status = "No change"
                if op_plan.execution.ignored_error:
                    exec_status = "Ignored error"
                if op_plan.execution.retry_attempts > 0:
                    exec_status = f"{exec_status} (retry {op_plan.execution.retry_attempts}/{op_plan.execution.max_retries})"
                exec_info = f" → {exec_status}"

            sudo_info = []
            if op_plan.requires_sudo:
                sudo_info.append("sudo")
            if op_plan.requires_dzdo:
                sudo_info.append("dzdo")

            op_name = op_plan.names[0] if op_plan.names else "Unnamed operation"
            if op_plan.args:
                op_name = f"{op_name} ({', '.join(op_plan.args)})"

            logger.info(f"  → {op_name}: {status}{exec_info}")
            if sudo_info:
                logger.info(f"    Privileges: {', '.join(sudo_info)}")

            if op_plan.skip_reason and not op_plan.will_change:
                logger.info(f"    Skip reason: {op_plan.skip_reason}")

            if op_plan.facts:
                fact_names = ", ".join(f.name for f in op_plan.facts)
                logger.info(f"    Facts: {fact_names}")

            if op_plan.commands:
                logger.info(f"    Commands ({len(op_plan.commands)}):")
                for cmd in op_plan.commands:
                    logger.info(f"      - {cmd.representation}")


def print_results(state: State):
    deploy_plan = state.get_deploy_plan()

    rows: list[tuple[Callable, list[str] | str]] = [
        (logger.info, ["Operation", "Hosts", "Success", "Error", "No Change"]),
    ]

    totals = {"hosts": 0, "success": 0, "error": 0, "no_change": 0}

    for op_hash in deploy_plan.op_order:
        hosts_in_op = 0
        hosts_in_op_success: list[str] = []
        hosts_in_op_error: list[str] = []
        hosts_in_op_no_change: list[str] = []

        for host_plan in deploy_plan.iter_host_plans():
            op_plan = host_plan.get_operation(op_hash)
            if op_plan is None:
                continue

            hosts_in_op += 1
            exec_result = op_plan.execution

            if exec_result.success is True:
                if exec_result.did_change:
                    hosts_in_op_success.append(host_plan.host_name)
                else:
                    hosts_in_op_no_change.append(host_plan.host_name)
            elif exec_result.success is False:
                if exec_result.ignored_error:
                    hosts_in_op_no_change.append(host_plan.host_name)
                else:
                    hosts_in_op_error.append(host_plan.host_name)

        row = [
            pretty_op_name(state.op_meta[op_hash]),
            str(hosts_in_op),
        ]

        totals["hosts"] += hosts_in_op

        if hosts_in_op_success:
            num_hosts_in_op_success = len(hosts_in_op_success)
            row.append(str(num_hosts_in_op_success))
            totals["success"] += num_hosts_in_op_success
        else:
            row.append("-")

        if hosts_in_op_error:
            num_hosts_in_op_error = len(hosts_in_op_error)
            row.append(str(num_hosts_in_op_error))
            totals["error"] += num_hosts_in_op_error
        else:
            row.append("-")

        if hosts_in_op_no_change:
            num_hosts_in_op_no_change = len(hosts_in_op_no_change)
            row.append(str(num_hosts_in_op_no_change))
            totals["no_change"] += num_hosts_in_op_no_change
        else:
            row.append("-")

        rows.append((logger.info, row))

    totals_row = ["Grand total"] + [str(i) if i else "-" for i in totals.values()]
    rows.append((logger.info, totals_row))

    print_rows(rows)
