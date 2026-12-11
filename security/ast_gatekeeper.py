import ast
from typing import Dict, List, Optional, Set, Tuple

# Builtins that must NEVER be called OR referenced (blocks `e = eval; e(...)`)
BLOCKED_CALLS: Set[str] = {
    "eval",
    "exec",
    "compile",
    "__import__",
    "breakpoint",
    "getattr",
    "setattr",
    "delattr",
    "globals",
    "locals",
    "vars",
    "input",
}

# Sensitive file basenames / system prefixes blocked even when passed to open()
BLOCKED_OPEN_FILENAMES: Set[str] = {
    ".env",
    "config.json",
}

BLOCKED_OPEN_PATH_FRAGMENTS: Tuple[str, ...] = (
    "c:\\windows",
    "c:/windows",
    "c:\\program files",
    "c:/program files",
    "\\security\\",
    "/security/",
)

# Single Source of Truth: Verified stdlib + third-party modules bundled in Soleneth's frozen runtime.
# Used by both ASTSecurityGatekeeper and all LLM script-generation prompts so they never drift.
BUNDLED_STDLIB_MODULES: Set[str] = {
    "argparse",
    "asyncio",
    "base64",
    "bisect",
    "calendar",
    "collections",
    "configparser",
    "contextlib",
    "copy",
    "csv",
    "dataclasses",
    "datetime",
    "decimal",
    "difflib",
    "enum",
    "fnmatch",
    "fractions",
    "functools",
    "glob",
    "gzip",
    "hashlib",
    "heapq",
    "html",
    "io",
    "itertools",
    "json",
    "logging",
    "math",
    "os",
    "pathlib",
    "pprint",
    "random",
    "re",
    "shlex",
    "sqlite3",
    "statistics",
    "string",
    "struct",
    "sys",
    "tempfile",
    "textwrap",
    "time",
    "tomllib",
    "traceback",
    "typing",
    "unicodedata",
    "urllib",
    "uuid",
    "xml",
    "zipfile",
    "zoneinfo",
}

BUNDLED_THIRD_PARTY_MODULES: Set[str] = {
    "PIL",
    "aiohttp",
    "bs4",
    "comtypes",
    "docx",
    "httpx",
    "lxml",
    "matplotlib",
    "mss",
    "numpy",
    "openpyxl",
    "pptx",
    "psutil",
    "pypdf",
    "pythoncom",
    "requests",
    "win32api",
    "win32clipboard",
    "win32com",
    "win32con",
    "win32gui",
}

# Explicitly unbundled packages forbidden in prompts and rejected by AST gatekeeper
UNBUNDLED_FORBIDDEN_MODULES: Tuple[str, ...] = (
    "pandas",
    "pyodbc",
    "pyautogui",
    "pyperclip",
)

BUNDLED_RUNTIME_MODULES: Set[str] = BUNDLED_STDLIB_MODULES | BUNDLED_THIRD_PARTY_MODULES

# Strict allowlist of approved top-level modules for sandboxed automation/skill scripts
ALLOWED_MODULES: Set[str] = set(BUNDLED_RUNTIME_MODULES)

# Approved internal Soleneth modules (strictly excludes security.*, core.config_manager, core.oauth_manager, etc.)
ALLOWED_INTERNAL_MODULES: Set[str] = {
    "core.doc_validator",
    "core.document_compiler",
    "core.paths",
    "core.screen_stream",
    "tools.clipboard",
    "tools.gui_primitives",
    "tools.heavy_reasoning",
    "tools.os_controls",
    "tools.screen_vision",
}

