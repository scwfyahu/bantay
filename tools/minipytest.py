"""A ~120-line pytest stand-in, so the suite runs on a bare Python install.

It supports exactly what this repo's tests use: `tmp_path`, `monkeypatch`,
`pytest.raises(match=...)` and `pytest.mark.skipif`. Nothing else, on purpose.

    python bantay.py test
"""
from __future__ import annotations

import contextlib
import importlib.util
import inspect
import io
import os
import re
import shutil
import sys
import tempfile
import traceback
import types
from pathlib import Path


# --------------------------------------------------------------------------
# the fake `pytest` module the test files import
# --------------------------------------------------------------------------
class _Skipped(Exception):
    pass


def _make_pytest() -> types.ModuleType:
    mod = types.ModuleType("pytest")

    class _Raises:
        def __init__(self, exc, match=None):
            self.exc = exc
            self.match = match

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            if exc_type is None:
                raise AssertionError("DID NOT RAISE %s" % self.exc)
            if not issubclass(exc_type, self.exc):
                return False
            if self.match and not re.search(self.match, str(exc)):
                raise AssertionError("exception %r did not match %r" % (str(exc), self.match))
            return True

    def raises(exc, match=None):
        return _Raises(exc, match)

    class _Mark:
        @staticmethod
        def skipif(condition, reason=""):
            def deco(fn):
                fn.__skip__ = (bool(condition), reason)
                return fn
            return deco

        @staticmethod
        def skip(reason=""):
            def deco(fn):
                fn.__skip__ = (True, reason)
                return fn
            return deco

    mod.raises = raises
    mod.mark = _Mark()
    mod.fixture = lambda *a, **k: (a[0] if a and callable(a[0]) else (lambda f: f))
    mod.skip = lambda reason="": (_ for _ in ()).throw(_Skipped(reason))
    return mod


class MonkeyPatch:
    def __init__(self):
        self._undo = []

    def setenv(self, key, value):
        old = os.environ.get(key)
        self._undo.append(("env", key, old))
        os.environ[key] = str(value)

    def delenv(self, key, raising=True):
        old = os.environ.get(key)
        if old is None and raising:
            raise KeyError(key)
        self._undo.append(("env", key, old))
        os.environ.pop(key, None)

    def setattr(self, target, name, value):
        old = getattr(target, name, None)
        self._undo.append(("attr", target, name, old))
        setattr(target, name, value)

    def undo(self):
        for entry in reversed(self._undo):
            if entry[0] == "env":
                _, key, old = entry
                if old is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old
            else:
                _, target, name, old = entry
                setattr(target, name, old)
        self._undo.clear()


# --------------------------------------------------------------------------
# runner
# --------------------------------------------------------------------------
def _load_module(path: str):
    name = "mp_" + os.path.basename(path)[:-3]
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _call(fn, tmp_root: str, tmp_mp: MonkeyPatch):
    import inspect
    kwargs = {}
    for name in inspect.signature(fn).parameters:
        if name == "tmp_path":
            d = tempfile.mkdtemp(dir=tmp_root)
            kwargs[name] = Path(d)
        elif name == "monkeypatch":
            kwargs[name] = tmp_mp
        elif name == "capsys":
            kwargs[name] = None
    return fn(**kwargs)


def run(tests_dir: str, verbose: bool = False) -> int:
    sys.modules.setdefault("pytest", _make_pytest())
    if not os.path.isdir(tests_dir):
        print("no tests directory: %s" % tests_dir, file=sys.stderr)
        return 1
    tmp_root = tempfile.mkdtemp(prefix="bantay-tests-")
    passed = failed = skipped = 0
    failures = []
    try:
        files = sorted(f for f in os.listdir(tests_dir)
                       if f.startswith("test_") and f.endswith(".py"))
        for name in files:
            path = os.path.join(tests_dir, name)
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    mod = _load_module(path)
            except Exception:
                failed += 1
                failures.append((name, "import", traceback.format_exc()))
                print("FAIL  %s (import)" % name)
                continue
            for attr in sorted(dir(mod)):
                if not attr.startswith("test_"):
                    continue
                fn = getattr(mod, attr)
                if not callable(fn):
                    continue
                skip = getattr(fn, "__skip__", None)
                if skip and skip[0]:
                    skipped += 1
                    if verbose:
                        print("SKIP  %s::%s (%s)" % (name, attr, skip[1]))
                    continue
                if inspect.iscoroutinefunction(fn) or inspect.isgeneratorfunction(fn):
                    # A test this runner cannot execute must not be counted as a pass.
                    failed += 1
                    failures.append((name, attr,
                                     "%s is a %s; this runner executes neither"
                                     % (attr, "coroutine" if inspect.iscoroutinefunction(fn)
                                        else "generator")))
                    print("FAIL  %s::%s (not executable here)" % (name, attr))
                    continue
                mp = MonkeyPatch()
                try:
                    with contextlib.redirect_stdout(io.StringIO()):
                        _call(fn, tmp_root, mp)
                    passed += 1
                    if verbose:
                        print("ok    %s::%s" % (name, attr))
                except _Skipped:
                    skipped += 1
                except BaseException as exc:  # incl. SystemExit: a test cannot exit the runner
                    failed += 1
                    failures.append((name, attr, traceback.format_exc()))
                    print("FAIL  %s::%s" % (name, attr))
                    if isinstance(exc, KeyboardInterrupt):
                        raise
                finally:
                    mp.undo()
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    for name, attr, tb in failures:
        print("\n--- %s::%s ---\n%s" % (name, attr, tb.rstrip()))
    total = passed + failed
    print("\n%d passed, %d failed, %d skipped" % (passed, failed, skipped))
    return 0 if failed == 0 and total > 0 else 1


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    tests_dir = argv[0] if argv else os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests")
    return run(tests_dir, verbose="-v" in argv)


if __name__ == "__main__":
    raise SystemExit(main())
