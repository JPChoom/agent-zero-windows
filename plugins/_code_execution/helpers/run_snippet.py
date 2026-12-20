"""Run one `runtime=python` snippet on a native Windows install.

    python run_snippet.py <file>

The code arrives in a file because PowerShell cannot take it on the command
line: POSIX quoting breaks, and a multi-line argument leaves the persistent
console at its ">>" prompt for good. The file is deleted once read. Imports
resolve from the working folder, a trailing expression is printed, and
top-level `await` works, as the IPython call this replaces would have done.
"""

import ast
import asyncio
import inspect
import os
import sys
import traceback


def main() -> int:
    path = sys.argv[1]
    with open(path, encoding="utf-8-sig") as handle:
        source = handle.read()
    try:
        os.remove(path)
    except OSError:
        pass
    sys.argv = ["-c"]
    sys.path[0] = ""  # the working folder, as with `python -c`
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    scope = {"__name__": "__main__", "__builtins__": __builtins__}
    flags = ast.PyCF_ALLOW_TOP_LEVEL_AWAIT

    with asyncio.Runner() as runner:

        def run(tree, mode):
            code = compile(tree, "<code>", mode, flags=flags)
            value = eval(code, scope)
            return runner.run(value) if code.co_flags & inspect.CO_COROUTINE else value

        try:
            tree = compile(source, "<code>", "exec", flags=ast.PyCF_ONLY_AST | flags)
            last = None
            if tree.body and isinstance(tree.body[-1], ast.Expr) and not source.rstrip().endswith(";"):
                last = tree.body.pop()
            run(tree, "exec")
            if last is not None:
                value = run(ast.Expression(last.value), "eval")
                if value is not None:
                    print(repr(value))
        except SystemExit:
            raise
        except BaseException as error:
            # Start the traceback at the snippet, not in this runner.
            frame = error.__traceback__
            while frame is not None and frame.tb_frame.f_code.co_filename != "<code>":
                frame = frame.tb_next
            traceback.print_exception(type(error), error, frame or error.__traceback__)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
