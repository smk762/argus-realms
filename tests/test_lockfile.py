"""Python dependencies install from uv.lock, so a range in pyproject.toml cannot float under CI."""

import re
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import uv_lock  # noqa: E402

DIRECT = (
    "argus-atlas",
    "argus-cortex",
    "h3",
    "psycopg",
    "pydantic",
    "structlog",
    "fastapi",
    "pytest",
    "ruff",
)


def test_uv_lock_pins_every_direct_dependency():
    text = (ROOT / "uv.lock").read_text()
    assert text.startswith("version = 1\n")
    assert 'requires-python = ">=3.12"' in text
    project_name = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["name"]
    lock = tomllib.loads(text)
    missing = uv_lock.unpinned_direct_dependencies(lock, project_name, DIRECT)
    assert not missing, missing


def test_a_name_only_present_transitively_is_not_a_pinned_direct_dependency():
    """A package name anywhere in the lock is not a pinned direct dependency.

    The previous assertion only searched for ``name = "<dep>"``, so a dependency removed
    from the project but still pulled in by another package would pass.
    """
    text = """\
version = 1
requires-python = ">=3.12"

[[package]]
name = "demo"
dependencies = [
    { name = "kept" },
    { name = "no-version" },
]

[package.optional-dependencies]
dev = [
    { name = "pytest" },
]

[[package]]
name = "kept"
version = "1.2.3"
dependencies = [
    { name = "left-behind" },
]

[[package]]
name = "left-behind"
version = "9.9.9"

[[package]]
name = "pytest"
version = "8.0.0"

[[package]]
name = "no-version"
"""
    # The old check. It cannot tell a direct pin from a transitive package entry.
    assert '\nname = "left-behind"\n' in text
    lock = tomllib.loads(text)
    assert uv_lock.unpinned_direct_dependencies(lock, "demo", ("left-behind",)) == ["left-behind"]
    assert uv_lock.unpinned_direct_dependencies(lock, "demo", ("no-version",)) == ["no-version"]
    assert uv_lock.unpinned_direct_dependencies(lock, "demo", ("kept", "pytest")) == []


def test_a_missing_or_duplicated_root_package_is_an_error():
    lock = {"package": [{"name": "other", "dependencies": [{"name": "kept"}]}]}
    with pytest.raises(ValueError, match="demo"):
        uv_lock.direct_dependency_names(lock, "demo")
    doubled = {"package": [{"name": "demo"}, {"name": "demo"}]}
    with pytest.raises(ValueError, match="2"):
        uv_lock.direct_dependency_names(doubled, "demo")
    underscored = {"package": [{"name": "atlas-realms", "dependencies": [{"name": "h3"}]}]}
    assert uv_lock.direct_dependency_names(underscored, "atlas_realms") == {"h3"}


def test_pep508_requirement_strings_count_as_distribution_names():
    assert uv_lock.dependency_names(["numpy>=1.26", "requests[socks]==2.31", "pkg ; python_version<'3.11'"]) == {
        "numpy",
        "requests",
        "pkg",
    }


@pytest.mark.parametrize("spec", ["pkg@https://example.com/p.whl", "pkg(>=1.0)", "pkg\t>=1.0", "pkg,"])
def test_a_requirement_name_ends_at_any_separator(spec):
    assert uv_lock.dependency_names([spec]) == {"pkg"}


def test_a_dependency_group_entry_is_a_direct_dependency():
    lock = {"package": [{"name": "demo", "dev-dependencies": {"dev": [{"name": "pytest"}]}}]}
    assert uv_lock.direct_dependency_names(lock, "demo") == {"pytest"}


def _sync_args_are_locked(args: str) -> bool:
    return "--locked" in args or "--frozen" in args


def _assert_every_sync_is_locked(text: str, *, makefile: bool = False, label: str = "") -> None:
    if makefile:
        # Only Make recipes can install dependencies; a comment or target text is not a command.
        pattern = r"(?m)^\t(?!\s*#)[^\n]*\$\(UV\) sync\b([^\n]*)"
    else:
        pattern = r"uv sync\b([^\n]*)"
    found = list(re.finditer(pattern, text))
    assert found, f"{label or ('Makefile' if makefile else 'text')} has no uv sync"
    for match in found:
        assert _sync_args_are_locked(match.group(1)), label or match.group(0)


