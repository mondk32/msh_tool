#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""msh_tool.py - two tools in one file: SPLIT one big Python file into a package of modules, and MERGE the package back into one file.

    python msh_tool.py split mshcode.py -o out            # -> out/mshcode.py (launcher) + out/msh/*.py
    python msh_tool.py split mshcode.py --plan            # only show the plan (modules, sizes, dependencies)
    python msh_tool.py merge out/msh -o mshcode_single.py # -> one runnable file again

========================  SPLIT  ========================
  1. Sections.  The file is cut at the `# ------ title` comment lines; every top-level statement (with the comments just above it)
     goes to a module chosen by SECTION_MAP, optionally overridden per name by NAME_RULES.  Edit those two tables to taste.
  2. Names.  The code is read with `ast`; a real scope analysis (parameters, locals, class bodies, comprehensions, `global`)
     decides which names are the global ones, so a local variable called `p` or `files` is never touched.
  3. Imports.  Each module gets exactly the standard-library imports it uses plus imports of the sibling modules it needs, at its
     BOTTOM (after everything it defines), because the functions call each other in a circle. A name that is rebound with `global`,
     patched by the tests or defined inside an if/try is written `module.name` instead of being copied.
  4. Tests.  The self-tests patch names in "the module"; a small helper (_AllModules) finds the module that owns a name.
  5. Safety nets.  Aborts on a name defined in two modules, on an import-time circle, on an edit that misses its target, or when its
     simulation of `import msh` finds a module running while something it needs is still starting up.
  Best run with Python 3.12+ (older versions give wrong column positions inside f-strings; every edit is verified).

========================  MERGE  ========================
  * order   : modules in the order msh/__init__.py imports them, `cli` last.
  * imports : standard-library imports of all modules merged at the top; every `from .x import ...` / `from . import x` is dropped.
  * names   : `module.name` -> `name`; a function that assigns such a name gets `global name` back.
  * special : SELF_FILE -> `__file__`; cli.run() -> the `if __name__ == "__main__":` block; the test helper is turned back.
  * safety  : stops if two modules define the same top-level name; the result is compiled before it is written.

