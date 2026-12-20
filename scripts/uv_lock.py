"""Whether uv.lock pins this project's direct dependencies, not only transitive names."""


def dependency_names(specs) -> set[str]:
    names = set()
    for spec in specs or []:
        if isinstance(spec, str):
            names.add(spec)
        elif isinstance(spec, dict) and isinstance(spec.get("name"), str):
            names.add(spec["name"])
    return names


def direct_dependency_names(lock: dict, project_name: str) -> set[str]:
    """Names the root package lists as dependencies, including extras.

    uv records extras under optional-dependencies. Those are still direct: a name that
    only appears on some other package is transitive and must not count.
    """
    roots = [pkg for pkg in lock.get("package") or [] if pkg.get("name") == project_name]
    if len(roots) != 1:
        return set()
    root = roots[0]
    names = dependency_names(root.get("dependencies"))
    for group in (root.get("optional-dependencies") or {}).values():
        names |= dependency_names(group)
    return names


def package_has_version(lock: dict, name: str) -> bool:
    matches = [pkg for pkg in lock.get("package") or [] if pkg.get("name") == name]
    return bool(matches) and all(isinstance(pkg.get("version"), str) and pkg["version"] for pkg in matches)


def unpinned_direct_dependencies(lock: dict, project_name: str, names: tuple[str, ...]) -> list[str]:
    """Direct names that the root package does not list, or whose [[package]] has no version."""
    direct = direct_dependency_names(lock, project_name)
    return [name for name in names if name not in direct or not package_has_version(lock, name)]
