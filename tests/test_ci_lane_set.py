"""Lane-set evidence is never inferred from an unadopted or unreadable pipeline."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import collect_ci_lane_set as lane
import reconcile_repo_panes as panes
from flightdeck import sync as S

PIPELINE = '''steps:
  - command: bun scripts/ci-heavy-selection.mjs --decide-lane-set
'''
SELECTOR = '''export const laneSetKey = 'app:lane-set';
// Ordinary main is selected; explicit full opt-in needs ci:full or [full-ci].
const full = env.APP_FULL_CI === '1' || labels.includes('ci:full');
return full ? 'full' : 'selected';
'''


class LaneSet(unittest.TestCase):
    def test_config_and_selector_must_prove_adoption(self):
        self.assertEqual(lane.pipeline_policy('steps: command: bun test', {}), (False, False))
        self.assertEqual(lane.pipeline_policy(PIPELINE, {}), (False, False))
        self.assertEqual(lane.pipeline_policy(PIPELINE, {'scripts/ci-heavy-selection.mjs': SELECTOR}), (True, True))
        self.assertEqual(lane.pipeline_policy(PIPELINE, {'scripts/ci-heavy-selection.mjs':
            SELECTOR.replace('Ordinary main is selected;', 'Main behavior is not documented;')}), (True, False))

    def test_metadata_only_for_adopted_config_and_only_known_values(self):
        for metadata, expected in [('full', 'full'), ('selected', 'selected'), ('other', 'selected'), (None, 'selected')]:
            self.assertEqual(lane.derive(True, True, metadata), expected)
        self.assertEqual(lane.derive(True, False, None), 'unknown')
        self.assertEqual(lane.derive(False, True, 'full'), 'unknown')

    def test_metadata_belongs_to_latest_passed_main_for_this_repo(self):
        listing = [{'number': 8}]
        detail = {'state': 'passed', 'branch': 'main',
                  'pipeline': {'repository': 'https://github.com/example/app.git'},
                  'meta_data': {'app:lane-set': 'full'}}
        def response(argv, **kwargs):
            payload = listing if 'per_page=1' in argv[-1] else detail
            return subprocess.CompletedProcess(argv, 0, json.dumps(payload), '')
        with patch.object(lane.shutil, 'which', return_value='bk'), patch.object(lane.subprocess, 'run', side_effect=response):
            self.assertEqual(lane.passed_metadata('example/app'), 'full')
            detail['pipeline']['repository'] = 'https://github.com/example/other.git'
            self.assertIsNone(lane.passed_metadata('example/app'))

    def test_unreadable_pipeline_is_unknown(self):
        with patch.object(lane.GitHub, 'get', side_effect=RuntimeError('unreadable')):
            self.assertIsNone(lane.source(lane.GitHub(), 'example/app', '.buildkite/pipeline.yml', 'main'))

    def test_tracked_repos_only_and_missing_config_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            (cache / 'repo-evidence.json').write_text(json.dumps({'owner': 'example', 'repos': [
                {'repo': 'example/app', 'default_branch': 'main'},
                {'repo': 'example/other', 'default_branch': 'main'}]}))
            def source(client, repo, path, branch):
                return {'example/app': {'.buildkite/pipeline.yml': PIPELINE,
                                        'scripts/ci-heavy-selection.mjs': SELECTOR}}.get(repo, {}).get(path)
            with patch.object(lane, 'source', side_effect=source), patch.object(lane, 'passed_metadata', return_value=None):
                result = lane.collect(cache)
            self.assertEqual(result['repos'], {'example/app': 'selected', 'example/other': 'unknown'})
            self.assertNotIn('example/untracked', result['repos'])
            cfg = S.deep_merge(S.DEFAULTS, {'owner': 'example', 'cache_dir': str(cache)})
            self.assertIn('- CI: selected', panes.current_facts({'repo': 'example/app', 'open_prs': []}, cfg))
            self.assertIn('- CI: unknown', panes.current_facts({'repo': 'example/other', 'open_prs': []}, cfg))
            self.assertIn('- CI: unknown', panes.current_facts({'repo': 'example/app', 'error': 'unavailable'}, cfg))


if __name__ == '__main__':
    unittest.main()
