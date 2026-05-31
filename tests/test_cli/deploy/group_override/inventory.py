targets = ["overhost1", "overhost2"]

web = (
    ["overhost1"],
    {
        "override_me": "from_inventory_file",
        "only_inventory": "inv_only",
    },
)
