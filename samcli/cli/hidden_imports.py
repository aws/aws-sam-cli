"""
Keeps list of hidden/dynamic imports that is being used in SAM CLI, so that pyinstaller can include these packages
"""

import pkgutil
from types import ModuleType
from typing import Set


def _raise(name: str) -> None:
    raise ImportError(f"Failed to import package {name} while collecting hidden imports")


def walk_modules(module: ModuleType, visited: Set[str]) -> None:
    """Find all modules under a parent module and add their names to visited

    pkgutil.walk_packages already descends into every subpackage (importing it to read its __path__), so a
    single walk covers the whole tree. Import errors are raised, not skipped, so a broken module is not
    silently left out of the hidden imports.
    """
    visited.update(pkg.name for pkg in pkgutil.walk_packages(module.__path__, module.__name__ + ".", onerror=_raise))


samcli_modules = set(["samcli"])
samcli = __import__("samcli")
walk_modules(samcli, samcli_modules)

SAM_CLI_HIDDEN_IMPORTS = list(samcli_modules) + [
    "cookiecutter.extensions",
    "text_unidecode",
    "samtranslator",
    "aws_lambda_builders.workflows",
    "configparser",
    "dateparser",
    "jsonschema",
    "cfnlint",
    "networkx.generators",
]
