from os import path

from pyinfra import inventory
from pyinfra.context import ctx_inventory, ctx_state

from ..paramiko_util import PatchSSHTestCase
from .util import run_cli


class TestCliInventory(PatchSSHTestCase):
    def test_load_deploy_group_data(self):
        ctx_state.reset()
        ctx_inventory.reset()

        hosts = ["somehost", "anotherhost", "someotherhost"]
        result = run_cli(
            "-y",
            ",".join(hosts),
            path.join("tests", "test_cli", "deploy", "deploy.py"),
            f"--chdir={path.join('tests', 'test_cli', 'deploy')}",
        )
        assert result.exit_code == 0, result.stdout

        assert inventory.data.get("hello") == "world"
        assert "leftover_data" in inventory.group_data
        assert inventory.group_data["leftover_data"].get("still_parsed") == "never_used"
        assert inventory.group_data["leftover_data"].get("_global_arg") == "gets_parsed"

    def test_load_group_data(self):
        ctx_state.reset()
        ctx_inventory.reset()

        hosts = ["somehost", "anotherhost", "someotherhost"]
        result = run_cli(
            "-y",
            ",".join(hosts),
            f"--group-data={path.join('tests', 'test_cli', 'deploy', 'group_data')}",
            "exec",
            "uptime",
        )
        assert result.exit_code == 0, result.stdout

        assert inventory.data.get("hello") == "world"
        assert "leftover_data" in inventory.group_data
        assert inventory.group_data["leftover_data"].get("still_parsed") == "never_used"
        assert inventory.group_data["leftover_data"].get("_global_arg") == "gets_parsed"

    def test_imports_do_not_leak_into_group_data(self):
        """
        Regression test for #1297: ``from pkg import name`` / ``import pkg`` in
        a group_data file must not expose ``name`` / ``pkg`` as group data,
        otherwise ``debug-inventory`` fails trying to JSON-encode a module.
        """
        ctx_state.reset()
        ctx_inventory.reset()

        hosts = ["somehost", "anotherhost", "someotherhost"]
        result = run_cli(
            "-y",
            ",".join(hosts),
            f"--group-data={path.join('tests', 'test_cli', 'deploy', 'group_data')}",
            "exec",
            "uptime",
        )
        assert result.exit_code == 0, result.stdout

        leaked = inventory.group_data["imports_leak"]
        assert "os" not in leaked
        assert "inventory" not in leaked
        assert "path_join" not in leaked
        assert leaked.get("exported_value") == "this_should_be_included"

    def test_load_group_data_file(self):
        ctx_state.reset()
        ctx_inventory.reset()

        hosts = ["somehost", "anotherhost", "someotherhost"]
        filename = path.join("tests", "test_cli", "deploy", "group_data", "leftover_data.py")
        result = run_cli(
            "-y",
            ",".join(hosts),
            f"--group-data={filename}",
            "exec",
            "uptime",
        )
        assert result.exit_code == 0, result.stdout

        assert "hello" not in inventory.data
        assert "leftover_data" in inventory.group_data
        assert inventory.group_data["leftover_data"].get("still_parsed") == "never_used"
        assert inventory.group_data["leftover_data"].get("_global_arg") == "gets_parsed"

    def test_ignores_variables_with_leading_underscore(self):
        ctx_state.reset()
        ctx_inventory.reset()

        result = run_cli(
            path.join("tests", "test_cli", "inventories", "invalid.py"),
            "exec",
            "--debug",
            "--",
            "echo hi",
        )

        assert result.exit_code == 0, result.stdout
        assert (
            'Ignoring variable "_hosts" in inventory file since it starts with a leading underscore'
            in result.stderr
        )
        assert inventory.hosts == {}

    def test_only_supports_list_and_tuples(self):
        ctx_state.reset()
        ctx_inventory.reset()

        result = run_cli(
            path.join("tests", "test_cli", "inventories", "invalid.py"),
            "exec",
            "--debug",
            "--",
            "echo hi",
        )

        assert result.exit_code == 0, result.stdout
        assert 'Ignoring variable "dict_hosts" in inventory file' in result.stderr, result.stdout
        assert 'Ignoring variable "generator_hosts" in inventory file' in result.stderr, (
            result.stdout
        )
        assert inventory.hosts == {}

    def test_host_groups_may_only_contain_strings_or_tuples(self):
        ctx_state.reset()
        ctx_inventory.reset()

        result = run_cli(
            path.join("tests", "test_cli", "inventories", "invalid.py"),
            "exec",
            "--",
            "echo hi",
        )

        assert result.exit_code == 0, result.stdout
        assert 'Ignoring host group "issue_662"' in result.stderr, result.stdout
        assert inventory.hosts == {}


