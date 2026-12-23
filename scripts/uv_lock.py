"""Whether uv.lock pins this project's direct dependencies, not only transitive names."""

import re


def _norm(name: str) -> str:
    """PEP 503: lowercase, and runs of `-`, `_` and `.` become one `-`."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _requirement_name(spec: str) -> str:
    """The distribution name from a PEP 508 requirement or a bare lock-file name."""
    name = re.match(r"[A-Za-z0-9._-]*", spec.strip())[0]  # a PEP 508 name ends at the first other character
    return _norm(name)


def dependency_names(specs) -> set[str]:
    names = set()
    for spec in specs or []:
        if isinstance(spec, str):
            names.add(_requirement_name(spec))
        elif isinstance(spec, dict) and isinstance(spec.get("name"), str):
            names.add(_norm(spec["name"]))
    return names


def direct_dependency_names(lock: dict, project_name: str) -> set[str]:
    """Names the root package lists as dependencies, including extras and dependency groups.

    uv records extras under optional-dependencies and dependency groups under dev-dependencies. Those are still direct: a name that
    only appears on some other package is transitive and must not count.
    """
    want = _norm(project_name)
    roots = [pkg for pkg in lock.get("package") or [] if _norm(str(pkg.get("name") or "")) == want]
    if len(roots) != 1:
        raise ValueError(f"lock names {len(roots)} packages called {project_name!r}, expected 1")
    root = roots[0]
    names = dependency_names(root.get("dependencies"))
    for key in ("optional-dependencies", "dev-dependencies"):
        for group in (root.get(key) or {}).values():
            names |= dependency_names(group)
    return names


def package_has_version(lock: dict, name: str) -> bool:
    want = _norm(name)
    matches = [pkg for pkg in lock.get("package") or [] if _norm(str(pkg.get("name") or "")) == want]
    return bool(matches) and all(isinstance(pkg.get("version"), str) and pkg["version"] for pkg in matches)


def unpinned_direct_dependencies(lock: dict, project_name: str, names: tuple[str, ...]) -> list[str]:
    """Direct names that the root package does not list, or whose [[package]] has no version."""
    direct = direct_dependency_names(lock, project_name)
    return [name for name in names if _norm(name) not in direct or not package_has_version(lock, name)]