The generated package runs on Python 3.8+.
"""
import argparse
import ast
import collections
import os
import re
import sys

_MATCH_BIND = tuple(getattr(ast, x) for x in ("MatchAs", "MatchStar") if hasattr(ast, x))
_MATCH_MAP = tuple(getattr(ast, x) for x in ("MatchMapping",) if hasattr(ast, x))
_COMPOUND = tuple(getattr(ast, x) for x in ("If", "Try", "For", "While", "With", "Match") if hasattr(ast, x))

# ------------------------------------------------------------------ the plan: edit these tables
PKG = "msh"

# First match wins.  Key = start of the section title (lower case).  Sections that map to the same module are merged.
SECTION_MAP = [
    ("error families", "constants"), ("paths, constants", "constants"), ("ui:", "ui"), ("configuration", "config"),
    ("tools (schema", "tool_schema"), ("permission modes", "permissions"), ("utilities", "utils"),
    ("markdown", "md_render"), ("mcp client", "mcp_client"), ("mcp oauth", "mcp_oauth"),
    ("running shell commands", "shell"), ("windows sandbox", "win_sandbox"), ("sandbox: firejail", "sandbox"),
    ("guard:", "guard"), ("commands that run outside", "cmd_policy"), ("read / write / edit", "fileops"),
    ("agents.md", "agents_md"), ("history:", "chat_history"), ("search: web", "web"), ("skill / memory / mcp", "skills"),
    ("calling the model", "llm_openai"), ("price:", "price"), ("anthropic messages", "llm_anthropic"),
    ("chats stored", "chats"), ("/redo checkpoint", "checkpoint"), ("input line at the bottom", "live"),
    ("box asking the user", "menus"), ("arrow-key menus", "menus"), ("background commands", "bgjobs"),
    ("fast ai", "fastai"), ("agent loop", "agent_loop"), ("real context", "agent_loop"), ("/ commands", "commands"),
    ("paths that work", "utils"), ("/export and /import", "transfer"), ("/login", "login"), ("/setting", "settings_cmds"),
    ("run one turn", "main_loop"), ("self-tests", "selftest"),
]

# Finer cuts inside big grab-bag sections: (module, regex that must fully match one name of the statement, section title prefix).
# For statements that bind no name (assert, if, ...) the names they USE are matched instead.
NAME_RULES = [
    ("prompts", r"env_line|about_block|skills_line|SYS_PARTS|NOTE_MARK|FROZEN|freeze_on|stable_tools|sys_parts|render_system|frozen|"
                r"sys_change_lines|sys_delta|sys_unsee|build_system|SUB_PART_KEYS|SUB_CHANGE_NOTE|sub_parts|sub_render|sub_frozen|"
                r"sub_delta|sub_tools_now|sub_system", "utilities"),
    ("clipboard", r"copy_text|clipboard_image|as_image_path|grab_images", "utilities"),
    ("marketplace", r"MARKETS|MARKET_\w+|market_\w+|hf_get|fetch_hf|cmd_market", "skill / memory / mcp"),
    ("tool_exec", r"tool_memory|tool_mcp|exec_tool", "skill / memory / mcp"),
    ("subagent", r"SUB_TOOLS|sub_tools|job_mcp|mcp_names|request_sub_mcp|sub_exec|SubAgent|pick_sub_model|tool_sub",
     "background commands"),
]

MODULE_DOCS = {
    "constants": "Error families, data-folder paths and other constants. Imports nothing from this package.",
    "ui": "Colors, symbols, one-line printing helpers, boxes and input prompts.",
    "config": "config.json: load/save, API keys, and the shared STATE object.",
    "tool_schema": "Tool definitions (one schema for function calling and for <tool> text tags).",
    "permissions": "Permission modes (Shift+Tab), step limits, key shortcuts, tool lists per mode.",
    "utils": "Small helpers: dates, text trimming, model keys, cross-platform paths.",
    "prompts": "Builds the system prompt (frozen parts, deltas) for the main AI and the Sub-Agents.",
    "clipboard": "Copy to clipboard, paste images, attach images to a message.",
    "md_render": "Markdown rendering in the terminal (streaming).",
    "mcp_client": "MCP client: stdio and http servers.",
    "mcp_oauth": "MCP OAuth (authorization standard): discovery, PKCE login, refresh, tokens.",
    "shell": "Running shell commands, killing process trees, Windows console/codec fallbacks.",
    "win_sandbox": "Optional Windows sandbox (mshbox): download, pin, run commands inside it.",
    "sandbox": "firejail (Linux) / sandbox-exec (macOS) command wrappers.",
    "guard": "A cheap speed bump for what AI agents most often get wrong (paths, rm -rf, ...).",
    "cmd_policy": "Commands that run outside a sandbox: allow / ask / deny, read-only detection, 'Always' memory.",
    "fileops": "Read / write / edit file tools (encoding, freshness check, snippets).",
    "agents_md": "AGENTS.md discovery and injection.",
    "chat_history": "History tool: lets the AI look up the main conversation.",
    "web": "Web search (several engines) and page reading.",
    "skills": "Skills: parse, discover, install from GitHub, list, remove, update, skill pack.",
    "marketplace": "/market: skill index from Hugging Face, preview and install.",
    "tool_exec": "Memory and MCP tools plus the single dispatcher exec_tool().",
    "llm_openai": "Calling the model: OpenAI-compatible streaming, tool-call parsing, message preparation.",
    "price": "Money spent per chat, prices from OpenRouter, optional maximum per chat.",
    "llm_anthropic": "Anthropic Messages API, Codex and Copilot adapters, and chat_stream().",
    "chats": "Chats stored on disk.",
    "checkpoint": "/redo checkpoints: shadow git for the working directory + journal for outside paths.",
    "live": "Input line at the bottom while the AI runs on a background thread; raw key reading.",
    "menus": "Arrow-key menus, confirm boxes, delete/trash helpers, tool_request.",
    "bgjobs": "Background commands (BgJob) and their notification queue.",
    "subagent": "Sub-Agents: their tools, MCP access, execution loop.",
    "fastai": "Fast AI: a quick, cheap helper model (titles, command gate, /btw).",
    "agent_loop": "Tool result display, context-window detection, auto compaction.",
    "commands": "/connect, /model, /compact, /copy, /redo and friends.",
    "transfer": "/export and /import: all MshCode data <-> one zip.",
    "login": "/login, /logout, /reload and provider logins.",
    "settings_cmds": "/setting, /key, /mode.",
    "main_loop": "run_turn, the REPL, line editing, main().",
    "selftest": "Self-tests: python mshcode.py test [-v] [-k PATTERN] [-f].",
    "cli": "Entry point: runs the self-tests or the program.",
}

# Escape hatches, normally empty. The script already writes `module.name` for names that are rebound with `global`, patched by the
# tests or defined inside an if/try. Add here what it cannot see: a name you rebind or patch some other way, or a pair of modules
# whose import order the simulation complains about (the message tells you which pair).
FORCE_QUALIFIED = {'C_STRONG', 'C_MENU_SEL', 'RES', 'C_HEAD2', 'Y_BOX_LINE', 'C_DIFF_DEL', 'C_TABLE_HEAD', 'C_HEAD3', 'ACC', 'C_QUOTE', 'PROMPT', 'C_EM', 'Y_BTN_R', 'C_NUMBER', 'C_RESULT_ERR', 'C_MENU_OFF', 'WARN', 'C_TOOL_NAME', 'C_RULE', 'C_STATUS', 'C_BTN', 'C_FENCE', 'C_BOX_TITLE', 'Y_CODE_TOP', 'Y_CHECK_OFF', 'ERR', 'Y_CODE_BAR', 'DOT', 'C_INPUT', 'C_MENU_ACT', 'C_BTN_SEL', 'HR', 'TICK', 'BAR', 'C_LINK', 'C_TABLE_LINE', 'Y_CHECK_ON', 'BUL', 'C_BOX', 'Y_BTN_L', 'Y_BOX_BL', 'C_DIFF_ADD', 'C_THINK', 'Y_BOX_TL', 'C_DIFF_MORE', 'C_MENU_TITLE', 'Y_BOX_SIDE', 'C_BULLET', 'WARN_SYM', 'Y_DIFF_ADD', 'C_MENU_HINT', 'C_RESULT', 'DIM', 'C_USER', 'C_TOOL', 'Y_DIFF_DEL', 'C_HEAD1', 'CROSS', 'C_CODEBLOCK', 'OK', 'C_LIVE', 'Y_POINTER', 'C_BOX_TEXT', 'QUO', 'CODE', 'SPIN'}   # names, e.g. {"STATE"}
QUALIFY_PAIRS = {("cd_choose_the_folder_the", "deep_extensions_loop_hoo"), ("main_loop", "deep_extensions_loop_hoo"), ("menus", "deep_extensions_loop_hoo"), ("subagent", "deep_extensions_loop_hoo")}     # (importing module, owner module), e.g. {("price", "llm_openai")}

# Names that stood for the file itself in the old single file.
SPECIAL_NAMES = {"__file__": "SELF_FILE"}
SELF_FILE_CODE = (
    "\n\n# Path of the program the user started (the launcher). It was `__file__` when everything lived in one file.\n"
    "SELF_FILE = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else os.path.abspath(__file__)\n")

# ------------------------------------------------------------------ adapting the self-tests (see point 4 in the docstring)
TEST_HELPER = '''

class _AllModules:
    """The old single file had ONE namespace and the tests patched and looked up names in it. The names now live in the modules of
    this package: this finds the module that owns a name, so `patched("confirm")` still replaces the real function."""

    def _mods(self):
        pre = __package__ + "."
        return [m for k, m in sorted(sys.modules.items()) if k.startswith(pre) and m is not None]

    def owner(self, name):
        found = [m for m in self._mods() if name in vars(m)]
        own = [m for m in found if getattr(vars(m)[name], "__module__", None) == m.__name__]  # defined here, not imported here
        if own or found:
            return (own or found)[0]
        raise AttributeError("no module of %s defines %r" % (__package__, name))

    def __getattr__(self, name):
        return getattr(self.owner(name), name)

    def patch_names(self, mapping):
        """Replaces what mock.patch.dict(globals(), {...}) did: each name is patched in the module that owns it."""
        import contextlib
        import unittest.mock as mock

        @contextlib.contextmanager
        def ctx():
            with contextlib.ExitStack() as st:
                for name, value in mapping.items():
                    st.enter_context(mock.patch.object(self.owner(name), name, value))
                yield
        return ctx()
'''
TEST_REWRITES = [  # (old text, new text, minimum number of times it must be found)
    ("me = sys.modules[__name__]", "me = _AllModules()", 1),
    ("return mock.patch.object(me, name, *a, **k)", "return mock.patch.object(me.owner(name), name, *a, **k)", 1),
    ("mock.patch.dict(globals(), ", "me.patch_names(", 1),
]

SECTION_RE = re.compile(r"^# -{10,} (.*)$")
HEADLINE = 110


class SplitError(Exception):
    pass


# ------------------------------------------------------------------ scope analysis
def _scope_binds(body, args=None, module_level=False):
    """Names bound in one scope (not in the scopes nested inside it). Returns (locals, names declared global)."""
    loc, glob = set(), set()
    if args is not None:
        loc.update(a.arg for a in args.posonlyargs + args.args + args.kwonlyargs)
        loc.update(a.arg for a in (args.vararg, args.kwarg) if a)

    def walk(n):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            loc.add(n.name)
            return
        if isinstance(n, ast.Lambda):
            return
        if isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            loc.update(x.target.id for x in ast.walk(n) if isinstance(x, ast.NamedExpr) and isinstance(x.target, ast.Name))
            return
        if isinstance(n, ast.Global):
            glob.update(n.names)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            loc.update((a.asname or a.name.split(".")[0]) for a in n.names if a.name != "*")
        elif isinstance(n, ast.ExceptHandler):
            if n.name and not module_level:
                loc.add(n.name)
        elif isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            loc.add(n.id)
        elif _MATCH_BIND and isinstance(n, _MATCH_BIND) and n.name:
            loc.add(n.name)
        elif _MATCH_MAP and isinstance(n, _MATCH_MAP) and n.rest:
            loc.add(n.rest)
        for c in ast.iter_child_nodes(n):
            walk(c)

    for s in body:
        walk(s)
    return loc - glob, glob


class _Scope:
    def __init__(self, kind, loc=(), glob=()):
        self.kind, self.loc, self.glob = kind, set(loc), set(glob)


class Walker:
    """Finds every use of a top-level name of ANOTHER module inside one top-level statement."""

    def __init__(self, owner, special, on_ref, on_global):
        self.owner, self.special, self.on_ref, self.on_global = owner, special, on_ref, on_global

    def run(self, stmt, deferred=False):
        self.stack = [_Scope("module")]
        self.deferred = 1 if deferred else 0
        self.v(stmt)

    def is_global(self, name):
        for i in range(len(self.stack) - 1, 0, -1):
            sc = self.stack[i]
            if name in sc.glob:
                return True
            if sc.kind == "class" and i != len(self.stack) - 1:
                continue  # a class body is not visible from the functions inside it
            if name in sc.loc:
                return False
        return True

    def v(self, n):
        m = getattr(self, "v_" + type(n).__name__, None)
        if m:
            m(n)
        else:
            for c in ast.iter_child_nodes(n):
                self.v(c)

    def v_Name(self, n):
        name = self.special.get(n.id, n.id)
        if name in self.owner and self.is_global(n.id):
            self.on_ref(n, name, self.deferred > 0)

    def v_Global(self, n):
        self.on_global(n)

    def _func(self, n, is_lambda):
        a = n.args
        if not is_lambda:
            for d in n.decorator_list:
                self.v(d)
        for d in a.defaults + [d for d in a.kw_defaults if d]:
            self.v(d)
        if not is_lambda:
            for arg in a.posonlyargs + a.args + a.kwonlyargs + [x for x in (a.vararg, a.kwarg) if x]:
                if arg.annotation:
                    self.v(arg.annotation)
            if n.returns:
                self.v(n.returns)
        body = [n.body] if is_lambda else n.body
        loc, glob = _scope_binds(body, a)
        self.stack.append(_Scope("func", loc, glob))
        self.deferred += 1
        for s in body:
            self.v(s)
        self.deferred -= 1
        self.stack.pop()

    def v_FunctionDef(self, n):
        self._func(n, False)

    v_AsyncFunctionDef = v_FunctionDef

    def v_Lambda(self, n):
        self._func(n, True)

    def v_ClassDef(self, n):
        for x in n.decorator_list + n.bases + [k.value for k in n.keywords]:
            self.v(x)
        loc, glob = _scope_binds(n.body)
        self.stack.append(_Scope("class", loc, glob))
        for s in n.body:
            self.v(s)
        self.stack.pop()

    def _comp(self, n):
        gens = n.generators
        self.v(gens[0].iter)
        targets = {x.id for g in gens for x in ast.walk(g.target) if isinstance(x, ast.Name)}
        self.stack.append(_Scope("comp", targets))
        for i, g in enumerate(gens):
            if i:
                self.v(g.iter)
            for c in g.ifs:
                self.v(c)
        for part in ((n.key, n.value) if isinstance(n, ast.DictComp) else (n.elt,)):
            self.v(part)
        self.stack.pop()

    v_ListComp = v_SetComp = v_DictComp = v_GeneratorExp = _comp


# ------------------------------------------------------------------ reading the source
class Chunk:
    """One top-level statement plus the comments/blank lines just above it."""

    def __init__(self, node, start, end, sec_title):
        self.node, self.start, self.end, self.sec_title = node, start, end, sec_title
        self.module = None
        self.names = set()
        self.conditional = False


def is_import_only(n):
    if isinstance(n, (ast.Import, ast.ImportFrom)):
        return True
    return isinstance(n, ast.Try) and all(isinstance(s, (ast.Import, ast.ImportFrom)) for s in n.body)


def adapt_tests(src, log):
    for old, new, need in TEST_REWRITES:
        if src.count(old) < need:
            log("WARNING: test helper pattern not found (%r): the self-tests may need a manual fix" % old)
        src = src.replace(old, new)
    marker = '\nif __name__ == "__main__":'
    if "_AllModules()" in src and marker in src:
        src = src.replace(marker, TEST_HELPER + "\n" + marker, 1)
    return src


def patch_targets(tree):
    out = set()
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        if isinstance(f, ast.Name) and f.id == "patched" and n.args and isinstance(n.args[0], ast.Constant) \
                and isinstance(n.args[0].value, str):
            out.add(n.args[0].value)
        if isinstance(f, ast.Attribute) and f.attr == "patch_names" and n.args and isinstance(n.args[0], ast.Dict):
            out.update(k.value for k in n.args[0].keys if isinstance(k, ast.Constant) and isinstance(k.value, str))
    return out


def module_for(chunk, load_names):
    sig = chunk.names or load_names
    for mod, rx, sec in NAME_RULES:
        if chunk.sec_title.lower().startswith(sec) and any(re.fullmatch(rx, s) for s in sig):
            return mod
    for prefix, mod in SECTION_MAP:
        if chunk.sec_title.lower().startswith(prefix):
            return mod
    slug = re.sub(r"\W+", "_", chunk.sec_title.lower()).strip("_")[:24] or "misc"
    return slug


def fmt_from(mod, names):
    names = sorted(set(names), key=lambda s: (s.lower(), s))
    one = "from .%s import %s" % (mod, ", ".join(names))
    if len(one) <= HEADLINE:
        return one
    out, cur = ["from .%s import (" % mod], "   "
    for n in names:
        if len(cur) + len(n) + 2 > HEADLINE - 4 and cur.strip():
            out.append(cur.rstrip())
            cur = "   "
        cur += " " + n + ","
    out.append(cur.rstrip())
    out.append(")")
    return "\n".join(out)


# ------------------------------------------------------------------ the split
def split(src_text, log):
    src = src_text.replace("\r\n", "\n").replace("\r", "\n")
    src = adapt_tests(src, log)
    lines = src.split("\n")
    tree = ast.parse(src)
    markers = [i + 1 for i, l in enumerate(lines) if SECTION_RE.match(l)]
    if not markers:
        raise SplitError("no '# ------ title' section comments found: nothing to cut at")

    # header = the leading imports; they are copied (only the used ones) into every module that needs them
    body_nodes = list(tree.body)
    hdr = []
    while body_nodes and is_import_only(body_nodes[0]):
        hdr.append(body_nodes.pop(0))
    if not body_nodes:
        raise SplitError("nothing after the imports")
    hdr_end = hdr[-1].end_lineno if hdr else 0
    header_entries = []  # (bound names, kind, payload)
    for n in hdr:
        if isinstance(n, ast.Try):
            bound, _ = _scope_binds([n], module_level=True)
            header_entries.append((bound, "text", "\n".join(lines[n.lineno - 1:n.end_lineno])))
        else:
            header_entries.append((None, "import", n))

    def title_at(lineno):
        t = ""
        for m in markers:
            if m <= lineno:
                t = SECTION_RE.match(lines[m - 1]).group(1)
        return t

    for m in markers:  # a statement must not straddle a section line
        for n in body_nodes:
            if n.lineno < m <= n.end_lineno:
                raise SplitError("a statement spans the section comment on line %d" % m)

    chunks, prev_end = [], hdr_end
    for n in body_nodes:
        if n.lineno <= prev_end:
            raise SplitError("two statements on line %d: put them on separate lines first" % n.lineno)
        c = Chunk(n, prev_end + 1, n.end_lineno, title_at(n.lineno))
        c.names, _ = _scope_binds([n], module_level=True)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            c.names = {n.name}
        c.conditional = isinstance(n, _COMPOUND)
        prev_end = n.end_lineno
        chunks.append(c)
    chunks[-1].end = len(lines)

    # the `if __name__ == "__main__":` block becomes cli.run()
    main_chunk = None
    last = chunks[-1].node
    if isinstance(last, ast.If) and not last.orelse and re.match(r"""if\s+__name__\s*==\s*["']__main__["']\s*:""", lines[last.lineno - 1].strip()):
        main_chunk = chunks[-1]

    # which module gets which statement
    for c in chunks:
        loads = {x.id for x in ast.walk(c.node) if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load)}
        c.module = "cli" if c is main_chunk else module_for(c, loads)
    # a section with no statement of its own (only a comment) simply travels with the next statement: nothing to do

    owner, owner_conditional = {}, set()
    for c in chunks:
        if c is main_chunk:
            continue
        for name in c.names:
            if name in owner and owner[name] != c.module:
                raise SplitError("name %r is defined in two modules (%s and %s): fix SECTION_MAP / NAME_RULES" % (name, owner[name], c.module))
            owner[name] = c.module
            if c.conditional:
                owner_conditional.add(name)
    owner["SELF_FILE"] = "constants"

    # ---- first pass: every use of a top-level name (of this module or another one)
    chunk_refs = {c: [] for c in chunks}      # chunk -> [(node, name, deferred)]
    stored, global_nodes = set(), []          # names written from another module / `global` statements
    for c in chunks:
        def on_ref(node, name, deferred, c=c):
            chunk_refs[c].append((node, name, deferred))
            if owner[name] != c.module and isinstance(node.ctx, (ast.Store, ast.Del)):
                stored.add(name)

        def on_global(node, c=c):
            foreign = [x for x in node.names if x in owner and owner[x] != c.module]
            if foreign:
                global_nodes.append((c.module, node, foreign))
                stored.update(foreign)
        Walker(owner, SPECIAL_NAMES, on_ref, on_global).run(c.node, deferred=c is main_chunk)

    # A function that a module-level statement CALLS runs while the module is being imported, so what is inside it is needed
    # at import time too (e.g. `CFG = load_cfg()` makes everything load_cfg uses an import-time need). Followed inside one module;
    # a call into another module is covered by that module being imported completely first.
    bound_by = collections.defaultdict(list)
    for c in chunks:
        for nm in c.names:
            bound_by[(c.module, nm)].append(c)
    runs_at_import, todo = set(), []

    def mark(c, node_name):
        for t in bound_by.get((c.module, node_name), ()):
            if t not in runs_at_import:
                runs_at_import.add(t)
                todo.append(t)
    for c in chunks:
        for node, name, deferred in chunk_refs[c]:
            if not deferred and owner[name] == c.module:
                mark(c, name)
    while todo:
        t = todo.pop()
        for node, name, deferred in chunk_refs[t]:
            if owner[name] == t.module:
                mark(t, name)
    refs = collections.defaultdict(list)      # module -> [(node, name, needed while importing)]
    for c in chunks:
        for node, name, deferred in chunk_refs[c]:
            if owner[name] != c.module:
                refs[c.module].append((node, name, deferred and c not in runs_at_import))

    dynamic = set(stored) | (patch_targets(tree) & set(owner)) | owner_conditional | (FORCE_QUALIFIED & set(owner))

    # ---- import-time dependencies must not form a circle
    imp_deps = collections.defaultdict(set)   # module -> modules whose names it needs while it is being imported
    imp_why = {}
    for mod, lst in refs.items():
        for node, name, deferred in lst:
            if not deferred:
                imp_deps[mod].add(owner[name])
                imp_why.setdefault((mod, owner[name]), name)
    color, path = {}, []

    def dfs(m):
        color[m] = 1
        path.append(m)
        for d in sorted(imp_deps.get(m, ())):
            if color.get(d) == 1:
                cyc = path[path.index(d):] + [d]
                raise SplitError("import-time circle: %s\n  (e.g. %s uses %r while being imported). Move that statement or merge the modules."
                                 % (" -> ".join(cyc), cyc[-2], imp_why.get((cyc[-2], d))))
            if d not in color:
                dfs(d)
        path.pop()
        color[m] = 2
    for m in list(imp_deps):
        if m not in color:
            dfs(m)

    closure = {}

    def reach(m):
        if m not in closure:
            closure[m] = set()
            for d in imp_deps.get(m, ()):
                closure[m] |= {d} | reach(d)
        return closure[m]

    # ---- decide the style of each (module, name) and prepare the edits
    all_idents = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {n.arg for n in ast.walk(tree) if isinstance(n, ast.arg)} \
        | {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    alias = {}

    def alias_of(mod):
        if mod not in alias:
            a = mod
            while a in all_idents:
                a += "_"
            alias[mod] = a
        return alias[mod]

    edits = collections.defaultdict(list)      # line -> [(col, end, old, new)]
    deleted = set()
    from_names = collections.defaultdict(lambda: collections.defaultdict(lambda: {"top": set(), "bottom": set()}))
    mod_imports = collections.defaultdict(lambda: {"top": set(), "bottom": set()})

    for mod, lst in refs.items():
        for node, name, deferred in lst:
            own = owner[name]
            by_name = name not in dynamic and (mod, own) not in QUALIFY_PAIRS and mod not in reach(own)   # `own` needs `mod` while starting? then no
            where = "bottom" if deferred else "top"
            if by_name:
                from_names[mod][own][where].add(name)
                if node.id != name:  # __file__ -> SELF_FILE
                    edits[node.lineno].append((node.col_offset, node.end_col_offset, node.id, name))
            else:
                mod_imports[mod][where].add(own)
                edits[node.lineno].append((node.col_offset, node.end_col_offset, node.id, "%s.%s" % (alias_of(own), name)))
    for mod, node, foreign in global_nodes:
        keep = [x for x in node.names if x not in foreign]
        if keep:
            edits[node.lineno].append((node.col_offset, node.end_col_offset, None, "global " + ", ".join(keep)))
        else:
            if node.lineno != node.end_lineno:
                raise SplitError("multi-line global statement on line %d" % node.lineno)
            deleted.add(node.lineno)

    # ---- apply the edits (bytes, because ast columns are UTF-8 byte offsets)
    lb = [l.encode("utf-8") for l in lines]
    for ln, lst in edits.items():
        for col, end, old, new in sorted(lst, reverse=True):
            if old is not None and lb[ln - 1][col:end] != old.encode("utf-8"):
                raise SplitError("edit missed its target on line %d: expected %r, found %r (Python 3.12+ needed)" % (ln, old, lb[ln - 1][col:end]))
            lb[ln - 1] = lb[ln - 1][:col] + new.encode("utf-8") + lb[ln - 1][end:]
    new_lines = [None if (i + 1) in deleted else b.decode("utf-8") for i, b in enumerate(lb)]

    # ---- build the modules
    order = []
    for c in chunks:
        if c.module not in order:
            order.append(c.module)
    texts = collections.OrderedDict((m, []) for m in order)
    for c in chunks:
        part = [l for l in new_lines[c.start - 1:c.end] if l is not None]
        if c is main_chunk:
            idx = next(i for i, l in enumerate(part) if l.lstrip().startswith("if "))
            part[idx] = "def run():"
        texts[c.module].append("\n".join(part))
    texts["constants"].append(SELF_FILE_CODE.rstrip("\n"))

    def render_header(body):
        used = {n.id for n in ast.walk(ast.parse(body)) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
        out = []
        for bound, kind, payload in header_entries:
            if kind == "text":
                if bound & used:
                    out.append(payload)
                continue
            keep = [a for a in payload.names if (a.asname or a.name.split(".")[0]) in used]
            if not keep:
                continue
            items = ", ".join(a.name + (" as " + a.asname if a.asname else "") for a in keep)
            out.append(("import %s" % items) if isinstance(payload, ast.Import) else "from %s import %s" % (payload.module, items))
        return out

    modules = collections.OrderedDict()
    emit = {}
    for m in order:
        body = "\n".join(texts[m]).lstrip("\n").rstrip("\n") + "\n"
        compile(body, m, "exec")
        doc = MODULE_DOCS.get(m) or "Part of the program (split from one file)."
        head = ['"""%s"""' % doc] + render_header(body)
        top, bottom = [], []
        emit[m] = {"top": [], "bottom": []}
        for own in sorted(from_names[m], key=lambda x: order.index(x) if x in order else 99):
            ft = from_names[m][own]["top"]
            fb = from_names[m][own]["bottom"] - ft
            if ft:
                top.append(fmt_from(own, ft))
                emit[m]["top"].append((own, True))
            if fb:
                bottom.append(fmt_from(own, fb))
                emit[m]["bottom"].append((own, True))
        for where, dest in (("top", top), ("bottom", bottom)):
            mods = mod_imports[m][where] - (mod_imports[m]["top"] if where == "bottom" else set())
            for own in sorted(mods, key=lambda x: order.index(x)):
                dest.append("from . import %s" % own if alias_of(own) == own else "from . import %s as %s" % (own, alias_of(own)))
                emit[m][where].append((own, False))
        text = "\n".join(head) + "\n"
        if top:
            text += "\n# needed while this module is being imported:\n" + "\n".join(top) + "\n"
        text += "\n\n" + body
        if bottom:
            text += ("\n\n# Sibling modules, imported LAST on purpose: these modules call each other in a circle, so a module may only\n"
                     "# import its siblings once everything above is defined.\n" + "\n".join(bottom) + "\n")
        modules[m] = text

    # a deterministic order for __init__: import-time dependencies first
    topo, seen = [], set()

    def visit(m):
        if m in seen:
            return
        seen.add(m)
        for d in sorted(imp_deps.get(m, ()), key=order.index):
            visit(d)
        topo.append(m)
    for m in order:
        visit(m)

    # ---- simulate `import msh` exactly as the generated files will run it
    state, problems = {}, []

    def load(m):
        state[m] = "top"
        for own, by_name in emit[m]["top"]:
            need(m, own, by_name)
        for d in sorted(imp_deps.get(m, ())):    # the body of m is about to run
            if state.get(d) not in ("bottom", "done"):
                problems.append("%s runs module-level code that needs %s, but %s is still starting up (a circle through their imports). "
                                "Move that code into a function, or merge the two modules." % (m, d, d))
        state[m] = "bottom"                      # from here on every name m defines exists
        for own, by_name in emit[m]["bottom"]:
            need(m, own, by_name)
        state[m] = "done"

    def need(m, own, by_name):
        if own not in state:
            load(own)
        elif by_name and state[own] == "top":
            problems.append("%s imports names from %s while %s is still starting up. Add (%r, %r) to QUALIFY_PAIRS." % (m, own, own, m, own))
    for m in [x for x in topo if x != "cli"] + ["cli"]:
        if m in modules and m not in state:
            load(m)
    if problems:
        raise SplitError("the import simulation found %d problem(s):\n  - %s" % (len(problems), "\n  - ".join(sorted(set(problems))[:8])))

    plan = []
    for m in order:
        calls = sorted({owner[nm] for _, nm, _ in refs[m]}, key=order.index)
        quals = sorted({nm for _, nm, _ in refs[m] if nm in dynamic})
        plan.append((m, modules[m].count("\n") + 1, len(set().union(*[c.names for c in chunks if c.module == m])) if True else 0,
                     sorted(imp_deps.get(m, ())), calls, quals))
    return modules, topo, plan, dynamic


def write_all(modules, topo, outdir, pkg, plan):
    pdir = os.path.join(outdir, pkg)
    os.makedirs(pdir, exist_ok=True)
    for m, text in modules.items():
        with open(os.path.join(pdir, m + ".py"), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    eager = [m for m in topo if m != "cli"]
    with open(os.path.join(pdir, "__init__.py"), "w", encoding="utf-8", newline="\n") as f:
        f.write('"""MshCode, split from one file into modules by split_mshcode.py. See ARCHITECTURE.md.\n\n'
                'Importing the package imports every module (some run code at import: codecs.register_error, asserts), in the order\n'
                'of their import-time dependencies. `cli` is left out on purpose: it is the entry point."""\n'
                "from . import %s  # noqa: F401\n\n__all__ = %r\n" % (", ".join(eager), eager))
    with open(os.path.join(pdir, "__main__.py"), "w", encoding="utf-8", newline="\n") as f:
        f.write('"""python -m %s"""\nfrom .cli import run\n\nrun()\n' % pkg)
    with open(os.path.join(outdir, "mshcode.py"), "w", encoding="utf-8", newline="\n") as f:
        f.write('#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n'
                '"""MshCode launcher. The program lives in the package next to this file (%s/); see %s/ARCHITECTURE.md."""\n'
                "import os\nimport sys\n\nsys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
                "from %s.cli import run  # noqa: E402\n\nif __name__ == \"__main__\":\n    run()\n" % (pkg, pkg, pkg))
    with open(os.path.join(pdir, "ARCHITECTURE.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write(architecture(plan, pkg))


def architecture(plan, pkg):
    rows = ["| module | lines | what it holds | calls into |", "|---|---:|---|---|"]
    for m, n, _, imp, calls, quals in plan:
        rows.append("| `%s.py` | %d | %s | %s |" % (m, n, MODULE_DOCS.get(m, ""), ", ".join(calls) or "-"))
    return ("# Architecture\n\nGenerated by `split_mshcode.py` from the single-file version. Run the program with `python mshcode.py`, "
            "the self-tests with `python mshcode.py test`.\n\n" + "\n".join(rows) + """

## Rules that keep the circular calls working

* The modules call each other in a circle (as the functions of the old single file did). So **a module imports its siblings at its
  bottom**, after everything it defines. Only a module that needs a sibling's names *while being imported* (a module-level statement,
  a default argument, a decorator, a base class) imports it at the top; those top imports must never form a circle (the splitter checks).
* A name that is rebound with `global`, patched by the tests, or defined inside an `if`/`try` is used as `module.name`, never copied with
  `from .module import name`, because a copy would not see the rebinding or the patch.
* Adding a function: put it in the module where it belongs and use other modules' names directly; add the matching
  `from .other import name` line in the bottom block. `python mshcode.py test` fails loudly on a missing import.
* The self-tests find the module that owns a name through `_AllModules` (bottom of `selftest.py`).
""")



SELF_FILE_RE = re.compile(r"^# Path of the program the user started.*\n^SELF_FILE = .*\n", re.M)
TEST_UNDO = [  # (text in the package, original text)
    ("me = _AllModules()", "me = sys.modules[__name__]"),
    ("return mock.patch.object(me.owner(name), name, *a, **k)", "return mock.patch.object(me, name, *a, **k)"),
    ("me.patch_names(", "mock.patch.dict(globals(), "),
]


class MergeError(Exception):
    pass


def init_order(pkg):
    path = os.path.join(pkg, "__init__.py")
    names = []
    if os.path.exists(path):
        for n in ast.parse(open(path, encoding="utf-8").read()).body:
            if isinstance(n, ast.ImportFrom) and n.level == 1 and not n.module:
                names += [a.name for a in n.names]
    return names


def global_stores(tree, aliases):
    """For each function: the names it assigns through `alias.name` (they need `global name` once unqualified)."""
    out = collections.defaultdict(set)   # function node -> names

    def walk(n, fn):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fn = n
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in aliases \
                and isinstance(n.ctx, (ast.Store, ast.Del)) and fn is not None:
            out[fn].add(n.attr)
        for c in ast.iter_child_nodes(n):
            walk(c, fn)
    walk(tree, None)
    return out


def process(name, text, special_self_file):
    """One module -> (stdlib import nodes, body text, list of top-level names)."""
    text = text.replace("\r\n", "\n")
    if name == "constants":
        text = SELF_FILE_RE.sub("", text)
    if name == "selftest":
        for new, old in TEST_UNDO:
            text = text.replace(new, old)
        m = re.search(r"\n\nclass _AllModules:.*?(?=\n\n\n\S|\Z)", text, re.S)
        if m:
            text = text[:m.start()] + text[m.end():]
    if name == "cli":
        text = re.sub(r"^def run\(\):", 'if __name__ == "__main__":', text, count=1, flags=re.M)
    tree = ast.parse(text)
    lines = text.split("\n")
    drop = set()
    aliases = {}
    hdr_nodes = []
    body = tree.body
    i = 0
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
            and isinstance(body[0].value.value, str):
        drop.update(range(body[0].lineno, body[0].end_lineno + 1))
        i = 1
    while i < len(body) and is_import_only(body[i]) and not (isinstance(body[i], ast.ImportFrom) and body[i].level):
        hdr_nodes.append(body[i])
        drop.update(range(body[i].lineno, body[i].end_lineno + 1))
        i += 1
    for n in body:
        if isinstance(n, ast.ImportFrom) and n.level >= 1:
            drop.update(range(n.lineno, n.end_lineno + 1))
            if not n.module:
                for a in n.names:
                    aliases[a.asname or a.name] = a.name
    # comments that only explained the sibling imports
    for k, l in enumerate(lines, 1):
        if l.startswith("# needed while this module is being imported:") or l.startswith("# Sibling modules, imported LAST") \
                or l.startswith("# import its siblings once everything above"):
            drop.add(k)

    # name edits (same-line, bytes) + `global` insertions
    lb = [l.encode("utf-8") for l in lines]
    edits = collections.defaultdict(list)
    for n in ast.walk(tree):
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in aliases:
            if n.lineno != n.end_lineno:
                raise MergeError("%s line %d: `%s.%s` is split over lines" % (name, n.lineno, n.value.id, n.attr))
            edits[n.lineno].append((n.col_offset, n.end_col_offset, n.attr))
        elif isinstance(n, ast.Name) and n.id == "SELF_FILE" and isinstance(n.ctx, ast.Load):
            edits[n.lineno].append((n.col_offset, n.end_col_offset, "__file__"))
    for ln, lst in edits.items():
        for col, end, new in sorted(lst, reverse=True):
            lb[ln - 1] = lb[ln - 1][:col] + new.encode() + lb[ln - 1][end:]
    inserts = []
    for fn, names in global_stores(tree, aliases).items():
        first = fn.body[0]
        if isinstance(first, ast.Expr) and isinstance(getattr(first, "value", None), ast.Constant) \
                and isinstance(first.value.value, str) and len(fn.body) > 1:
            first = fn.body[1]
        indent = " " * first.col_offset
        inserts.append((first.lineno, indent + "global " + ", ".join(sorted(names))))
    new_lines = [b.decode("utf-8") for b in lb]
    for ln, txt in sorted(inserts, reverse=True):   # decorators/comments above `first` stay where they are
        new_lines.insert(ln - 1, txt)
        drop = {d + 1 if d >= ln else d for d in drop}
    out = [l for k, l in enumerate(new_lines, 1) if k not in drop]
    body_text = re.sub(r"\n{4,}", "\n\n\n", "\n".join(out)).strip("\n") + "\n"

    tops = set()
    for n in ast.parse(body_text).body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            tops.add(n.name)
        elif isinstance(n, ast.Assign):
            tops.update(x.id for t in n.targets for x in ast.walk(t) if isinstance(x, ast.Name))
    return hdr_nodes, lines, body_text, tops


def merge(pkg):
    mods = {f[:-3] for f in os.listdir(pkg) if f.endswith(".py")} - {"__init__", "__main__"}
    order = [m for m in init_order(pkg) if m in mods and m != "cli"]
    extra = sorted(mods - set(order) - {"cli"})
    if extra:
        print("note: not listed in __init__.py, appended after the others: %s" % ", ".join(extra), file=sys.stderr)
    order += extra + (["cli"] if "cli" in mods else [])

    imports, froms, trys, bodies, owner = collections.OrderedDict(), collections.OrderedDict(), collections.OrderedDict(), [], {}
    for m in order:
        text = open(os.path.join(pkg, m + ".py"), encoding="utf-8").read()
        hdr, lines, body, tops = process(m, text, True)
        for n in hdr:
            if isinstance(n, ast.Try):
                trys["\n".join(lines[n.lineno - 1:n.end_lineno])] = 1
            elif isinstance(n, ast.Import):
                for a in n.names:
                    imports[(a.name, a.asname)] = 1
            else:
                for a in n.names:
                    froms.setdefault(n.module, collections.OrderedDict())[(a.name, a.asname)] = 1
        for t in tops:
            if t in owner and not t.startswith("_") and owner[t] != m:
                raise MergeError("%r is defined in both %s and %s: one file cannot hold both" % (t, owner[t], m))
            owner.setdefault(t, m)
        bodies.append((m, body))

    head = ["#!/usr/bin/env python3", "# -*- coding: utf-8 -*-"]
    items = ["%s%s" % (n, " as " + a if a else "") for (n, a) in imports]
    cur = "import "
    for k, it in enumerate(items):
        piece = it + (", " if k < len(items) - 1 else "")
        if len(cur) + len(piece) > 130 and cur != "import ":
            head.append(cur.rstrip().rstrip(","))
            cur = "import "
        cur += piece
    head.append(cur.rstrip().rstrip(","))
    for mod, names in froms.items():
        head.append("from %s import %s" % (mod, ", ".join(n + (" as " + a if a else "") for (n, a) in names)))
    head.append("")
    for t in trys:
        head.append(t)
    out = "\n".join(head) + "\n"
    for m, body in bodies:
        out += "\n\n" + body
    out = out.rstrip("\n") + "\n"
    compile(out, "merged", "exec")
    return out, order



def main_split(argv):
    ap = argparse.ArgumentParser(prog="msh_tool.py split", description="split one big .py into a package")
    ap.add_argument("source")
    ap.add_argument("-o", "--out", default="split_out")
    ap.add_argument("--pkg", default=PKG)
    ap.add_argument("--plan", action="store_true", help="print the plan only, write nothing")
    a = ap.parse_args(argv)
    if sys.version_info < (3, 8):
        sys.exit("run this splitter with Python 3.8 or newer")
    if sys.version_info < (3, 12):
        print("note: before Python 3.12 the positions of names inside f-strings are unreliable. The splitter checks every edit and "
              "stops with a message if one misses; if that happens, run it with Python 3.12+.", file=sys.stderr)
    with open(a.source, encoding="utf-8", newline="") as f:
        text = f.read()
    try:
        modules, topo, plan, dynamic = split(text, lambda s: print(s, file=sys.stderr))
    except SplitError as e:
        sys.exit("split aborted: %s" % e)
    total = sum(p[1] for p in plan)
    print("%-14s %6s  %s" % ("module", "lines", "imports at import time / calls into"))
    for m, n, _, imp, calls, quals in plan:
        print("%-14s %6d  %s | %s" % (m, n, ",".join(imp) or "-", ",".join(calls) or "-"))
    print("%d modules, %d lines. Import simulation: OK. Names always written module.name: %s"
          % (len(plan), total, ", ".join(sorted(n for n in dynamic if not n.startswith("_"))) or "-"))
    if not a.plan:
        write_all(modules, topo, a.out, a.pkg, plan)
        print("written to %s/  (launcher: %s/mshcode.py, package: %s/%s/)" % (a.out, a.out, a.out, a.pkg))


def main_merge(argv):
    ap = argparse.ArgumentParser(prog="msh_tool.py merge", description="merge a package back into one .py")
    ap.add_argument("package", help="the package folder, e.g. msh")
    ap.add_argument("-o", "--out", default="mshcode_single.py")
    a = ap.parse_args(argv)
    try:
        text, order = merge(a.package)
    except MergeError as e:
        sys.exit("merge aborted: %s" % e)
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print("%d modules -> %s (%d lines). Check it: python %s test" % (len(order), a.out, text.count("\n"), a.out))


def main():
    usage = "usage: python msh_tool.py {split|merge} ...   (add -h after the word for the options)"
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__ if len(sys.argv) > 1 else usage)
        return
    cmd, rest = sys.argv[1], sys.argv[2:]
    if cmd == "split":
        main_split(rest)
    elif cmd == "merge":
        main_merge(rest)
    else:
        sys.exit("unknown command %r. %s" % (cmd, usage))


if __name__ == "__main__":
    main()
