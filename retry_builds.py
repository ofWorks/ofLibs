#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# dependencies = ["pyyaml"]
# ///
"""
Restart Braid lib builds that never completed (used by update-braid.yml).

Looks at the latest CI run on main of every Braid lib, and of the libs that build one
from source, and:

- starts a new build if the recipe, or a dependency built from source, changed since
  that run ("not built");
- reruns the failed jobs if GitHub never gave one of them a runner ("no runner");
- only reports any other failure ("build failed"). Retrying wouldn't fix it: pin or fix
  the lib, see "Upstream regressions" in AGENTS.md.

Prints a Markdown list for $GITHUB_STEP_SUMMARY. Libs given as arguments are skipped
(their build was just started). Needs `gh`, and full git history to compare recipes.

    uv run retry_builds.py --dry-run
    uv run retry_builds.py dawn jolt
"""

import argparse
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from rebuild_list import ROOT, has_workflow, source_deps
from update_libs import release_tags_by_lib

# Annotation GitHub leaves on a job it gave up assigning to a hosted runner.
NO_RUNNER = "not acquired by Runner"
OK = {"success", "skipped", "neutral"}


def gh(*args: str) -> str:
    result = subprocess.run(["gh", *args], cwd=ROOT, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout


def with_deps(lib: str, deps: dict[str, set[str]]) -> set[str]:
    """The lib plus everything it builds from source, transitively."""
    found, todo = set(), [lib]
    while todo:
        name = todo.pop()
        if name not in found:
            found.add(name)
            todo.extend(deps.get(name, ()))
    return found


def recipe_changed(sha: str, folders: set[str]) -> bool:
    """True if any of the folders differs between the commit and HEAD."""
    result = subprocess.run(
        ["git", "diff", "--quiet", sha, "HEAD", "--", *sorted(folders)],
        cwd=ROOT, capture_output=True, text=True,
    )
    if result.returncode > 1:
        raise RuntimeError(f"git diff {sha[:7]}: {result.stderr.strip()}")
    return result.returncode == 1


def got_no_runner(job: dict) -> bool:
    if job["conclusion"] != "cancelled" or job["steps"]:
        return False
    # A job cancelled by hand while queued looks the same, except for the annotation.
    path = f"repos/{{owner}}/{{repo}}/check-runs/{job['databaseId']}/annotations"
    return any(NO_RUNNER in (a["message"] or "") for a in json.loads(gh("api", path)))


def check_lib(lib: str, folders: set[str], dry_run: bool) -> list[str]:
    """Restart the lib's build if needed and return report lines."""
    runs = json.loads(gh(
        "run", "list", "--workflow", f"{lib}.yml", "--branch", "main", "--limit", "1",
        "--json", "databaseId,status,conclusion,headSha,url",
    ))
    if not runs or recipe_changed(runs[0]["headSha"], folders):
        if not dry_run:
            gh("workflow", "run", f"{lib}.yml", "--ref", "main")
        return [f"- **{lib}**: not built since its last change, started a build"]

    run = runs[0]
    if run["status"] != "completed" or run["conclusion"] in OK:
        return []

    run_id = str(run["databaseId"])
    jobs = json.loads(gh("run", "view", run_id, "--json", "jobs"))["jobs"]
    bad = [job for job in jobs if job["conclusion"] not in OK]
    no_runner = [job for job in bad if got_no_runner(job)]
    failed = [job for job in bad if job not in no_runner]

    def names(items: list[dict]) -> str:
        return ", ".join(job["name"] for job in items)

    lines = []
    if failed or not bad:
        what = names(failed) or run["conclusion"]
        lines.append(f"- **{lib}**: build failed, needs a look: {what} ([run]({run['url']}))")
    if no_runner:
        if not dry_run:
            gh("run", "rerun", run_id, "--failed")
        lines.append(f"- **{lib}**: no runner, rerunning: {names(no_runner)} ([run]({run['url']}))")
    return lines


def main():
    parser = argparse.ArgumentParser(description="Restart Braid lib builds that never completed.")
    parser.add_argument("skip", nargs="*", help="libs to leave alone")
    parser.add_argument("--dry-run", action="store_true", help="report without starting anything")
    args = parser.parse_args()

    deps = source_deps()
    braid = {lib for lib, tags in release_tags_by_lib().items() if "braid" in tags}
    libs = braid | {lib for lib in deps if with_deps(lib, deps) & braid}

    todo = sorted(lib for lib in libs - set(args.skip) if has_workflow(lib))
    lines, errors = [], []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {lib: pool.submit(check_lib, lib, with_deps(lib, deps), args.dry_run)
                   for lib in todo}
        for lib, future in futures.items():
            try:
                lines += future.result()
            except RuntimeError as error:
                errors.append(f"- **{lib}**: couldn't check or restart: {error}")

    print("### Unfinished builds" + (" (dry run)" if args.dry_run else ""))
    print()
    print("\n".join(lines + errors) or "None.")
    if errors:
        sys.exit(1)


if __name__ == "__main__":
    main()