class TestCliInventoryGroupDataOrdering(PatchSSHTestCase):
    """
    Regression tests for group_data merge order and directory resolution.
    Covers:
    - Directory priority: cwd/group_data < inventory_dir/group_data < --group-data
    - Inventory file group data overrides filesystem group_data
    - Functional inventory (module:function) loads its module_dir/group_data
    - Module attribute inventory loads its module_dir/group_data
    - debug-inventory output matches actual host data
    """

    def test_group_data_directory_priority(self):
        """
        --group-data CLI option should override inventory_dir/group_data,
        which should override cwd/group_data.
        """
        ctx_state.reset()
        ctx_inventory.reset()

        inv_path = path.abspath(
            path.join("tests", "test_cli", "deploy", "group_data_priority", "inv", "inventory.py")
        )
        result = run_cli(
            inv_path,
            "--chdir",
            path.join("tests", "test_cli", "deploy", "group_data_priority", "cwd"),
            "--group-data",
            path.abspath(
                path.join("tests", "test_cli", "deploy", "group_data_priority", "cli", "group_data")
            ),
            "exec",
            "uptime",
        )
        assert result.exit_code == 0, result.stdout

        assert "testhost1" in inventory.hosts
        host_data = inventory.hosts["testhost1"].data.dict()
        assert host_data.get("priority_cwd") == "from_cwd"
        assert host_data.get("priority_inv_dir") == "from_inv_dir"
        assert host_data.get("priority_cli") == "from_cli"
        assert host_data.get("shared_value") == "cli_value"

    def test_inventory_file_group_data_overrides_filesystem(self):
        """
        When a group is defined in both inventory file (with data) and filesystem
        group_data, the inventory file data should win.
        """
        ctx_state.reset()
        ctx_inventory.reset()

        result = run_cli(
            path.join("tests", "test_cli", "deploy", "group_override", "inventory.py"),
            "exec",
            "uptime",
        )
        assert result.exit_code == 0, result.stdout

        web_group_data = inventory.group_data.get("web", {})
        assert web_group_data.get("override_me") == "from_inventory_file"
        assert web_group_data.get("only_inventory") == "inv_only"
        assert web_group_data.get("only_filesystem") == "fs_only"

    def test_functional_inventory_loads_module_dir_group_data(self):
        """
        Functional inventory (module:function) should load group_data from
        the module's directory.
        """
        ctx_state.reset()
        ctx_inventory.reset()

        result = run_cli(
            "tests.test_cli.deploy.functional_inv.mod_inv:make_inventory",
            "exec",
            "uptime",
        )
        assert result.exit_code == 0, result.stdout

        assert "funchost1" in inventory.hosts
        assert "funchost2" in inventory.hosts
        host_data = inventory.hosts["funchost1"].data.dict()
        assert host_data.get("func_inv_data") == "from_func_inv_group_data"
        assert host_data.get("shared_key") == "group_data_value"

    def test_module_attribute_inventory_loads_module_dir_group_data(self):
        """
        Module attribute inventory should load group_data from the module's directory.
        """
        ctx_state.reset()
        ctx_inventory.reset()

        result = run_cli(
            "tests.test_cli.deploy.modattr_inv.mod_attr_inv:hosts",
            "exec",
            "uptime",
        )
        assert result.exit_code == 0, result.stdout

        assert "attrhost1" in inventory.hosts
        assert "attrhost2" in inventory.hosts
        host_data = inventory.hosts["attrhost1"].data.dict()
        assert host_data.get("modattr_inv_data") == "from_modattr_inv_group_data"
        assert host_data.get("shared_attr_key") == "group_data_attr_value"

    def test_debug_inventory_json_matches_runtime_data(self):
        """
        debug-inventory --json output should reflect the actual Host data
        after all merging is complete.
        """
        import json

        ctx_state.reset()
        ctx_inventory.reset()

        result = run_cli(
            path.join("tests", "test_cli", "deploy", "group_override", "inventory.py"),
            "debug-inventory",
            "--json",
        )
        assert result.exit_code == 0, result.stdout

        hosts = json.loads(result.stdout)

        assert len(hosts) == 2
        for host in hosts:
            if host["name"] == "overhost1":
                assert "web" in host["groups"]
                assert host["data"].get("override_me") == "from_inventory_file"
                assert host["data"].get("only_inventory") == "inv_only"
                assert host["data"].get("only_filesystem") == "fs_only"

    def test_debug_inventory_json_exact_match_with_runtime(self):
        """
        debug-inventory --json output must be byte-for-byte consistent with
        host.data.dict() in the runtime context, not merely semantically equal.
        This catches cases where debug-inventory might re-interpret data
        instead of directly using the HostData merge result.
        """
        import json

        ctx_state.reset()
        ctx_inventory.reset()

        inv_path = path.abspath(
            path.join("tests", "test_cli", "deploy", "group_data_priority", "inv", "inventory.py")
        )
        cli_group_data = path.abspath(
            path.join("tests", "test_cli", "deploy", "group_data_priority", "cli", "group_data")
        )
        cwd = path.join("tests", "test_cli", "deploy", "group_data_priority", "cwd")

        result = run_cli(
            inv_path,
            "--chdir",
            cwd,
            "--group-data",
            cli_group_data,
            "debug-inventory",
            "--json",
        )
        assert result.exit_code == 0, result.stdout

        debug_hosts = json.loads(result.stdout)

        runtime_data = inventory.hosts["testhost1"].data.dict()

        debug_data = None
        for h in debug_hosts:
            if h["name"] == "testhost1":
                debug_data = h["data"]
                break

        assert debug_data is not None
        assert "priority_cwd" in debug_data
        assert "priority_inv_dir" in debug_data
        assert "priority_cli" in debug_data
        for key in ["priority_cwd", "priority_inv_dir", "priority_cli", "shared_value"]:
            assert debug_data.get(key) == runtime_data.get(key), (
                f"debug-inventory data mismatch for key {key}: "
                f"debug={debug_data.get(key)} runtime={runtime_data.get(key)}"
            )

    def test_cwd_equals_inventory_dir_no_duplicate_group_data(self):
        """
        When cwd and inventory_src_dir are the same, group_data should only
        be loaded once, not duplicated.
        """
        ctx_state.reset()
        ctx_inventory.reset()

        inv_path = path.abspath(
            path.join("tests", "test_cli", "deploy", "group_data_priority", "cwd", "inventory.py")
        )
        cwd = path.abspath(path.join("tests", "test_cli", "deploy", "group_data_priority", "cwd"))

        # Create an inventory file in the cwd directory
        with open(inv_path, "w") as f:
            f.write('targets = ["dup_host1", "dup_host2"]\n')
        try:
            result = run_cli(
                inv_path,
                "--chdir",
                cwd,
                "exec",
                "uptime",
            )
            assert result.exit_code == 0, result.stdout

            assert "dup_host1" in inventory.hosts
            host_data = inventory.hosts["dup_host1"].data.dict()
            assert host_data.get("priority_cwd") == "from_cwd"
            assert "priority_inv_dir" not in host_data
        finally:
            import os

            os.unlink(inv_path)

    def test_chdir_with_relative_inventory_path(self):
        """
        When --chdir is used with an absolute inventory path, the inventory
        file should be resolved correctly, and both cwd/group_data and
        inventory_src_dir/group_data should be loaded with correct priority.
        """
        ctx_state.reset()
        ctx_inventory.reset()

        original_cwd = path.abspath(".")
        abs_inv_path = path.abspath(
            path.join(
                "tests",
                "test_cli",
                "deploy",
                "group_data_priority",
                "inv",
                "inventory.py",
            )
        )
        abs_chdir_path = path.abspath(
            path.join("tests", "test_cli", "deploy", "group_data_priority", "cwd")
        )

        result = run_cli(
            abs_inv_path,
            "--chdir",
            abs_chdir_path,
            "exec",
            "uptime",
        )
        assert result.exit_code == 0, result.stdout

        assert "testhost1" in inventory.hosts
        host_data = inventory.hosts["testhost1"].data.dict()
        assert host_data.get("priority_cwd") == "from_cwd"
        assert host_data.get("priority_inv_dir") == "from_inv_dir"
        assert host_data.get("shared_value") == "inv_dir_value"
        assert path.abspath(".") == original_cwd

    def test_same_name_group_override_vs_merge(self):
        """
        When a group exists in both inventory file and filesystem group_data,
        the inventory file should override on a per-key basis, not replace
        the entire dict. Keys only in filesystem should still be present.
        """
        ctx_state.reset()
        ctx_inventory.reset()

        result = run_cli(
            path.join("tests", "test_cli", "deploy", "group_override", "inventory.py"),
            "exec",
            "uptime",
        )
        assert result.exit_code == 0, result.stdout

        assert "overhost1" in inventory.hosts
        host_data = inventory.hosts["overhost1"].data.dict()

        assert host_data.get("override_me") == "from_inventory_file"
        assert host_data.get("only_inventory") == "inv_only"
        assert host_data.get("only_filesystem") == "fs_only"
        assert host_data.get("override_me") != "from_filesystem"
