#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# dependencies = ["pyyaml"]
# ///
"""
Given libs whose recipe changed, list the libs whose CI should run.

A lib that builds another ofLibs lib from source (a `kind: chaletProject` target with
`location: ../<dep>`) has to rebuild when that dependency changes. The mapping is read
from the recipes, so there is no list to keep in sync. Libs without a top-level workflow
in .github/workflows/ (e.g. ones in _disabled/) are left out, since there is nothing to run.

    uv run rebuild_list.py zlib-ng fmt
    libs=fmt zlib-ng
    rebuild=assimp mango opencv

`libs` are the changed libs themselves, `rebuild` the dependents (transitively) that
didn't change. The output is in `key=value` form for $GITHUB_OUTPUT.
"""

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
WORKFLOWS = ROOT / ".github" / "workflows"


def source_deps() -> dict[str, set[str]]:
    """Map each lib to the libs it builds from source via chaletProject targets."""
    deps: dict[str, set[str]] = {}
    for recipe in sorted(ROOT.glob("*/chalet.yaml")):
        targets = (yaml.safe_load(recipe.read_text()) or {}).get("targets") or {}
        for target in targets.values():
            if isinstance(target, dict) and target.get("kind") == "chaletProject":
                location = Path(str(target.get("location", "")))
                if location.parent == Path(".."):
                    deps.setdefault(recipe.parent.name, set()).add(location.name)
    return deps


def has_workflow(lib: str) -> bool:
    return (WORKFLOWS / f"{lib}.yml").is_file()


def main():
    changed = set(sys.argv[1:])
    deps = source_deps()

    # Expand until nothing new appears, so dependents of dependents rebuild too.
    affected = set(changed)
    while True:
        more = {lib for lib, uses in deps.items() if uses & affected} - affected
        if not more:
            break
        affected |= more

    libs = sorted(lib for lib in changed if has_workflow(lib))
    rebuild = sorted(lib for lib in affected - changed if has_workflow(lib))
    print(f"libs={' '.join(libs)}")
    print(f"rebuild={' '.join(rebuild)}")


if __name__ == "__main__":
    main()
