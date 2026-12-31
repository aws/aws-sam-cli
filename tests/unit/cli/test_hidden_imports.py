import importlib
import sys
import tempfile
from pathlib import Path
from unittest import TestCase

from samcli.cli.hidden_imports import walk_modules


class TestWalkModules(TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        sys.path.insert(0, str(self.root))

    def tearDown(self):
        sys.path.remove(str(self.root))
        for name in [m for m in sys.modules if m.split(".")[0] in ("walkpkg", "brokenpkg")]:
            del sys.modules[name]
        self._tmp.cleanup()

    def _write(self, relative_path, content=""):
        path = self.root.joinpath(relative_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def test_collects_modules_of_nested_packages(self):
        self._write("walkpkg/__init__.py")
        self._write("walkpkg/top.py")
        self._write("walkpkg/sub/__init__.py")
        self._write("walkpkg/sub/mid.py")
        self._write("walkpkg/sub/deeper/__init__.py")
        self._write("walkpkg/sub/deeper/leaf.py")
        visited = {"walkpkg"}

        walk_modules(importlib.import_module("walkpkg"), visited)

        self.assertEqual(
            visited,
            {
                "walkpkg",
                "walkpkg.top",
                "walkpkg.sub",
                "walkpkg.sub.mid",
                "walkpkg.sub.deeper",
                "walkpkg.sub.deeper.leaf",
            },
        )

    def test_raises_when_a_package_cannot_be_imported(self):
        self._write("brokenpkg/__init__.py")
        self._write("brokenpkg/sub/__init__.py", "import module_that_does_not_exist\n")

        with self.assertRaises(ImportError):
            walk_modules(importlib.import_module("brokenpkg"), {"brokenpkg"})