# Read-only Game Data Sandbox AST profile allowlists / write-blocks
GAME_DATA_ALLOWED_STDLIB: Set[str] = {
    "base64",
    "bisect",
    "calendar",
    "collections",
    "configparser",
    "contextlib",
    "copy",
    "csv",
    "dataclasses",
    "datetime",
    "decimal",
    "difflib",
    "enum",
    "fnmatch",
    "fractions",
    "functools",
    "gzip",
    "hashlib",
    "heapq",
    "html",
    "io",
    "itertools",
    "json",
    "logging",
    "math",
    "os",
    "pathlib",
    "pprint",
    "re",
    "sqlite3",
    "statistics",
    "string",
    "struct",
    "textwrap",
    "time",
    "tomllib",
    "typing",
    "unicodedata",
    "urllib",
    "uuid",
    "xml",
    "zoneinfo",
}
GAME_DATA_ALLOWED_THIRD_PARTY: Set[str] = {
    "httpx",
    "numpy",
    "requests",
}
GAME_DATA_ALLOWED_MODULES: Set[str] = GAME_DATA_ALLOWED_STDLIB | GAME_DATA_ALLOWED_THIRD_PARTY
GAME_DATA_BLOCKED_OS_ATTRS: Set[str] = {
    "ftruncate",
    "makedirs",
    "mkdir",
    "truncate",
    "utime",
    "write",
}
GAME_DATA_BLOCKED_PATH_WRITE_METHODS: Set[str] = {
    "write_text",
    "write_bytes",
    "mkdir",
    "touch",
}


def format_bundled_runtime_prompt_guardrail() -> str:
    """
    Returns a canonical prompt snippet enumerating the exact Python modules bundled
    inside Soleneth's frozen runtime and the forbidden unbundled/shell patterns.
    """
    third_party = ", ".join(sorted(BUNDLED_THIRD_PARTY_MODULES))
    internal = ", ".join(sorted(ALLOWED_INTERNAL_MODULES))
    forbidden = ", ".join(UNBUNDLED_FORBIDDEN_MODULES)
    return (
        "FROZEN PYTHON RUNTIME GUARDRAILS (STRICT):\n"
        "- Soleneth executes scripts inside its own self-contained frozen Python 3.14 runtime (no system Python required).\n"
        "- ALLOWED LIBRARIES ONLY: Python 3.14 standard library (including `sqlite3`, `csv`, `json`, `html`, `xml`, `zipfile`, `glob`, `pathlib`, `asyncio`, `logging`, `contextlib`, `gzip`, `tempfile`, `io`, `re`, `math`, `statistics`, `datetime`, `urllib.parse`, `os`, `sys`, `time`) "
        f"plus bundled packages: {third_party}; and internal helpers: {internal}.\n"
        "- For documents, presentations, charts, databases, and spreadsheets, use `sqlite3`, `csv`, `openpyxl` (.xlsx), `docx` (.docx), `pptx` (.pptx), `matplotlib` (with `matplotlib.use('Agg')` for charts/graphs), `PIL` (images), `bs4` (HTML), and `numpy` (or `win32com.client` when Microsoft Office is installed).\n"
        f"- FORBIDDEN: NEVER import unbundled packages ({forbidden}) — and NEVER write speculative `try: import <unlisted>` probes (the AST gatekeeper checks imports statically before execution). NEVER run `pip install` or `ensurepip`, and NEVER shell out to `python`, `powershell`, or `cmd` (`subprocess`, `os.system`, `ctypes` are blocked).\n"
        "- File I/O via `open()` is permitted in user directories (`Desktop`, `Documents`, `Downloads`, `%TEMP%`, `%LOCALAPPDATA%\\Soleneth`), but reading/writing `.env`, `config.json`, `C:\\Windows`, `C:\\Program Files`, or Soleneth's install/`_internal` directory is blocked."
    )

# Kept for backwards-compatibility with any callers inspecting these constants
BLOCKED_MODULES: Set[str] = {
    "ctypes",
    "winreg",
    "subprocess",
    "multiprocessing",
    "importlib",
    "builtins",
    "marshal",
    "pickle",
    "shelve",
    "socket",
    "socketserver",
    "paramiko",
    "pty",
    "tty",
    "termios",
    "code",
    "codeop",
    "runpy",
    "inspect",
    "operator",
    "shutil",
    "nt",
    "posix",
    "_winapi",
    "win32process",
    "win32cred",
    "win32crypt",
    "win32security",
    "win32service",
    "security",
}

