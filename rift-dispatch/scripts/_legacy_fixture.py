"""Test-only fixture restoring retired Qoder gift catalog entries and Step Router.

Production catalog no longer carries these models; tests for the dormant
Qoder/Step-Plan code paths opt into this fixture explicitly.
"""
from contextlib import contextmanager
from copy import deepcopy

import dispatch_catalog


def _legacy_data():
    data = deepcopy(dispatch_catalog.CATALOG.data)
    data["providers"]["qoderclicn"] = {
        "billing": "gift",
        "hosts": [],
        "aliases": [],
        "modes": [["Bypass Permissions", "yolo"], ["Default", "default"]],
        "probe": {"agent": "qoder-cn", "cli": "qoderclicn", "adapter": "qoder-acp"},
        "sessionDefault": "qoder-glm",
    }
    data["models"].update({
        "qoder-glm": {"provider": "qoderclicn", "id": "gfmodel", "usage": "gift",
                      "creditSource": "gift", "cliName": "GLM-5.3-Flash"},
        "qoder-deepseek": {"provider": "qoderclicn", "id": "dfmodel", "usage": "gift",
                           "creditSource": "gift", "cliName": "DeepSeek-Flash"},
        "qoder-minimax": {"provider": "qoderclicn", "id": "mmodel", "usage": "gift",
                          "creditSource": "gift", "cliName": "MiniMax-M3.1-Flash"},
        "qoder-mimo": {"provider": "qoderclicn", "id": "xmodel", "usage": "gift",
                       "creditSource": "gift", "cliName": "MiMo-V2.6-Pro"},
        "qoder-max": {"provider": "qoderclicn", "id": "qmodel_38max", "usage": "gift",
                      "creditSource": "gift", "cliName": "Qwen3.8-Max"},
        "qoder-flash": {"provider": "qoderclicn", "id": "qfmodel", "usage": "gift",
                        "creditSource": "gift", "cliName": "Qwen3.8-Flash"},
    })
    data["giftPool"] = ["qoder-glm", "qoder-deepseek", "qoder-minimax", "qoder-flash", "qoder-mimo"]
    data["models"]["step-router"] = {"provider": "pi", "id": "stepfun/step-router-v1",
                                     "usage": "personal", "variableModel": True}
    data["personalOptional"]["step-router"] = 1
    data["plan_keys"] = ["step-router", *data["plan_keys"]]
    data["legacy_plan_key"] = "step-router"
    return data


@contextmanager
def legacy_fixture():
    catalog = dispatch_catalog.CATALOG
    saved = dict(vars(catalog))
    vars(catalog).update(vars(dispatch_catalog.Catalog(_legacy_data())))
    try:
        yield catalog
    finally:
        vars(catalog).clear()
        vars(catalog).update(saved)
