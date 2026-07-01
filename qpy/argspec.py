"""Discover a script's command-line arguments without running it.

Experiment scripts commonly define their flags with :mod:`argparse`. This
module statically parses a script's source (via :mod:`ast`) and extracts the
arguments declared through ``add_argument(...)`` calls, so the GUI can offer a
form for setting them. Parsing is static: the target script is **never
imported or executed**, so there are no side effects.

It also provides the inverse mappings used by the GUI:

* :func:`values_from_args` - read an existing argument list into per-flag values
* :func:`args_from_values` - compose a fresh argument list from those values
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# argparse actions that do not consume a value from the command line.
_NO_VALUE_ACTIONS = {
    "store_true",
    "store_false",
    "store_const",
    "count",
    "help",
    "version",
}

_MISSING = object()


class ArgspecError(ValueError):
    """Raised when a script cannot be parsed for its arguments."""


@dataclass
class ArgSpec:
    """A single discovered command-line argument."""

    option_strings: List[str] = field(default_factory=list)  # [] for positionals
    dest: str = ""
    positional: bool = False
    takes_value: bool = True
    action: Optional[str] = None
    choices: Optional[List[str]] = None
    default: Any = None
    required: bool = False
    nargs: Optional[str] = None
    help: Optional[str] = None
    type: Optional[str] = None

    @property
    def primary_option(self) -> str:
        """Preferred option string (a ``--long`` form when available)."""
        for opt in self.option_strings:
            if opt.startswith("--"):
                return opt
        return self.option_strings[0] if self.option_strings else self.dest

    @property
    def label(self) -> str:
        return self.primary_option if self.option_strings else self.dest

    @property
    def is_flag(self) -> bool:
        """True for boolean/counter switches that take no value."""
        return not self.takes_value

    @property
    def multiple(self) -> bool:
        if self.nargs in ("*", "+"):
            return True
        if isinstance(self.nargs, str) and self.nargs.isdigit():
            return int(self.nargs) > 1
        return False


# ----------------------------------------------------------------------
# Static extraction
# ----------------------------------------------------------------------


def _literal(node: Optional[ast.AST]) -> Any:
    """Best-effort evaluation of a constant AST node."""
    if node is None:
        return _MISSING
    try:
        return ast.literal_eval(node)
    except (ValueError, SyntaxError, TypeError):
        try:
            return ast.unparse(node)  # e.g. a name like ``int`` or ``Path``
        except Exception:  # pragma: no cover - very old/unusual nodes
            return _MISSING


def _keyword(call: ast.Call, name: str) -> Optional[ast.AST]:
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _spec_from_call(call: ast.Call) -> Optional[ArgSpec]:
    # The name-or-flags are the leading string positional arguments.
    option_strings: List[str] = []
    for arg in call.args:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            option_strings.append(arg.value)
        else:
            break
    if not option_strings:
        return None

    positional = not option_strings[0].startswith("-")

    action = _literal(_keyword(call, "action"))
    action = action if isinstance(action, str) else None

    choices_val = _literal(_keyword(call, "choices"))
    choices: Optional[List[str]] = None
    if isinstance(choices_val, (list, tuple, set)):
        choices = [str(c) for c in choices_val]

    default_val = _literal(_keyword(call, "default"))
    default = None if default_val is _MISSING else default_val

    type_val = _literal(_keyword(call, "type"))
    type_str = type_val if isinstance(type_val, str) else None

    nargs_val = _literal(_keyword(call, "nargs"))
    nargs = str(nargs_val) if nargs_val is not _MISSING else None

    help_val = _literal(_keyword(call, "help"))
    help_str = help_val if isinstance(help_val, str) else None

    required_val = _literal(_keyword(call, "required"))
    dest_val = _literal(_keyword(call, "dest"))
    dest = dest_val if isinstance(dest_val, str) else _derive_dest(option_strings, positional)

    takes_value = action not in _NO_VALUE_ACTIONS

    if positional:
        required = nargs not in ("?", "*")
    else:
        required = required_val is True

    return ArgSpec(
        option_strings=[] if positional else option_strings,
        dest=dest,
        positional=positional,
        takes_value=takes_value,
        action=action,
        choices=choices,
        default=default,
        required=required,
        nargs=nargs,
        help=help_str,
        type=type_str,
    )


def _derive_dest(option_strings: List[str], positional: bool) -> str:
    if positional:
        return option_strings[0]
    long = next((o for o in option_strings if o.startswith("--")), None)
    chosen = long or option_strings[0]
    return chosen.lstrip("-").replace("-", "_")


def extract_arguments(path: str | Path) -> List[ArgSpec]:
    """Return the arguments a script declares via ``add_argument(...)``.

    Raises :class:`ArgspecError` if the file cannot be read or parsed. Scripts
    that don't use argparse simply yield an empty list.
    """
    path = Path(path)
    try:
        source = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ArgspecError(f"could not read {path}: {exc}") from exc
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise ArgspecError(f"could not parse {path.name}: {exc}") from exc

    found: List[Tuple[int, ArgSpec]] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_argument"
        ):
            spec = _spec_from_call(node)
            if spec is not None:
                found.append((getattr(node, "lineno", 0), spec))

    # Preserve source order; drop duplicate dests (e.g. re-declared parsers).
    found.sort(key=lambda item: item[0])
    seen: set[str] = set()
    specs: List[ArgSpec] = []
    for _, spec in found:
        key = spec.dest or spec.primary_option
        if key in seen:
            continue
        seen.add(key)
        specs.append(spec)
    return specs


# ----------------------------------------------------------------------
# Mapping between an args list and per-flag values
# ----------------------------------------------------------------------


def _is_option_token(token: str) -> bool:
    if not token.startswith("-") or token == "-":
        return False
    # Treat "-3" / "-1.5" as values, not options.
    body = token[1:]
    return not body.replace(".", "", 1).isdigit()


def values_from_args(
    specs: List[ArgSpec], args: List[str]
) -> Tuple[Dict[str, Any], List[str]]:
    """Parse an existing args list into ``{dest: value}`` plus leftover tokens.

    Flag values are booleans; value options are strings (space-joined when the
    option accepts several values). Anything not matching a known option is
    returned as ``extras`` so it can be preserved.
    """
    by_option: Dict[str, ArgSpec] = {}
    for spec in specs:
        for opt in spec.option_strings:
            by_option[opt] = spec
    positionals = [s for s in specs if s.positional]

    values: Dict[str, Any] = {}
    extras: List[str] = []
    pos_index = 0
    i = 0
    n = len(args)

    while i < n:
        token = args[i]
        if _is_option_token(token):
            name, sep, inline = token.partition("=")
            spec = by_option.get(name)
            if spec is None:
                extras.append(token)
                i += 1
                continue
            if spec.takes_value:
                if sep:
                    values[spec.dest] = inline
                    i += 1
                elif spec.multiple:
                    collected: List[str] = []
                    i += 1
                    while i < n and not _is_option_token(args[i]):
                        collected.append(args[i])
                        i += 1
                    values[spec.dest] = " ".join(collected)
                else:
                    if i + 1 < n:
                        values[spec.dest] = args[i + 1]
                        i += 2
                    else:
                        values[spec.dest] = ""
                        i += 1
            else:
                values[spec.dest] = True
                i += 1
        else:
            if pos_index < len(positionals):
                spec = positionals[pos_index]
                if spec.multiple:
                    collected = []
                    while i < n and not _is_option_token(args[i]):
                        collected.append(args[i])
                        i += 1
                    values[spec.dest] = " ".join(collected)
                else:
                    values[spec.dest] = token
                    i += 1
                pos_index += 1
            else:
                extras.append(token)
                i += 1

    return values, extras


def args_from_values(
    specs: List[ArgSpec], values: Dict[str, Any], extras: Optional[List[str]] = None
) -> List[str]:
    """Compose an args list from per-flag values (inverse of the above)."""
    import shlex

    out: List[str] = []
    for spec in specs:
        value = values.get(spec.dest, _MISSING)
        if value is _MISSING:
            continue

        if spec.positional:
            if value in ("", None):
                continue
            if spec.multiple:
                out.extend(shlex.split(str(value)))
            else:
                out.append(str(value))
        elif spec.is_flag:
            if value:
                out.append(spec.primary_option)
        else:  # option that takes a value
            if value in ("", None):
                continue
            out.append(spec.primary_option)
            if spec.multiple:
                out.extend(shlex.split(str(value)))
            else:
                out.append(str(value))

    if extras:
        out.extend(extras)
    return out