_PIP_GLOBAL_VALUE_FLAGS = frozenset(
    {
        "--python",
        "--log",
        "--log-file",
        "--proxy",
        "--retries",
        "--timeout",
        "--exists-action",
        "--trusted-host",
        "--cert",
        "--client-cert",
        "--cache-dir",
        "--keyring-provider",
        "--use-feature",
        "--use-deprecated",
    }
)
_UV_GLOBAL_VALUE_FLAGS = frozenset(
    {
        "--directory",
        "--project",
        "--config-file",
        "--cache-dir",
        "--python-preference",
        "--python-fetch",
        "--allow-insecure-host",
        "--default-index",
        "--index",
        "--index-url",
        "--extra-index-url",
        "--find-links",
        "--color",
    }
)
_UV_RUN_VALUE_FLAGS = _UV_GLOBAL_VALUE_FLAGS | frozenset(
    {
        "-p",
        "--python",
        "-w",
        "--with",
        "--with-editable",
        "--with-requirements",
        "--extra",
        "--no-extra",
        "--group",
        "--no-group",
        "--only-group",
        "--no-editable-package",
        "--env-file",
        "--package",
        "--python-platform",
        "--resolution",
        "--prerelease",
        "--index-strategy",
        "--keyring-provider",
        "--exclude-newer",
        "--link-mode",
        "--max-redirects",
    }
)
_SHELL_PREFIXES = frozenset({"if", "then", "elif", "else", "do", "{", "!", "command", "exec", "time"})
_SHELL_PUNCT_CHARS = frozenset(";&|()\n")
_ENV_VALUE_FLAGS = frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"})
_SUDO_VALUE_FLAGS = frozenset({"-u", "--user", "-g", "--group", "-C", "-h", "-p", "-r", "-t", "-U", "-D"})
_ENV_ASSIGN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*")
_PIP_EXE_RE = re.compile(r"pip(?:\d+(?:\.\d+)*)?")
_PYTHON_EXE_RE = re.compile(r"python(?:\d+(?:\.\d+)*)?")
_PYTHON_M_FLAG_RE = re.compile(r"-[A-Za-z]*m")
_PYTHON_MPIP_FLAG_RE = re.compile(r"-[A-Za-z]*mpip(?:\.__main__)?")
_PYTHON_M_ANY_FLAG_RE = re.compile(r"-[A-Za-z]*m.+")
_PYTHON_C_FLAG_RE = re.compile(r"-[A-Za-z]*c.*")


def _workflow_run_scripts(text: str, *, label: str = "") -> list[str]:
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise AssertionError(f"invalid workflow YAML in {label or 'workflow'}: {exc}") from exc
    if isinstance(doc, str):
        return [doc]
    scripts: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            run = node.get("run")
            if isinstance(run, str):
                scripts.append(run)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(doc)
    return scripts


def _tokenize_shell(text: str) -> list[tuple[str, bool]]:
    """Lex shell text into (token, is_separator) pairs, keeping quoted punctuation out of operators."""
    tokens: list[tuple[str, bool]] = []
    buf: list[str] = []
    has_token = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in " \t\r":
            if has_token:
                tokens.append(("".join(buf), False))
                buf = []
                has_token = False
            i += 1
        elif ch == "#" and not has_token:
            nl = text.find("\n", i)
            i = n if nl == -1 else nl
        elif ch in _SHELL_PUNCT_CHARS:
            if has_token:
                tokens.append(("".join(buf), False))
                buf = []
                has_token = False
            tokens.append((ch, True))
            i += 1
        elif ch == "'":
            has_token = True
            end = text.find("'", i + 1)
            if end == -1:
                raise ValueError("No closing quotation")
            buf.append(text[i + 1 : end])
            i = end + 1
        elif ch == '"':
            has_token = True
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n and text[i + 1] in {'"', "\\", "$", "`"}:
                    buf.append(text[i + 1])
                    i += 2
                else:
                    buf.append(text[i])
                    i += 1
            if i >= n:
                raise ValueError("No closing quotation")
            i += 1
        elif ch == "\\":
            has_token = True
            if i + 1 < n:
                buf.append(text[i + 1])
                i += 2
            else:
                buf.append(ch)
                i += 1
        else:
            has_token = True
            buf.append(ch)
            i += 1
    if has_token:
        tokens.append(("".join(buf), False))
    return tokens


