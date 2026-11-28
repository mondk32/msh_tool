# msh_tool

Split one big single-file Python program into a package of small modules, or merge the package back into one runnable file. One script, two commands, standard library only.

It was written for [MshCode](https://github.com/noodcon0312/Msh-Code) (`mshcode.py`, about 11,000 lines), but it works on any file that is organised in sections marked by comment lines (see [Requirements](#requirements)).

```
python msh_tool.py split mshcode.py -o out              # one file  -> launcher + package
python msh_tool.py merge out/msh -o mshcode_single.py   # package   -> one file
```

## Why

A single 11k-line file is hard to navigate and review. A package of focused modules is easier to maintain. A single file is easier to copy, download and run. `msh_tool` lets you move between the two without rewriting anything by hand, and the program behaves the same in both forms.

## Quick start

```bash
# 1. See what the split would do (writes nothing)
python msh_tool.py split mshcode.py --plan

# 2. Do it
python msh_tool.py split mshcode.py -o out

# 3. Run the result
cd out
python mshcode.py            # same as before
python mshcode.py test       # the program's own self-tests

# 4. Later, if you want one file again
python msh_tool.py merge msh -o mshcode_single.py
python mshcode_single.py test
```

`split` writes:

```
out/
  mshcode.py          launcher (keeps `python mshcode.py` working)
  msh/
    __init__.py       imports every module, in dependency order
    __main__.py       `python -m msh`
    cli.py            entry point
    ARCHITECTURE.md   table of modules: size, purpose, what each calls into
    constants.py, ui.py, config.py, ...   the code
```

## Options

```
split SOURCE [-o OUT] [--pkg NAME] [--plan]
    -o, --out OUT     output folder (default: split_out)
    --pkg NAME        package name (default: msh)
    --plan            print the plan only: modules, sizes, dependencies

merge PACKAGE [-o FILE]
    PACKAGE           the folder that contains __init__.py
    -o, --out FILE    output file (default: mshcode_single.py)
```

## How `split` works

1. **Sections.** The file is cut at lines of the form `# ------ title`. Each top-level statement, together with the comments just above it, goes to a module chosen by `SECTION_MAP`. Inside big grab-bag sections, `NAME_RULES` can send individual names to a finer module. Both tables are at the top of the script.
2. **Names.** The code is read with `ast`, and a real scope analysis (parameters, locals, class bodies, comprehensions, `global`) decides which names are module globals. A local variable that happens to be called `p` or `files` is never touched. Comments and formatting are preserved, because edits are made in place on the source text.
3. **Imports.** Every module gets only the standard-library imports it uses, plus imports of the sibling modules it needs. Programs like this are usually one big circle of functions calling each other, so sibling imports are placed at the **bottom** of each module, after everything it defines. That way a circular import never meets a half-built module.
4. **Names written `module.name`.** A name that is rebound with `global`, patched by the tests, or defined inside an `if`/`try` is not copied with `from .x import name` (the copy would go stale). It is written `module.name` instead, so it is always looked up fresh. The command prints the list.
5. **Tests.** If the program's self-tests patch names in "the module", a small helper (`_AllModules`) is added so each name is patched in the module that owns it. `__file__` is replaced by `SELF_FILE`, and the `if __name__ == "__main__":` block becomes `cli.run()`.

### Safety nets

`split` aborts, with a message, when:

- two modules would define the same top-level name;
- module-level (import-time) dependencies form a circle;
- an edit does not land exactly on the name it should change;
- its simulation of `import <package>` finds a module that would run while something it needs is still starting up. The message names the pair to add to `QUALIFY_PAIRS`.

## How `merge` works

- Modules are concatenated in the order `__init__.py` imports them, `cli` last.
- The standard-library imports of all modules are merged into one block at the top. Every `from .x import ...` and `from . import x` is dropped.
- `module.name` becomes `name` again. A function that assigns such a name gets `global name` back; otherwise the assignment would silently become a local variable.
- `SELF_FILE` becomes `__file__`, `cli.run()` becomes the `__main__` block, and the test helper is turned back into its original form.
- It stops if two modules define the same top-level name, and it compiles the result before writing it.

## Verified on MshCode

On the 11,348-line `mshcode.py` (Linux, Python 3.12):

- the split gives 41 modules and all 253 self-tests pass, as they do on the original;
- the program prints byte-identical output for the same input in both forms;
- static analysis finds no undefined names;
- 659 of 662 top-level definitions are AST-identical to the original; the other 3 are the intentional changes above (`__file__`, the removed `global LIVE`, the test helper);
- split, then merge, gives 662 of 662 identical definitions and 253 of 253 passing tests;
- the split program starts faster (about 74 ms against 188 ms), because modules are cached as `.pyc`.

The Windows-only code paths were checked statically only. After splitting your own copy, run its tests on the platforms you care about.

## Requirements

- Python 3.8+ to run the tool, and for the generated package. Python **3.12+ is recommended for `split`**: before 3.12 the positions of names inside f-strings are unreliable. Every edit is verified, so a bad one stops the tool instead of corrupting code.
- The source file needs `# ------ title` section comments (at least ten dashes). Without them there is nothing to cut at.
- Each statement must be on its own line (no `a = 1; b = 2` at top level).

## Maintaining the result

- After splitting, edit the package directly. Do not re-run `split` over a package you have edited by hand: it rewrites `msh/` from scratch.
- To add a function, put it in the module where it belongs and add `from .other import name` for any sibling names it uses, in the block at the bottom of the module. A missing import shows up in `pyflakes` and in the self-tests.
- If you get a circular-import error at startup, a module-level statement (a default argument, a decorator, a base class, a top-level call) needs another module while that module is still starting. Move that code into a function.
- To re-split a newer upstream single file, run `split --plan` first and read the warnings. New sections you did not list in `SECTION_MAP` get an automatic module name, and new names are not routed by `NAME_RULES` unless you add them.

## Limitations

- `SECTION_MAP`, `NAME_RULES` and `MODULE_DOCS` are tailored to MshCode. For another program, edit them (or leave them: unknown sections become modules named after their title).
- The self-test rewriting assumes the test code uses `sys.modules[__name__]` and `mock.patch.dict(globals(), ...)`. If your tests do something else, `split` warns that the pattern was not found and the tests need a manual fix.
- Names looked up dynamically by string (for example through `globals()[name]`) cannot be detected. List such names in `FORCE_QUALIFIED`.

## License

MIT. See [LICENSE](LICENSE).
