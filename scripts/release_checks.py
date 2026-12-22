"""The release checks the publish workflow runs. Each prints what it checked and exits 1 on a fault.

release_checks.py tag --tag v1.2.3
    The tag is a release tag, and `pyproject.toml`, `uv.lock` and `CHANGELOG.md` all say its
    version; a final release leaves no fragment in `changelog.d/`.

release_checks.py live --ref refs/tags/v1.2.3
    The commit that a tag, a branch or a SHA names is on main and has a run of the workflow
    `Warehouse live tests` that passed with every test on every warehouse. Reads GitHub's public
    API, with the token in GH_TOKEN if there is one. `--warn` prints a fault as a warning and
    exits 0.

release_checks.py notes --tag v1.2.3 --out release-assets/RELEASE_NOTES.md
    Extract the tag's `CHANGELOG.md` section, rewrite relative repository links to the tag's
    blob URL, add the install command and compare link, and write the GitHub Release body.

release_checks.py fetch --version 1.2.3 --dist-dir dist
    A published file is never replaced, and a second build of the sdist is not byte for byte
    the first. So before a release is built, each of its files the index already holds is
    taken from the index into `--dist-dir`, its digest checked; a run that follows a finished
    or half-finished upload then checks and releases the published bytes. With nothing
    published it takes nothing.

release_checks.py dist --dist-dir dist
    The built distribution: one wheel and one sdist of the project's version, the wheel's
    metadata, programs, typing marker and contract files, and nothing in it from outside the
    package. Then the wheel is installed alone in a new environment, where the example package
    is loaded, asked a question on DuckDB and answered, the three programs start, and a type
    checker accepts a caller's imports.

release_checks.py published --version 1.2.3 --dist-dir release-assets/python
    The index holds exactly the files of `--dist-dir`, byte for byte, and the release installs
    from the index into a new environment and passes the same checks there.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
import venv
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "semantic-rails"
PROGRAMS = ("semantic-rails", "semantic-rails-architect-mcp", "semantic-rails-query-mcp")
CONTRACTS = ("metric_portability.v2.json", "semantic_contract.v1.json", "validation_report.v1.json")
TAG = re.compile(r"v(\d+\.\d+\.\d+)((?:a|b|rc)\d+|\.post\d+)?")
CHANGELOG_HEADING = re.compile(r"^## (\d+\.\d+\.\d+(?:(?:a|b|rc)\d+|\.post\d+)?)(?:[ \t]+(.+))?$")
RELATIVE_LINK = re.compile(r"\]\((?!https?://|mailto:|#)([^)]+)\)")
MAX_RELEASE_NOTES_CHARS = 125_000
DEFAULT_REPO = "semantic-rails/semantic-rails"
LIVE_WORKFLOW = "warehouse-live.yml"
WHOLE_RUN = "Every test ran on every warehouse"  # its job that only a whole run completes
QUESTION = {"metrics": ["emails_sent", "delivery_rate"], "by": ["account.plan"]}
ANSWER = [["pro", 4, 0.75]]

# Run by the new environment's Python, in a folder that holds a copy of the example package and
# its rows and nothing of this repository's source.
INSTALLED = """
import json, sys
from importlib.metadata import version
from pathlib import Path

import semantic_rails
from semantic_rails import catalog, check_package, load_package, query, render_text