BLOCKED_SUBMODULES: Set[str] = {
    "core.config_manager",
    "core.oauth_manager",
    "security.crypto",
    "security.token_vault",
    "security.ast_gatekeeper",
}

BLOCKED_ATTRIBUTE_ACCESS: Dict[str, Set[str]] = {
    "os": {
        "system",
        "popen",
        "spawnl",
        "spawnle",
        "spawnlp",
        "spawnlpe",
        "spawnv",
        "spawnve",
        "spawnvp",
        "spawnvpe",
        "execl",
        "execle",
        "execlp",
        "execlpe",
        "execv",
        "execve",
        "execvp",
        "execvpe",
        "startfile",
        "remove",
        "unlink",
        "rmdir",
        "removedirs",
        "kill",
        "fork",
        "open",
        "fdopen",
        "putenv",
        "unsetenv",
        "chmod",
        "chown",
        "symlink",
        "link",
        "replace",
        "rename",
        "_exit",
    },
    "sys": {
        "modules",
        "meta_path",
        "path_hooks",
        "settrace",
        "setprofile",
        "addaudithook",
        "_getframe",
        "_current_frames",
        "audit",
    },
    "win32api": {
        "WinExec",
        "ShellExecute",
        "ShellExecuteEx",
        "CreateProcess",
        "OpenProcess",
        "TerminateProcess",
        "RegOpenKey",
        "RegOpenKeyEx",
        "RegSetValue",
        "RegSetValueEx",
        "RegDeleteKey",
        "RegDeleteValue",
    },
}

# Dangerous attributes blocked on ANY receiver expression (catches chained lookups like exc.__traceback__.tb_frame)
BLOCKED_GLOBAL_ATTRS: Set[str] = {
    "tb_frame",
    "tb_next",
    "f_globals",
    "f_locals",
    "f_builtins",
    "f_back",
    "f_code",
    "gi_frame",
    "gi_code",
    "cr_frame",
    "cr_code",
    "ag_frame",
    "ag_code",
    "func_globals",
    "func_code",
    "im_func",
    "im_self",
    "ShellExecute",
    "ShellExecuteEx",
    "WinExec",
    "CreateProcess",
    "popen",
    "startfile",
    "rmtree",
    "settrace",
    "setprofile",
    "addaudithook",
    "_getframe",
    "_current_frames",
    "_exit",
}

_PATH_CLASS_NAMES: Set[str] = {
    "Path",
    "PurePath",
    "WindowsPath",
    "PosixPath",
    "PureWindowsPath",
    "PurePosixPath",
}
_PATH_CHAIN_METHODS: Set[str] = {
    "parent",
    "parents",
    "resolve",
    "absolute",
    "expanduser",
    "with_name",
    "with_stem",
    "with_suffix",
    "joinpath",
    "cwd",
    "home",
}
BLOCKED_PATH_ALWAYS_METHODS: Set[str] = {
    "unlink",
    "rmdir",
    "symlink_to",
    "hardlink_to",
    "chmod",
}
BLOCKED_PATH_TYPED_METHODS: Set[str] = {
    "unlink",
    "rmdir",
    "rename",
    "replace",
    "symlink_to",
    "hardlink_to",
    "chmod",
}

BLOCKED_DUNDER_NAMES: Set[str] = {
    "__builtins__",
    "__subclasses__",
    "__globals__",
    "__code__",
    "__closure__",
    "__bases__",
    "__mro__",
    "__class__",
    "__dict__",
    "__loader__",
    "__spec__",
    "__import__",
    "__getattribute__",
    "__setattr__",
    "__delattr__",
    "__traceback__",
    "__reduce__",
    "__reduce_ex__",
    "__init_subclass__",
}

# Only benign dunders needed for standard script structure (`if __name__ == "__main__"`, etc.)
ALLOWED_DUNDER_NAMES: Set[str] = {
    "__name__",
    "__file__",
    "__doc__",
}

