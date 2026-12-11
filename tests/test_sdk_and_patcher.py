"""Standard-Python unit tests for ClampPVM Python SDK and CPython patcher."""

from __future__ import annotations

import importlib.util
import io
import math
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import clamp_pvm  # noqa: E402


class FakeClampSys:
    def __init__(self) -> None:
        self.mode = False
        self.bounds = (0, 100)
        self.clamped_count = 0

    def set_clamp_mode(self, enabled: bool) -> None:
        self.mode = bool(enabled)

    def get_clamp_mode(self) -> bool:
        return self.mode

    def set_clamp_bounds(self, lo: float, hi: float) -> None:
        self.bounds = (lo, hi)

    def get_clamp_bounds(self):
        return self.bounds

    def get_clamp_stats(self):
        return {"clamped_count": self.clamped_count}

    def reset_clamp_stats(self) -> None:
        self.clamped_count = 0


def _create_mock_cpython(root: Path) -> None:
    for rel in ("Include/internal", "Python", "Lib"):
        (root / rel).mkdir(parents=True, exist_ok=True)
    (root / "Include" / "internal" / "pycore_ceval.h").write_text(
        '#include "pycore_pystate.h"\n', encoding="utf-8"
    )
    (root / "Makefile.pre.in").write_text("Python/ceval.o \\\n", encoding="utf-8")
    (root / "Python" / "getversion.c").write_text(
        'const char *buildinfo_format = "%.80s (%.80s) %.80s";\n'
        'const char *buildinfo_format = "%.80s free-threading build (%.80s) %.80s";\n',
        encoding="utf-8",
    )
    (root / "Python" / "sysmodule.c").write_text(
        '#include "pycore_sysmodule.h"\n'
        "static PyMethodDef sys_methods[] = {\n    {NULL, NULL}\n};\n"
        "_PySys_Create(PyThreadState *tstate, PyObject **sysmod_p)\n{\n}\n",
        encoding="utf-8",
    )
    (root / "Python" / "bytecodes.c").write_text(
        "        op(_BINARY_OP_ADD_INT, (left, right -- res)) {\n"
        "        }\n"
        "        specializing op(_SPECIALIZE_BINARY_OP, (counter/1, lhs, rhs -- lhs, rhs)) {\n"
        "            #if ENABLE_SPECIALIZATION\n"
        "            if (ADAPTIVE_COUNTER_TRIGGERS(counter)) {\n"
        "        }\n"
        "        op(_BINARY_OP, (lhs, rhs -- res, l, r)) {\n"
        "            PyObject *lhs_o = PyStackRef_AsPyObjectBorrow(lhs);\n"
        "            PyObject *rhs_o = PyStackRef_AsPyObjectBorrow(rhs);\n\n"
        "            assert(_PyEval_BinaryOps[oparg]);\n"
        "            PyObject *res_o = _PyEval_BinaryOps[oparg](lhs_o, rhs_o);\n"
        "            if (res_o == NULL) {\n"
        "                ERROR_NO_POP();\n"
        "            }\n"
        "            res = PyStackRef_FromPyObjectSteal(res_o);\n",
        encoding="utf-8",
    )
    (root / "Python" / "flowgraph.c").write_text(
        "    switch (op) {\n"
        "        case NB_ADD:\n"
        "            result = PyNumber_Add(left, right);\n"
        "            break;\n"
        "        case NB_SUBTRACT:\n"
        "            result = PyNumber_Subtract(left, right);\n"
        "            break;\n"
        "        case NB_MULTIPLY:\n"
        "            result = const_folding_safe_multiply(left, right);\n"
        "            break;\n",
        encoding="utf-8",
    )
    (root / "Lib" / "platform.py").write_text(
        "        cpython_sys_version_parser = re.compile(\n"
        "            r'([\\w.+]+)\\s*'  # \"version<space>\"\n"
        "            r'(?:free-threading build\\s+)?' # \"free-threading-build<space>\"\n"
        "            r'\\(#?([^,]+)'  # \"(#buildno\"\n",
        encoding="utf-8",
    )


class TestClampSDKAndPatcher(unittest.TestCase):
    def test_bounds_validation_rejects_bool_nan_and_inverted(self) -> None:
        with self.assertRaises(TypeError):
            clamp_pvm.set_bounds(True, 10)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            clamp_pvm.ClampContext("a", 10)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            clamp_pvm.set_bounds(math.nan, 10)
        with self.assertRaises(ValueError):
            clamp_pvm.set_bounds(50, 10)

    def test_clamp_scope_and_context_restore_state(self) -> None:
        fake = FakeClampSys()
        with (
            mock.patch.object(sys, "set_clamp_mode", fake.set_clamp_mode, create=True),
            mock.patch.object(sys, "get_clamp_mode", fake.get_clamp_mode, create=True),
            mock.patch.object(sys, "set_clamp_bounds", fake.set_clamp_bounds, create=True),
            mock.patch.object(sys, "get_clamp_bounds", fake.get_clamp_bounds, create=True),
            mock.patch.object(sys, "get_clamp_stats", fake.get_clamp_stats, create=True),
            mock.patch.object(sys, "reset_clamp_stats", fake.reset_clamp_stats, create=True),
        ):
            with clamp_pvm.clamp_scope(-10, 10):
                self.assertTrue(clamp_pvm.get_mode())
                self.assertEqual(clamp_pvm.get_bounds(), (-10, 10))
            self.assertFalse(clamp_pvm.get_mode())
            self.assertEqual(clamp_pvm.get_bounds(), (0, 100))

            with self.assertRaises(RuntimeError):
                with clamp_pvm.ClampContext(1, 5):
                    self.assertTrue(clamp_pvm.get_mode())
                    raise RuntimeError("inner failure")
            self.assertFalse(clamp_pvm.get_mode())

    def test_patch_cpython_applies_and_checks_anchors(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "patch_cpython", PROJECT_ROOT / "scripts" / "patch_cpython.py"
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _create_mock_cpython(repo)
            with redirect_stdout(io.StringIO()):
                mod.patch_cpython(str(repo))

            self.assertIn("_Py_Clamp_Apply", (repo / "Python" / "bytecodes.c").read_text(encoding="utf-8"))
            self.assertIn("ClampPVM", (repo / "Lib" / "platform.py").read_text(encoding="utf-8"))
            # Second pass idempotent
            bc_before = (repo / "Python" / "bytecodes.c").read_text(encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                mod.patch_cpython(str(repo))
            self.assertEqual((repo / "Python" / "bytecodes.c").read_text(encoding="utf-8"), bc_before)

        with tempfile.TemporaryDirectory() as tmp2:
            repo2 = Path(tmp2)
            _create_mock_cpython(repo2)
            (repo2 / "Include" / "internal" / "pycore_ceval.h").write_text("// missing\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                with redirect_stdout(io.StringIO()):
                    mod.patch_cpython(str(repo2))


if __name__ == "__main__":
    unittest.main()