def _split_shell_commands(script: str) -> list[list[str]]:
    joined = re.sub(r"\\\r?\n", " ", script)
    try:
        tokens = _tokenize_shell(joined)
    except ValueError:
        commands: list[list[str]] = []
        for line in joined.splitlines():
            code = line.split("#", 1)[0]
            for segment in re.split(r"(?:&&|\|\||[;|&()])", code):
                parts = segment.split()
                if parts:
                    commands.append(parts)
        return commands
    commands = []
    current: list[str] = []
    for token, is_sep in tokens:
        if is_sep:
            if current:
                commands.append(current)
                current = []
        else:
            current.append(token)
    if current:
        commands.append(current)
    return commands


def _skip_wrapper_options(cmd: list[str], start: int, value_flags: frozenset[str]) -> int:
    i = start
    while i < len(cmd):
        tok = cmd[i]
        if tok == "--":
            return i + 1
        if tok in value_flags:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        break
    return i


def _strip_shell_prefixes(cmd: list[str]) -> list[str]:
    i = 0
    while i < len(cmd):
        tok = cmd[i]
        if tok in _SHELL_PREFIXES or _ENV_ASSIGN_RE.fullmatch(tok):
            i += 1
            if tok == "exec":
                i = _skip_wrapper_options(cmd, i, frozenset({"-a"}))
            elif tok in {"command", "time"}:
                i = _skip_wrapper_options(cmd, i, frozenset())
        elif tok == "env":
            i = _skip_wrapper_options(cmd, i + 1, _ENV_VALUE_FLAGS)
        elif tok == "sudo":
            i = _skip_wrapper_options(cmd, i + 1, _SUDO_VALUE_FLAGS)
        else:
            break
    return cmd[i:]


def _uv_subcommand(cmd: list[str]) -> tuple[str, list[str]] | None:
    i = _skip_wrapper_options(cmd, 1, _UV_GLOBAL_VALUE_FLAGS)
    if i >= len(cmd):
        return None
    return cmd[i], cmd[i + 1 :]


def _uv_run_target(args: list[str]) -> tuple[list[str], bool] | None:
    module_mode = False
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--":
            i += 1
            break
        if tok in {"-m", "--module"}:
            module_mode = True
            i += 1
            continue
        if tok in _UV_RUN_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        break
    return (args[i:], module_mode) if i < len(args) else None


def _pip_args_from_command(cmd: list[str]) -> list[str] | None:
    cmd = _strip_shell_prefixes(cmd)
    if not cmd:
        return None
    exe = Path(cmd[0]).name
    if _PIP_EXE_RE.fullmatch(exe):
        return cmd[1:]
    if _PYTHON_EXE_RE.fullmatch(exe):
        i = 1
        while i < len(cmd):
            tok = cmd[i]
            if tok == "--":
                return None
            if _PYTHON_M_FLAG_RE.fullmatch(tok):
                return cmd[i + 2 :] if i + 1 < len(cmd) and cmd[i + 1] in {"pip", "pip.__main__"} else None
            if _PYTHON_MPIP_FLAG_RE.fullmatch(tok):
                return cmd[i + 1 :]
            if _PYTHON_M_ANY_FLAG_RE.fullmatch(tok):
                return None
            if tok in {"-W", "-X", "--check-hash-based-pycs"}:
                i += 2
                continue
            if tok.startswith("-"):
                if _PYTHON_C_FLAG_RE.fullmatch(tok):
                    return None
                i += 1
                continue
            return None
        return None
    if exe == "uv":
        sub = _uv_subcommand(cmd)
        if sub is None:
            return None
        subcmd, subargs = sub
        if subcmd == "pip":
            return subargs
        if subcmd == "run":
            target = _uv_run_target(subargs)
            if target is None:
                return None
            target_cmd, module_mode = target
            if module_mode:
                return target_cmd[1:] if target_cmd[0] in {"pip", "pip.__main__"} else None
            return _pip_args_from_command(target_cmd)
    return None


def _pip_install_args(cmd: list[str]) -> list[str] | None:
    pip_args = _pip_args_from_command(cmd)
    if pip_args is None:
        return None
    i = 0
    while i < len(pip_args):
        tok = pip_args[i]
        if tok == "--":
            return None
        if tok in _PIP_GLOBAL_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return pip_args[i + 1 :] if tok == "install" else None
    return None


def _install_requires_hashes(install_args: list[str]) -> bool:
    opts = install_args[: install_args.index("--")] if "--" in install_args else install_args
    return "--require-hashes" in opts


