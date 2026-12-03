#!/usr/bin/env python3
"""Collect CI lane-set for repos in repository evidence, without a keep list.

An adopted pipeline references a selector that writes lane-set and defines selected
and explicit full opt-in. The latest passed main Buildkite build's readable lane-set
wins. Otherwise ordinary main is selected only when documented by that selector.
Unreadable or unadopted pipelines remain unknown.
"""
import argparse
import base64
import datetime
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.collect_repo_evidence import GitHub
from flightdeck import sync as S


def pipeline_policy(pipeline, scripts):
    """Return (adopted, documented_selected_main)."""
    refs = set(re.findall(r'(?<![\w/])((?:scripts|\.buildkite)/[\w./-]+\.(?:mjs|js|sh|py))\b', pipeline))
    text = pipeline + '\n' + '\n'.join(scripts.get(ref, '') for ref in refs)
    adopted = bool(refs & scripts.keys()) and bool(re.search(r'[\w-]+:lane-set', text)) and bool(
        re.search(r'ci:full|\[full-ci\]|\b[A-Z_]+_FULL_CI\b', text)) and bool(
        re.search(r"['\"]selected['\"]", text)) and bool(re.search(r"['\"]full['\"]", text))
    main_selected = adopted and bool(re.search(r'ordinary main[^\n]*selected', text, re.I)) and bool(
        re.search(r"return\s+[^\n]*\?\s*['\"]full['\"]\s*:\s*['\"]selected['\"]", text))
    return adopted, main_selected


def derive(adopted, main_selected, metadata):
    if not adopted:
        return 'unknown'
    if metadata in ('selected', 'full'):
        return metadata
    return 'selected' if main_selected else 'unknown'


def source(client, repo, path, branch):
    """Read a default-branch source file with the existing read-only GitHub client."""
    try:
        row = client.get(f'/repos/{quote(repo, safe="/")}/contents/{quote(path, safe="/")}?ref={quote(branch, safe="")}')
        return base64.b64decode(row['content'], validate=True).decode('utf-8') if row.get('encoding') == 'base64' else None
    except Exception:
        return None


def passed_metadata(repo):
    """Read Buildkite only if its installed client can resolve this repository."""
    if not shutil.which('bk'):
        return None
    try:
        slug = quote(repo.rsplit('/', 1)[-1].lower(), safe='')
        rows = subprocess.run(['bk', 'api', '--no-input', f'/pipelines/{slug}/builds?branch=main&state=passed&per_page=1'],
                              capture_output=True, text=True, timeout=12, check=True)
        builds = json.loads(rows.stdout)
        if not isinstance(builds, list) or not builds:
            return None
        detail = subprocess.run(['bk', 'api', '--no-input', f'/pipelines/{slug}/builds/{int(builds[0]["number"])}'],
                                capture_output=True, text=True, timeout=12, check=True)
        build = json.loads(detail.stdout)
        repository = (build.get('pipeline') or {}).get('repository', '').removesuffix('.git').rstrip('/')
        if repository.casefold() != f'https://github.com/{repo}'.casefold() or build.get('state') != 'passed' or build.get('branch') != 'main':
            return None
        return (build.get('meta_data') or {}).get(f'{repo.rsplit("/", 1)[-1]}:lane-set')
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None


def collect(cache):
    snapshot = S.read_json(cache / 'repo-evidence.json', {}) or {}
    if not isinstance(snapshot, dict):
        snapshot = {}
    owner = snapshot.get('owner', '')
    result = {}
    if isinstance(owner, str) and isinstance(snapshot.get('repos'), list):
        client = GitHub(cache_dir=cache / 'gh-conditional')
        for row in snapshot['repos']:
            if not isinstance(row, dict):
                continue
            repo = row.get('repo', '')
            if not isinstance(repo, str) or not re.fullmatch(re.escape(owner) + r'/[A-Za-z0-9][A-Za-z0-9._-]*', repo, re.I) or not owner:
                continue
            branch = row.get('default_branch') or 'main'
            pipeline = source(client, repo, '.buildkite/pipeline.yml', branch)
            scripts = {}
            if pipeline:
                references = re.findall(r'(?<![\w/])((?:scripts|\.buildkite)/[\w./-]+\.(?:mjs|js|sh|py))\b', pipeline)
                relevant = [line for line in pipeline.splitlines() if re.search(r'lane-set|--plan|selector|selection|FULL_CI|ci:full|full-ci', line, re.I)]
                paths = [ref for ref in dict.fromkeys(references) if any(ref in line for line in relevant)]
                for path in paths[:8]:
                    scripts[path] = source(client, repo, path, branch) or ''
            adopted, selected_main = pipeline_policy(pipeline or '', scripts)
            result[repo] = derive(adopted, selected_main and branch == 'main', passed_metadata(repo) if adopted else None)
    evidence = {'collected_at': S.iso_z(datetime.datetime.now(datetime.timezone.utc)), 'repos': result}
    S.write_json(cache / 'ci-lane-set.json', evidence)
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', type=Path, default=None)
    args = parser.parse_args()
    cfg = S.load_config()
    if args.cache is None and not cfg['owner']:
        print('collect_ci_lane_set: owner not set, skipping')
        return
    cache = args.cache or S.cache_path(cfg, '')
    evidence = collect(cache)
    print('collect_ci_lane_set: ' + json.dumps(evidence['repos'], sort_keys=True))


if __name__ == '__main__':
    main()