ALLOWED_DUNDER_ATTRS: Set[str] = {
    "__name__",
    "__doc__",
    "__init__",
    "__str__",
    "__repr__",
    "__len__",
    "__iter__",
    "__next__",
    "__enter__",
    "__exit__",
}

BLOCKED_COM_PROGIDS: Set[str] = {
    "wscript.shell",
    "wscript.network",
    "shell.application",
    "scripting.filesystemobject",
    "wbemscripting.swbemlocator",
    "htmlfile",
    "internetexplorer.application",
    "msxml2.xmlhttp",
    "adodb.stream",
    "mmc20.application",
    "schedule.service",
}

COM_DISPATCH_METHODS: Set[str] = {
    "Dispatch",
    "DispatchEx",
    "CreateObject",
    "EnsureDispatch",
    "GetObject",
    "GetActiveObject",
}


def _is_module_allowed(full_name: str, profile: str = "desktop") -> bool:
    """Strict allowlist check for an imported module or dotted submodule name."""
    norm = (full_name or "").strip()
    if not norm:
        return False
    lower = norm.lower()
    base = norm.split(".")[0]
    base_lower = base.lower()

    if base_lower in BLOCKED_MODULES or lower in BLOCKED_SUBMODULES:
        return False

    # Keep urllib.request blocked across both profiles so file:// and uncontrolled URL openers cannot run.
    if lower == "urllib.request" or lower.startswith("urllib.request."):
        return False

    if profile == "game_data":
        # Strictly deny all desktop GUI/Win32/COM/process/vision/doc/internal modules in game_data mode.
        if base_lower in ("core", "tools", "security"):
            return False
        return base in GAME_DATA_ALLOWED_MODULES or base_lower in GAME_DATA_ALLOWED_MODULES

    # Check exact internal module allowlist (core.*, tools.*)
    if base_lower in ("core", "tools"):
        return any(lower == m or lower.startswith(m + ".") for m in ALLOWED_INTERNAL_MODULES)

    return base in ALLOWED_MODULES or base_lower in ALLOWED_MODULES