def _assert_command_has_no_unlocked_pip_install(cmd: list[str], *, label: str = "") -> None:
    install_args = _pip_install_args(cmd)
    if install_args is not None and not _install_requires_hashes(install_args):
        raise AssertionError(f"unlocked pip install in {label or 'workflow'}: {' '.join(cmd)}")
    stripped = _strip_shell_prefixes(cmd)
    if not stripped:
        return
    exe = Path(stripped[0]).name
    if exe == "uv":
        sub = _uv_subcommand(stripped)
        if sub is not None and sub[0] == "run":
            target = _uv_run_target(sub[1])
            if target is not None and not target[1]:
                _assert_command_has_no_unlocked_pip_install(target[0], label=label)
        return
    if exe in {"sh", "bash", "zsh", "dash"}:
        i = 1
        saw_c = False
        while i < len(stripped):
            tok = stripped[i]
            if tok == "--":
                i += 1
                break
            if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", tok):
                saw_c = True
            if re.fullmatch(r"[-+][A-Za-z]*o", tok):
                i += 2
                continue
            if tok.startswith(("-", "+")):
                i += 1
                continue
            break
        if saw_c and i < len(stripped):
            _assert_script_has_no_unlocked_pip_install(stripped[i], label=label)


def _assert_script_has_no_unlocked_pip_install(script: str, *, label: str = "") -> None:
    for cmd in _split_shell_commands(script):
        _assert_command_has_no_unlocked_pip_install(cmd, label=label)


def _assert_no_unlocked_pip_install(text: str, *, label: str = "") -> None:
    for script in _workflow_run_scripts(text, label=label):
        _assert_script_has_no_unlocked_pip_install(script, label=label)


def test_install_uses_the_lock():
    _assert_every_sync_is_locked((ROOT / "Makefile").read_text(), makefile=True)
    # GitHub Actions runs both extensions. An empty match must fail: a missing or
    # renamed workflows directory, or only *.yaml files, would otherwise pass.
    workflows_dir = ROOT / ".github" / "workflows"
    workflows = [*workflows_dir.glob("*.yml"), *workflows_dir.glob("*.yaml")]
    assert workflows, "no workflow files found"
    for path in workflows:
        text = path.read_text()
        assert "uv pip install" not in text, path.name
        _assert_no_unlocked_pip_install(text, label=path.name)
        if "uv sync" in text:
            _assert_every_sync_is_locked(text, label=path.name)


def test_lock_check_rejects_a_second_unlocked_uv_sync():
    mixed = "run: uv sync --locked --python 3.12\nrun: uv sync --python 3.12\n"
    with pytest.raises(AssertionError):
        _assert_every_sync_is_locked(mixed)
    makefile = "install:\n\t$(UV) sync --locked --python 3.12\nextra:\n\t$(UV) sync --python 3.12\n"
    with pytest.raises(AssertionError):
        _assert_every_sync_is_locked(makefile, makefile=True)


def test_makefile_lock_check_ignores_comments():
    makefile = "# $(UV) sync --locked --python 3.12\ninstall:\n\t@echo install dependencies\n"
    with pytest.raises(AssertionError, match="has no uv sync"):
        _assert_every_sync_is_locked(makefile, makefile=True)


@pytest.mark.parametrize("makefile", [False, True])
def test_lock_check_rejects_text_with_no_uv_sync(makefile):
    with pytest.raises(AssertionError, match="has no uv sync"):
        _assert_every_sync_is_locked("run: make test\n", makefile=makefile)


def _assert_every_run_is_no_sync(text: str) -> None:
    pattern = r"\$\(UV\) run\b([^\n]*)"
    found = list(re.finditer(pattern, text))
    assert found, "Makefile has no $(UV) run commands"
    for match in found:
        assert "--no-sync" in match.group(1), f"recipe omits --no-sync: {match.group(0)}"


def test_every_run_recipe_uses_no_sync():
    _assert_every_run_is_no_sync((ROOT / "Makefile").read_text())


def test_run_recipe_check_rejects_uv_run_without_no_sync():
    recipe = "test:\n\t$(UV) run pytest\n"
    with pytest.raises(AssertionError, match="omits --no-sync"):
        _assert_every_run_is_no_sync(recipe)


