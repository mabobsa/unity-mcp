import importlib.util
from pathlib import Path


spec = importlib.util.spec_from_file_location(
    "runtime_snapshot", Path(__file__).resolve().parents[2] / "tools" / "runtime_snapshot.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_runtime_comparison_detects_downgrade_and_extra_or_missing_dependencies():
    expected = {"python": {"version": "3.14.2"},
                "distributions": {"mcp": "1.30.0", "fastmcp": "3.4.8"}}
    actual = {"python": {"version": "3.14.2"},
              "distributions": {"mcp": "1.25.0", "pytest": "8.0.0"}}
    assert module.differences(expected, actual) == [
        "fastmcp: expected 3.4.8, found None",
        "mcp: expected 1.30.0, found 1.25.0",
        "pytest: expected None, found 8.0.0",
    ]


def test_runtime_comparison_detects_python_change_but_ignores_environment_path():
    expected = {"python": {"version": "3.14.2"}, "distributions": {},
                "sourceExecutable": "source/python.exe"}
    actual = {**expected, "sourceExecutable": "prepared/python.exe"}
    assert module.differences(expected, actual) == []
    actual["python"] = {"version": "3.14.1"}
    assert module.differences(expected, actual)[0].startswith("Python mismatch")