expected, question, answer = json.loads(sys.argv[1])
assert version("semantic-rails") == semantic_rails.__version__ == expected, semantic_rails.__version__
assert Path(sys.prefix) in Path(semantic_rails.__file__).parents, semantic_rails.__file__
package = load_package("examples/pigeon")
report = check_package(package)
assert report.summary.fail == report.summary.failed == 0, render_text(report)
assert catalog(package).total > 0
result = query(package, question)
assert result.verdict == "defined", render_text(result)
assert result.model_dump(mode="json")["rows"] == answer, result.rows
assert "emails_sent" in render_text(result, include=["sql"])
"""

# What a caller's own type checker is given.
TYPED = (
    "from semantic_rails import CallerView, QueryResult, load_package, query, render_text\n"
    'result: QueryResult = query(load_package("p"), {"metrics": ["m"]}, caller_view=CallerView())\n'
    'text: str = render_text(result, include=["sql"], verbose=True)\n'
)


class Fault(Exception):
    """What a check found wrong."""


def project_version() -> str:
    return str(tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"])


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------- the tag
def check_tag(tag: str) -> str:
    match = TAG.fullmatch(tag)
    if match is None:
        raise Fault(f"{tag} is not a release tag such as v1.2.3, v1.2.3rc1 or v1.2.3.post1")
    version = tag[1:]
    if project_version() != version:
        raise Fault(f"pyproject.toml says {project_version()}, the tag says {version}")
    locked = [
        package["version"]
        for package in tomllib.loads((ROOT / "uv.lock").read_text("utf-8"))["package"]
        if package["name"] == PROJECT
    ]
    if locked != [version]:
        raise Fault(f"uv.lock says {locked}, the tag says {version}; run `uv lock`")
    heading = re.compile(rf"^## {re.escape(version)}( |$)", re.MULTILINE)
    if heading.search((ROOT / "CHANGELOG.md").read_text("utf-8")) is None:
        raise Fault(f"CHANGELOG.md has no `## {version}` entry")
    if match.group(2) is None:
        left = sorted(p.name for p in (ROOT / "changelog.d").glob("*.md") if p.name != "README.md")
        if left:
            raise Fault(f"changelog.d/ still holds fragments of a final release: {left}")
    return f"{tag}: pyproject.toml, uv.lock and CHANGELOG.md say {version}"


# ---------------------------------------------------------------- the live run
def github(path: str) -> Any:
    request = urllib.request.Request(
        f"https://api.github.com/repos/{DEFAULT_REPO}/{path}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "release-checks"},
    )
    if token := os.environ.get("GH_TOKEN"):
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read())


def check_live(ref: str) -> str:
    commit = github(f"commits/{ref}")["sha"]
    # page 2 of the comparison leaves out its files, which GitHub can take a minute to list
    compared = github(f"compare/{commit}...main?per_page=1&page=2")
    if compared["status"] not in ("ahead", "identical"):
        raise Fault(
            f"{commit} is not on main. The live tests run on main alone, so merge the release "
            "first, then test and tag the commit that lands there."
        )
    query = f"event=workflow_dispatch&head_sha={commit}&per_page=100"
    seen = []
    again = ""
    going = False
    for run in github(f"actions/workflows/{LIVE_WORKFLOW}/runs?{query}")["workflow_runs"]:
        outcome = run["conclusion"] or run["status"]
        jobs = github(f"actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
        ended = {job["name"]: job["conclusion"] for job in jobs}
        last = ended.pop(WHOLE_RUN, None)
        if (outcome, last) == ("success", "success"):
            return f"{commit}: every live test passed on every warehouse, {run['html_url']}"
        if outcome == "success":
            outcome = f"passed, without the job `{WHOLE_RUN}`"
        elif run["conclusion"] and last and "skipped" not in ended.values() and not again:
            # it was asked for every warehouse, and its last job can still run
            failed = " --failed" if set(ended.values()) <= {"success", "failure"} else ""
            again = f"`gh run rerun {run['id']}{failed}`"
        going = going or not run["conclusion"]
        seen.append(f"  {run['html_url']}: {outcome}")
    if going:
        todo = "A run has not ended yet: wait for it, then run this check again."
    elif again:
        todo = (
            f"If a warehouse was at fault, repeat the run: {again}. That tests this commit for 30 "
            "days, also when main has moved on. If the engine was at fault, release a newer commit "
            "with the fix, under a new version if this one is tagged."
        )
    else:
        todo = (
            "While it is the newest commit on main, a maintainer starts one: `gh workflow run "
            f"{LIVE_WORKFLOW} --ref main -f warehouse=all`. Once main has moved on, release a "
            "newer commit, under a new version if this one is tagged."
        )
    raise Fault(
        f"No run of every live test on every warehouse has passed on {commit}. {todo}\n"
        + "\n".join(["Live runs on this commit:", *(seen or ["  none"])])
    )


def _clean_dashes(text: str) -> str:
    return text.replace(" — ", " - ").replace("—", "-")


def render_release_notes(
    tag: str,
    changelog_text: str,
    repo: str = DEFAULT_REPO,
) -> str:
    """Build GitHub Release markdown for `tag` from its `CHANGELOG.md` entry."""
    match = TAG.fullmatch(tag)
    if match is None:
        raise Fault(f"{tag} is not a release tag such as v1.2.3, v1.2.3rc1 or v1.2.3.post1")
    version = tag[1:]
    is_prerelease = bool(match.group(2) and not match.group(2).startswith(".post"))

    lines = changelog_text.splitlines()
    sections: list[tuple[int, str, str]] = []
    for index, line in enumerate(lines):
        if line.startswith("## "):
            parsed = CHANGELOG_HEADING.fullmatch(line.strip())
            if parsed:
                sections.append((index, parsed.group(1), parsed.group(2) or ""))
            else:
                sections.append((index, "", ""))

    target_idx = next((i for i, (_, ver, _) in enumerate(sections) if ver == version), None)
    if target_idx is None:
        raise Fault(f"CHANGELOG.md has no `## {version}` entry")

    start_line, _, rest_heading = sections[target_idx]
    end_line = sections[target_idx + 1][0] if target_idx + 1 < len(sections) else len(lines)
    body = "\n".join(lines[start_line + 1 : end_line]).strip()
    if not body:
        raise Fault(f"CHANGELOG.md entry for {version} is empty")

    heading_parts = [p.strip() for p in _clean_dashes(rest_heading).split(" - ") if p.strip()]
    subtitle = ""
    if len(heading_parts) >= 2:
        subtitle = f"**{' - '.join(heading_parts[1:])}**\n\n"
    elif len(heading_parts) == 1 and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", heading_parts[0]):
        subtitle = f"**{heading_parts[0]}**\n\n"

    base_url = f"https://github.com/{repo}"
    rewritten_body = RELATIVE_LINK.sub(
        lambda m: f"]({base_url}/blob/{tag}/{m.group(1)})",
        _clean_dashes(body),
    )

    previous_version: str | None = None
    for _, ver, _ in sections[target_idx + 1 :]:
        if not ver:
            continue
        ver_match = TAG.fullmatch(f"v{ver}")
        ver_is_prerelease = bool(
            ver_match and ver_match.group(2) and not ver_match.group(2).startswith(".post")
        )
        if not is_prerelease and ver_is_prerelease:
            continue
        previous_version = ver
        break

    compare = (
        f"**Full Changelog**: {base_url}/compare/v{previous_version}...{tag}"
        if previous_version
        else f"**Full Changelog**: {base_url}/commits/{tag}"
    )
    install = f"```bash\npip install {PROJECT}=={version}\n```\n\n"
    notes = f"{subtitle}{install}{rewritten_body}\n\n---\n\n{compare}\n"
    if len(notes) > MAX_RELEASE_NOTES_CHARS:
        raise Fault(
            f"release notes for {tag} are {len(notes)} characters, over GitHub's "
            f"{MAX_RELEASE_NOTES_CHARS}-character limit"
        )
    return notes


def write_release_notes(
    tag: str,
    out: Path | None,
    repo: str = DEFAULT_REPO,
    changelog_path: Path | None = None,
) -> str:
    source = changelog_path or (ROOT / "CHANGELOG.md")
    notes = render_release_notes(tag, source.read_text("utf-8"), repo=repo)
    if out is None:
        sys.stdout.write(notes)
        return ""
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(notes, encoding="utf-8")
    return f"{tag}: wrote {len(notes)} characters of release notes to {out}"


# ---------------------------------------------------------------- the built files
def release_files(dist: Path, version: str) -> tuple[Path, Path]:
    wheel = dist / f"semantic_rails-{version}-py3-none-any.whl"
    sdist = dist / f"semantic_rails-{version}.tar.gz"
    found = sorted(p.name for p in dist.iterdir() if p.name.startswith("semantic_rails-"))
    if found != sorted([wheel.name, sdist.name]):
        raise Fault(f"{dist} holds {found}; a release is {wheel.name} and {sdist.name}")
    return wheel, sdist


def check_wheel(wheel: Path, version: str) -> str:
    info = f"semantic_rails-{version}.dist-info"
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        outside = sorted(n for n in names if not n.startswith(("semantic_rails/", f"{info}/")))
        if outside:
            raise Fault(f"the wheel holds files from outside the package: {outside[:5]}")
        source = {
            p.relative_to(ROOT).as_posix()
            for p in (ROOT / "semantic_rails").rglob("*.py")
            if "__pycache__" not in p.parts
        }
        wanted = source | {"semantic_rails/py.typed"}
        wanted |= {f"semantic_rails/contracts/{name}" for name in CONTRACTS}
        wanted |= {f"{info}/licenses/LICENSE", f"{info}/licenses/NOTICE"}
        if wanted - names:
            raise Fault(f"the wheel lacks {sorted(wanted - names)[:5]}")
        extra = {n for n in names if n.startswith("semantic_rails/") and n.endswith(".py")} - source
        if extra:
            raise Fault(f"the wheel holds modules the source tree does not: {sorted(extra)[:5]}")
        for schema in sorted((ROOT / "schemas").glob("*.json")):
            if archive.read(f"semantic_rails/contracts/{schema.name}") != schema.read_bytes():
                raise Fault(f"the wheel's {schema.name} differs from schemas/{schema.name}")
        metadata = archive.read(f"{info}/METADATA").decode("utf-8")
        if f"\nVersion: {version}\n" not in metadata:
            raise Fault(f"the wheel's metadata does not say Version: {version}")
        programs = archive.read(f"{info}/entry_points.txt").decode("utf-8")
        missing = [name for name in PROGRAMS if f"\n{name} = " not in programs]
        if missing:
            raise Fault(f"the wheel declares no program {missing}")
    return f"{wheel.name}: {len(source)} modules, {len(CONTRACTS)} contract files, {len(PROGRAMS)} programs"


def check_sdist(sdist: Path, version: str) -> str:
    top = f"semantic_rails-{version}"
    with tarfile.open(sdist) as archive:
        names = set(archive.getnames())
    wanted = {f"{top}/{name}" for name in ("pyproject.toml", "README.md", "LICENSE", "NOTICE")}
    wanted |= {
        f"{top}/PKG-INFO",
        f"{top}/semantic_rails/__init__.py",
        f"{top}/semantic_rails/py.typed",
    }
    if wanted - names:
        raise Fault(f"the sdist lacks {sorted(wanted - names)}")
    private = sorted(n for n in names if re.search(r"(^|/)(\.env|\.git|\.github|\.venv)(/|$)", n))
    if private:
        raise Fault(f"the sdist holds {private[:5]}")
    return f"{sdist.name}: {len(names)} files"


# ---------------------------------------------------------------- the installed release
def run(command: list[str], cwd: Path, what: str) -> str:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV")}
    done = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise Fault(f"{what} failed:\n{done.stdout}{done.stderr}")
    return done.stdout


def check_installed(
    requirement: str, version: str, pip_options: tuple[str, ...] = (), tries: int = 1
) -> str:
    """Install `requirement` alone in a new environment and use it as a caller does. An index may
    list a new file a little after it takes it, so the install is tried `tries` times."""
    with tempfile.TemporaryDirectory(prefix="release-check-") as temp:
        work = Path(temp)
        venv.EnvBuilder(with_pip=True).create(work / "venv")
        bin_dir = work / "venv" / ("Scripts" if os.name == "nt" else "bin")
        python = str(bin_dir / "python")
        pip = [python, "-m", "pip", "install", "--quiet", "--disable-pip-version-check"]
        for left in range(tries - 1, -1, -1):
            try:
                run([*pip, *pip_options, requirement], work, f"installing {requirement}")
                break
            except Fault:
                if not left:
                    raise
                time.sleep(15)
        examples = work / "examples"
        shutil.copytree(
            ROOT / "examples" / "pigeon",
            examples / "pigeon",
            ignore=shutil.ignore_patterns("*.duckdb"),
        )
        shutil.copy(ROOT / "examples" / "pigeon_data.py", examples / "pigeon_data.py")
        run([python, str(examples / "pigeon_data.py")], work, "writing the example's rows")
        facts = json.dumps([version, QUESTION, ANSWER])
        check = INSTALLED
        if requirement.endswith(".whl"):
            check += """