class ASTSecurityGatekeeper(ast.NodeVisitor):
    """Walks the Abstract Syntax Tree of a Python script to enforce strict allowlist safety constraints."""

    def __init__(self, profile: str = "desktop"):
        self.profile: str = profile if profile in ("desktop", "game_data") else "desktop"
        self.violations: List[str] = []
        # Maps alias identifier -> canonical module or dotted module name (e.g. {"o": "os"})
        self.module_aliases: Dict[str, str] = {}
        self.pathlib_imported: bool = False
        self.path_class_aliases: Set[str] = set()
        self.path_vars: Set[str] = set()

    @property
    def errors(self) -> List[str]:
        return self.violations

    def _is_path_expr(self, expr: ast.AST) -> bool:
        if isinstance(expr, ast.Name):
            return expr.id in self.path_vars or expr.id in self.path_class_aliases
        if isinstance(expr, ast.Attribute):
            root_mod = self._resolve_attr_root_module(expr.value)
            if root_mod == "pathlib" and expr.attr in _PATH_CLASS_NAMES:
                return True
            return expr.attr in ("parent", "parents") and self._is_path_expr(expr.value)
        if isinstance(expr, ast.Call):
            if isinstance(expr.func, ast.Name) and expr.func.id in self.path_class_aliases:
                return True
            if isinstance(expr.func, ast.Attribute):
                root_mod = self._resolve_attr_root_module(expr.func.value)
                if root_mod == "pathlib" and expr.func.attr in _PATH_CLASS_NAMES:
                    return True
                if expr.func.attr in _PATH_CHAIN_METHODS and (
                    self._is_path_expr(expr.func.value)
                    or (isinstance(expr.func.value, ast.Name) and expr.func.value.id in self.path_class_aliases)
                ):
                    return True
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Div):
            return self._is_path_expr(expr.left) or self._is_path_expr(expr.right)
        if isinstance(expr, ast.Subscript):
            return self._is_path_expr(expr.value)
        return False

    def _resolve_attr_root_module(self, expr: ast.AST) -> Optional[str]:
        parts: List[str] = []
        cur = expr
        while isinstance(cur, ast.Attribute):
            parts.append(cur.attr)
            cur = cur.value
        if isinstance(cur, ast.Name):
            resolved_root = self.module_aliases.get(cur.id, cur.id)
            return resolved_root.split(".")[0]
        return None

    def _record_path_target(self, target: ast.AST) -> None:
        if isinstance(target, ast.Name):
            self.path_vars.add(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                self._record_path_target(elt)

    def visit_Assign(self, node: ast.Assign):
        self.visit(node.value)
        if self._is_path_expr(node.value):
            for tgt in node.targets:
                self._record_path_target(tgt)
        for tgt in node.targets:
            self.visit(tgt)

    def visit_AnnAssign(self, node: ast.AnnAssign):
        if node.value is not None:
            self.visit(node.value)
            if self._is_path_expr(node.value):
                self._record_path_target(node.target)
        self.visit(node.target)

    def visit_With(self, node: ast.With):
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars is not None:
                if self._is_path_expr(item.context_expr):
                    self._record_path_target(item.optional_vars)
                self.visit(item.optional_vars)
        for stmt in node.body:
            self.visit(stmt)

    def visit_Import(self, node: ast.Import):
        for alias in node.names:
            full_name = alias.name
            base_module = full_name.split(".")[0].lower()
            local_name = alias.asname or alias.name.split(".")[0]
            self.module_aliases[local_name] = base_module
            if base_module == "pathlib":
                self.pathlib_imported = True
            if not _is_module_allowed(full_name, profile=self.profile):
                self.violations.append(f"Import of non-allowlisted module '{alias.name}' is prohibited.")
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom):
        if getattr(node, "level", 0) and node.level > 0:
            self.violations.append("Relative imports are prohibited by safety policy.")
            self.generic_visit(node)
            return

        if not node.module:
            self.violations.append("Unqualified import statement is prohibited.")
            self.generic_visit(node)
            return

        full_mod = node.module
        full_mod_lower = full_mod.lower()
        base_module = full_mod_lower.split(".")[0]
        if base_module == "pathlib":
            self.pathlib_imported = True

        if not _is_module_allowed(full_mod, profile=self.profile):
            self.violations.append(f"Import from non-allowlisted module '{node.module}' is prohibited.")

        for alias in node.names:
            if alias.name == "*":
                self.violations.append(f"Wildcard import from '{node.module}' is prohibited by safety policy.")
                continue
            if alias.name.startswith("_"):
                self.violations.append(f"Importing private/dunder symbol '{alias.name}' from '{node.module}' is prohibited.")
                continue

            sub_full = f"{full_mod_lower}.{alias.name.lower()}"
            if sub_full in BLOCKED_SUBMODULES:
                self.violations.append(f"Import of blocked submodule '{sub_full}' is prohibited.")

            is_game_os_write = (
                self.profile == "game_data"
                and base_module == "os"
                and alias.name in GAME_DATA_BLOCKED_OS_ATTRS
            )
            if is_game_os_write or (base_module in BLOCKED_ATTRIBUTE_ACCESS and alias.name in BLOCKED_ATTRIBUTE_ACCESS[base_module]):
                self.violations.append(f"Importing '{base_module}.{alias.name}' is prohibited by safety policy.")
                bound_name = alias.asname or alias.name
                self.module_aliases[bound_name] = f"{base_module}.{alias.name}"
            elif alias.name in BLOCKED_GLOBAL_ATTRS or alias.name in BLOCKED_CALLS:
                self.violations.append(f"Importing restricted symbol '{alias.name}' from '{node.module}' is prohibited.")
            else:
                bound_name = alias.asname or alias.name
                if base_module == "win32com" and alias.name == "client":
                    self.module_aliases[bound_name] = "win32com.client"
                elif base_module == "os" and alias.name == "path":
                    self.module_aliases[bound_name] = "os.path"
                elif base_module == "pathlib" and alias.name in _PATH_CLASS_NAMES:
                    self.path_class_aliases.add(bound_name)

        self.generic_visit(node)

    def visit_Name(self, node: ast.Name):
        ident = node.id
        if ident in BLOCKED_CALLS:
            self.violations.append(f"Reference to prohibited builtin '{ident}' is blocked.")
        elif ident in BLOCKED_DUNDER_NAMES:
            self.violations.append(f"Access to restricted dunder identifier '{ident}' is prohibited.")
        elif ident.startswith("__") and ident.endswith("__") and ident not in ALLOWED_DUNDER_NAMES:
            self.violations.append(f"Access to restricted dunder identifier '{ident}' is prohibited.")
        self.generic_visit(node)

    def _is_blocked_module_attribute(self, receiver: ast.AST, attr: str) -> Optional[str]:
        def _is_mod_attr_blocked(mod_name: str, attr_name: str) -> bool:
            if mod_name in BLOCKED_ATTRIBUTE_ACCESS and attr_name in BLOCKED_ATTRIBUTE_ACCESS[mod_name]:
                return True
            if self.profile == "game_data" and mod_name == "os" and attr_name in GAME_DATA_BLOCKED_OS_ATTRS:
                return True
            return False

        if isinstance(receiver, ast.Name):
            resolved_mod = self.module_aliases.get(receiver.id, receiver.id).split(".")[0]
            if _is_mod_attr_blocked(resolved_mod, attr):
                return f"{resolved_mod}.{attr}"
            return None

        if isinstance(receiver, ast.Attribute):
            root_mod = self._resolve_attr_root_module(receiver)
            # Catch chained module attribute bypasses like `os.path.os.system(...)` or `path.os.system(...)`
            if root_mod in BLOCKED_ATTRIBUTE_ACCESS or root_mod == "pathlib":
                if _is_mod_attr_blocked(receiver.attr, attr):
                    return f"{receiver.attr}.{attr}"
                if root_mod and _is_mod_attr_blocked(root_mod, attr):
                    return f"{root_mod}.{attr}"
        return None

    def visit_Attribute(self, node: ast.Attribute):
        attr = node.attr
        if attr in BLOCKED_DUNDER_NAMES:
            self.violations.append(f"Access to restricted dunder attribute '{attr}' is prohibited.")
        elif attr.startswith("__") and attr.endswith("__") and attr not in ALLOWED_DUNDER_ATTRS:
            self.violations.append(f"Access to restricted dunder attribute '{attr}' is prohibited.")
        elif attr in BLOCKED_GLOBAL_ATTRS:
            self.violations.append(f"Access to restricted attribute '{attr}' is prohibited.")
        elif attr in BLOCKED_CALLS:
            # Only block builtin calls/refs accessed via builtins / __builtins__ (not benign obj.input / re.compile)
            root_mod = self._resolve_attr_root_module(node.value)
            if root_mod in ("builtins", "__builtins__"):
                self.violations.append(f"Reference to prohibited builtin attribute '{root_mod}.{attr}' is blocked.")

        blocked_mod_attr = self._is_blocked_module_attribute(node.value, attr)
        if blocked_mod_attr:
            self.violations.append(f"Reference to prohibited attribute '{blocked_mod_attr}' is blocked.")
        elif isinstance(node.value, ast.Name) and attr.startswith("_") and node.value.id in self.module_aliases:
            resolved_mod = self.module_aliases[node.value.id]
            self.violations.append(f"Access to private module attribute '{resolved_mod}.{attr}' is prohibited.")

        # Block destructive pathlib.Path methods without breaking str.replace()
        if (attr in BLOCKED_PATH_ALWAYS_METHODS and (self.pathlib_imported or self._is_path_expr(node.value))) or (
            attr in BLOCKED_PATH_TYPED_METHODS and self._is_path_expr(node.value)
        ):
            self.violations.append(f"Destructive Path method '.{attr}' is prohibited by safety policy.")

        if self.profile == "game_data" and attr in GAME_DATA_BLOCKED_PATH_WRITE_METHODS and (
            self.pathlib_imported or self._is_path_expr(node.value)
        ):
            self.violations.append(f"Write/directory mutation method '.{attr}' is prohibited in read-only game_data scripts.")

        self.generic_visit(node)

    def visit_Call(self, node: ast.Call):
        # 1. Direct function calls: eval(...), exec(...), getattr(...), open(...)
        if isinstance(node.func, ast.Name):
            fn_name = node.func.id
            if fn_name in BLOCKED_CALLS:
                self.violations.append(f"Call to prohibited builtin function '{fn_name}()'.")
            if fn_name == "open":
                self._validate_open_call(node)
            if fn_name in self.path_class_aliases:
                self._validate_path_constructor_call(node)
            resolved = self.module_aliases.get(fn_name, "")
            if "." in resolved:
                mod_part, attr_part = resolved.split(".", 1)
                if (mod_part in BLOCKED_ATTRIBUTE_ACCESS and attr_part in BLOCKED_ATTRIBUTE_ACCESS[mod_part]) or (
                    self.profile == "game_data" and mod_part == "os" and attr_part in GAME_DATA_BLOCKED_OS_ATTRS
                ):
                    self.violations.append(f"Call to prohibited function '{resolved}()'.")
            if fn_name in COM_DISPATCH_METHODS:
                self._validate_com_call(fn_name, node)

        # 2. Attribute method calls: os.system(...), o.system(...), os.path.os.system(...), win32com.client.Dispatch(...)
        elif isinstance(node.func, ast.Attribute):
            attr_name = node.func.attr
            root_mod = self._resolve_attr_root_module(node.func.value)
            if attr_name in BLOCKED_CALLS and root_mod in ("builtins", "__builtins__"):
                self.violations.append(f"Prohibited builtin invocation '{root_mod}.{attr_name}()'.")
            blocked_mod_attr = self._is_blocked_module_attribute(node.func.value, attr_name)
            if blocked_mod_attr:
                self.violations.append(f"Call to prohibited method '{blocked_mod_attr}()'.")
            if root_mod == "pathlib" and attr_name in _PATH_CLASS_NAMES:
                self._validate_path_constructor_call(node)
            if attr_name == "open" and root_mod == "io":
                self._validate_open_call(node)
            if attr_name == "open" and self._is_path_expr(node.func.value):
                self._validate_static_path_literal(node.func.value)
                if self.profile == "game_data":
                    self._validate_game_data_open_mode(node, node.func.value, mode_arg_index=0)

            if attr_name in COM_DISPATCH_METHODS:
                self._validate_com_call(attr_name, node)

        self.generic_visit(node)

    def _validate_game_data_open_mode(
        self,
        node: ast.Call,
        target_expr: Optional[ast.AST],
        mode_arg_index: int = 1,
    ) -> None:
        """Under profile='game_data', blocks static write modes unless explicitly scoped to SOLENETH_GAME_SCRATCH_DIR."""
        mode_node = node.args[mode_arg_index] if len(node.args) > mode_arg_index else None
        if mode_node is None:
            for kw in node.keywords:
                if kw.arg == "mode":
                    mode_node = kw.value
                    break
        if isinstance(mode_node, ast.Constant) and isinstance(mode_node.value, str):
            if any(ch in mode_node.value for ch in ("w", "a", "x", "+")):
                target_src = ""
                try:
                    target_src = ast.unparse(target_expr) if target_expr is not None else ""
                except Exception:
                    target_src = ""
                if "SOLENETH_GAME_SCRATCH_DIR" not in target_src:
                    self.violations.append(
                        f"Write mode '{mode_node.value}' is prohibited in read-only game_data scripts (outside SOLENETH_GAME_SCRATCH_DIR)."
                    )

    def _validate_path_constructor_call(self, node: ast.Call):
        """Checks static Path('...') literals against blocked filenames/directories."""
        if node.args:
            self._validate_static_path_literal(node.args[0])

    def _validate_static_path_literal(self, target_arg: ast.AST):
        if isinstance(target_arg, ast.Constant) and isinstance(target_arg.value, str):
            raw_lower = target_arg.value.strip().lower()
            base_name = raw_lower.replace("\\", "/").rsplit("/", 1)[-1]
            if base_name in BLOCKED_OPEN_FILENAMES:
                self.violations.append(f"Access to sensitive configuration file '{target_arg.value}' is prohibited.")
                return
            for frag in BLOCKED_OPEN_PATH_FRAGMENTS:
                if frag in raw_lower:
                    self.violations.append(f"Access to protected system/security path '{target_arg.value}' is prohibited.")
                    return

    def _validate_open_call(self, node: ast.Call):
        """Blocks static open() paths targeting sensitive Soleneth config/secret files or protected OS/install directories."""
        target_arg = node.args[0] if node.args else None
        if target_arg is None:
            for kw in node.keywords:
                if kw.arg == "file":
                    target_arg = kw.value
                    break
        if self.profile == "game_data":
            self._validate_game_data_open_mode(node, target_arg, mode_arg_index=1)
        if isinstance(target_arg, ast.Constant) and isinstance(target_arg.value, str):
            raw_lower = target_arg.value.strip().lower()
            base_name = raw_lower.replace("\\", "/").rsplit("/", 1)[-1]
            if base_name in BLOCKED_OPEN_FILENAMES:
                self.violations.append(f"Opening sensitive configuration file '{target_arg.value}' is prohibited.")
                return
            for frag in BLOCKED_OPEN_PATH_FRAGMENTS:
                if frag in raw_lower:
                    self.violations.append(f"Opening protected system/security path '{target_arg.value}' is prohibited.")
                    return

    def _validate_com_call(self, method_name: str, node: ast.Call):
        """Requires a static string literal ProgID and blocks dangerous COM shell/WMI objects."""
        target_arg = None
        if node.args:
            target_arg = node.args[0]
        else:
            for kw in node.keywords:
                if kw.arg in ("dispatch", "prog_id", "ProgID", "Class"):
                    target_arg = kw.value
                    break

        if not (isinstance(target_arg, ast.Constant) and isinstance(target_arg.value, str)):
            self.violations.append(
                f"COM call '{method_name}()' requires a static string literal ProgID; dynamic ProgIDs are prohibited."
            )
            return

        prog_id = target_arg.value.strip().lower()
        if prog_id in BLOCKED_COM_PROGIDS or any(prog_id.startswith(b + ".") for b in BLOCKED_COM_PROGIDS):
            self.violations.append(f"COM instantiation of restricted ProgID '{target_arg.value}' is prohibited.")


# Backward-compatibility alias
SecurityASTVisitor = ASTSecurityGatekeeper


def validate_python_code(code_str: str, profile: str = "desktop") -> Tuple[bool, List[str]]:
    """Inspects code syntax tree for security violations under the requested sandbox profile."""
    cleaned = (code_str or "").strip()
    if not cleaned:
        return False, ["Script code cannot be empty."]
    try:
        tree = ast.parse(cleaned)
    except SyntaxError as err:
        return False, [f"Syntax error during validation: {err}"]
    except Exception as err:
        return False, [f"Failed to parse script AST: {err}"]

    checker = ASTSecurityGatekeeper(profile=profile)
    checker.visit(tree)
    if checker.violations:
        return False, checker.violations
    return True, []


def validate_python_script(script_code: str, profile: str = "desktop") -> Tuple[bool, Optional[str]]:
    """
    Parses Python source code and validates it against security constraints.
    Returns (True, None) if safe, or (False, error_message) if unsafe.
    """
    valid, violations = validate_python_code(script_code, profile=profile)
    if not valid:
        return False, "; ".join(violations) if isinstance(violations, list) else str(violations)
    return True, None