@pytest.mark.parametrize(
    "snippet",
    [
        '      - run: pip install "pillow>=10.0"\n',
        "      - run: python3 -m pip install requests\n",
        "      - run: python3 -mpip install requests\n",
        "      - run: python3 -um pip install requests\n",
        "      - run: python3.12 -u -m pip --no-cache-dir install requests\n",
        "      - run: pip3.12 install pillow\n",
        "      - run: /usr/bin/pip3.12 --python /usr/bin/python3.12 install pillow\n",
        "      - run: pip --proxy http://proxy.local:8080 install pillow\n",
        "      - run: PATH=/usr/bin:/bin pip install pillow\n",
        "      - run: env -u PIP_CONFIG_FILE pip install pillow\n",
        "      - run: sudo -u root pip install pillow\n",
        "      - run: pip install foo # --require-hashes\n",
        "      - run: pip install --require-hashes -r req.txt && pip install bar\n",
        "      - run: pip install foo -- --require-hashes\n",
        "      - run: |\n          pip \\\n            install pillow\n",
        "      - run: |\n          echo ok;\n          pip install pillow\n",
        "      - run: |\n          true &&\n          pip install pillow\n",
        "      - run: |\n          false ||\n          pip install pillow\n",
        "      - run: |\n          (\n          pip install pillow\n          )\n",
        "      - run: |\n          [ -f ok ] || { pip install pillow; }\n",
        "      - run: bash -c 'pip install pillow'\n",
        "      - run: bash -euo pipefail -c 'pip install pillow'\n",
        "      - run: bash -eco pipefail 'pip install pillow'\n",
        "      - run: sh -co pipefail 'pip install pillow'\n",
        "      - run: bash -c -o pipefail 'pip install pillow'\n",
        "      - run: bash -c -- 'pip install pillow'\n",
        "      - run: uv run --no-sync -m pip install pillow\n",
        "      - run: uv run --no-sync -- python -m pip install pillow\n",
        "      - run: uv run --no-sync bash -c 'pip install pillow'\n",
        "      - run: |\n          set -euo pipefail # strict\n          pip install pillow\n",
        "      - run: |\n          pip install --require-hashes -r req.txt # pinned\n          pip install pillow\n",
        "      - run: |\n          echo ok # don't break\n          pip install pillow\n",
    ],
)
def test_lock_check_rejects_unlocked_pip_install(snippet):
    with pytest.raises(AssertionError, match="unlocked pip install"):
        _assert_no_unlocked_pip_install(snippet, label="ci.yml")


@pytest.mark.parametrize(
    "snippet",
    [
        "      - run: pip install --require-hashes -r req.txt\n",
        "      - run: |\n          pip install \\\n            --require-hashes \\\n            -r req.txt\n",
        "      # Never run pip install pillow here\n      - run: uv sync --locked\n",
        "      - run: |\n          # pip install pillow\n          uv sync --locked\n",
        "      - run: uv run --no-sync python scripts/foo.py pip install\n",
        "      - run: uv run --no-sync echo pip install pillow\n",
        "      - run: bash scripts/foo.sh -c 'pip install pillow'\n",
        '      - run: echo ";" pip install pillow\n',
        "      - run: echo '|' pip install pillow\n",
    ],
)
def test_lock_check_accepts_hashed_pip_install_and_comments(snippet):
    _assert_no_unlocked_pip_install(snippet, label="ci.yml")


def test_split_shell_commands_keeps_quoted_punctuation_in_same_command():
    assert _split_shell_commands('echo ";" pip install pillow') == [["echo", ";", "pip", "install", "pillow"]]
    assert _split_shell_commands("echo '|' && echo ';'") == [["echo", "|"], ["echo", ";"]]


def test_lock_check_rejects_invalid_workflow_yaml():
    with pytest.raises(AssertionError, match="invalid workflow YAML"):
        _assert_no_unlocked_pip_install("- run: pip install --only-binary=:all: pillow\n", label="ci.yml")


def test_static_job_scopes_opsec_denylist_to_build_check_step():
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    assert "OPSEC_DENYLIST" not in (workflow.get("env") or {}), (
        "workflow-level env must not expose OPSEC_DENYLIST to static job setup steps"
    )
    job = workflow["jobs"]["static"]
    assert "OPSEC_DENYLIST" not in (job.get("env") or {}), (
        "static job must not expose OPSEC_DENYLIST to checkout, setup-uv, or uv sync"
    )
    steps_with_secret = [s for s in job["steps"] if "OPSEC_DENYLIST" in (s.get("env") or {})]
    assert len(steps_with_secret) == 1
    assert "scripts/build_static.py --check" in steps_with_secret[0].get("run", "")