from importlib.util import find_spec
assert find_spec("pyarrow") is None
written = semantic_rails.export(package, question, "answer.parquet")
assert written.preview == answer and Path("answer.parquet").is_file(), written
"""
        run([python, "-c", check, facts], work, "the installed package")
        for program in PROGRAMS:
            run([str(bin_dir / program), "--help"], work, f"{program} --help")
        asked = [str(bin_dir / "semantic-rails"), "query", "--path", "examples/pigeon", "--json"]
        reply = json.loads(run([*asked, "--query-json", json.dumps(QUESTION)], work, "a query"))
        if (reply["verdict"], reply["rows"]) != ("defined", ANSWER):
            raise Fault(f"the command line answered {reply['verdict']} {reply['rows']}")
        run([*pip, "mypy"], work, "installing mypy")
        run([python, "-m", "mypy", "--strict", "-c", TYPED], work, "a caller's type check")
    return (
        f"{requirement}: installed alone, answered {ANSWER} from Python and the command line, typed"
    )


# ---------------------------------------------------------------- the index
def published_files(version: str) -> dict[str, tuple[str, str]]:
    """Each file the index holds of this version: its name, with its sha256 and its address.
    Empty when the index has no such version."""
    request = urllib.request.Request(
        f"https://pypi.org/pypi/{PROJECT}/{version}/json",
        headers={"Accept": "application/json", "User-Agent": "release-checks"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return {}
        raise
    return {row["filename"]: (row["digests"]["sha256"], row["url"]) for row in payload["urls"]}


def fetch_published(dist: Path, version: str) -> str:
    wanted = {f"semantic_rails-{version}-py3-none-any.whl", f"semantic_rails-{version}.tar.gz"}
    published = published_files(version)
    if set(published) - wanted:
        raise Fault(f"the index holds files no release has: {sorted(set(published) - wanted)}")
    dist.mkdir(parents=True, exist_ok=True)
    for name, (digest, url) in sorted(published.items()):
        if not url.startswith("https://files.pythonhosted.org/"):
            raise Fault(f"the index names {url} for {name}")
        with urllib.request.urlopen(url, timeout=60) as response:
            (dist / name).write_bytes(response.read())
        if sha256(dist / name) != digest:
            raise Fault(f"{name} from the index does not have the digest the index gives")
    if not published:
        return f"the index holds no {PROJECT} {version}: every file is built here"
    return f"taken from the index, not built again: {sorted(published)}"


def check_published(dist: Path, version: str, attempts: int, delay: float) -> str:
    """The index's files of this version are the files of `dist`, byte for byte. A file the index
    holds with other bytes, or one `dist` does not hold, is a fault at once; a file not there yet
    is waited for."""
    local = {path.name: sha256(path) for path in release_files(dist, version)}
    waiting = "nothing asked yet"
    for attempt in range(attempts):
        if attempt:
            time.sleep(delay * 2 ** (attempt - 1))
        try:
            published = {name: digest for name, (digest, _) in published_files(version).items()}
        except (OSError, json.JSONDecodeError, KeyError) as error:
            waiting = str(error)
            continue
        differing = sorted(n for n in local if n in published and published[n] != local[n])
        unknown = sorted(set(published) - set(local))
        if differing or unknown:
            raise Fault(
                f"the index holds other bytes for {PROJECT} {version}: differing {differing}, "
                f"not built here {unknown}. A published file is never replaced; release the fix "
                "under a new version."
            )
        if set(published) == set(local):
            return f"the index holds {sorted(local)} with the digests built here"
        waiting = f"the index does not show {sorted(set(local) - set(published))} yet"
    raise Fault(f"{PROJECT} {version} is not on the index after {attempts} tries: {waiting}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("tag").add_argument("--tag", required=True)
    live = commands.add_parser("live")
    live.add_argument("--ref", required=True)
    live.add_argument("--warn", action="store_true")
    notes = commands.add_parser("notes")
    notes.add_argument("--tag", required=True)
    notes.add_argument("--out", type=Path)
    notes.add_argument("--repo", default=DEFAULT_REPO)
    fetch = commands.add_parser("fetch")
    fetch.add_argument("--version", required=True)
    fetch.add_argument("--dist-dir", type=Path, required=True)
    dist = commands.add_parser("dist")
    dist.add_argument("--dist-dir", type=Path, required=True)
    published = commands.add_parser("published")
    published.add_argument("--version", required=True)
    published.add_argument("--dist-dir", type=Path, required=True)
    published.add_argument("--attempts", type=int, default=6)
    published.add_argument("--delay", type=float, default=5.0)
    args = parser.parse_args(argv)
    try:
        if args.command == "tag":
            print(check_tag(args.tag))
        elif args.command == "live":
            print(check_live(args.ref))
        elif args.command == "notes":
            summary = write_release_notes(args.tag, args.out, repo=args.repo)
            if summary:
                print(summary)
        elif args.command == "fetch":
            print(fetch_published(args.dist_dir, args.version))
        elif args.command == "dist":
            version = project_version()
            wheel, sdist = release_files(args.dist_dir, version)
            print(check_wheel(wheel, version))
            print(check_sdist(sdist, version))
            print(check_installed(str(wheel.resolve()), version))
        else:
            if args.version != project_version():
                raise Fault(f"pyproject.toml says {project_version()}, not {args.version}")
            print(check_published(args.dist_dir, args.version, args.attempts, args.delay))
            fresh = ("--no-cache-dir", "--index-url", "https://pypi.org/simple")
            print(check_installed(f"{PROJECT}=={args.version}", args.version, fresh, tries=6))
    except (Fault, OSError) as fault:
        warn = args.command == "live" and args.warn
        kind = "warning title=Not ready to release" if warn else "error title=Release check failed"
        print(f"::{kind}::{str(fault).splitlines()[0]}")
        print(fault, file=sys.stderr)
        return 0 if warn else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
