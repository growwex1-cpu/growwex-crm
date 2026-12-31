#!/usr/bin/env python3
"""
Tiny undefined-name checker (stand-in for pyflakes when it is not installed): reports any Name that is read but
never bound anywhere in the module (import, def, class, assignment, argument, loop/with/except target, comprehension).
Catches the classic 'forgot to import X' error that py_compile cannot see. Usage: check_names.py file.py ...
"""
import ast, builtins, sys

def bound_names(tree):
    names = set(dir(builtins)) | {"__file__", "__name__", "__doc__"}
    for n in ast.walk(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                names.add((a.asname or a.name).split(".")[0])
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(n.name)
            if not isinstance(n, ast.ClassDef):
                args = n.args
                for a in args.posonlyargs + args.args + args.kwonlyargs:
                    names.add(a.arg)
                if args.vararg: names.add(args.vararg.arg)
                if args.kwarg: names.add(args.kwarg.arg)
        elif isinstance(n, ast.Lambda):
            for a in n.args.args + n.args.kwonlyargs: names.add(a.arg)
            if n.args.vararg: names.add(n.args.vararg.arg)
            if n.args.kwarg: names.add(n.args.kwarg.arg)
        elif isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            names.add(n.id)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            names.add(n.name)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            names.update(n.names)
    return names

bad = 0
for path in sys.argv[1:]:
    tree = ast.parse(open(path, encoding="utf-8").read(), path)
    known = bound_names(tree)
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id not in known:
            print(f"{path}:{n.lineno}: undefined name '{n.id}'")
            bad += 1
sys.exit(1 if bad else 0)
