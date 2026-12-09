"""Run the standalone editorial and prose benchmark regressions without a provider."""

from __future__ import annotations

import importlib
import inspect
import unittest
from pathlib import Path


def suite() -> unittest.TestSuite:
    root = Path(__file__).resolve().parent
    paths = sorted(root.glob("test_prose*.py"))
    paths.append(root / "test_standalone_paper_revision.py")
    result = unittest.TestSuite()
    loader = unittest.TestLoader()
    for path in paths:
        module = importlib.import_module(path.stem)
        tests = loader.loadTestsFromModule(module)
        # Earlier experimental modules use plain provider-free test functions.
        for name, function in inspect.getmembers(module, inspect.isfunction):
            if name.startswith("test_") and function.__module__ == module.__name__:
                if inspect.signature(function).parameters:
                    raise RuntimeError(f"Unbound test fixture: {path.name}:{name}")
                tests.addTest(unittest.FunctionTestCase(function))
        if not tests.countTestCases():
            raise RuntimeError(f"No benchmark tests discovered in {path.name}")
        result.addTests(tests)
    return result


if __name__ == "__main__":
    outcome = unittest.TextTestRunner(verbosity=2).run(suite())
    raise SystemExit(not outcome.wasSuccessful())
