"""分類器公開 CLI 的離線驗收；不修改原始掃描或將本機證據納入版控。"""

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CHECK = Path(__file__).resolve().parents[2] / '.github/scripts/nuget_applicability/check.py'


def write_json(path, value):
    data = json.dumps(value, ensure_ascii=False, indent=2).encode() + b'\n'
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def run_check(test, directory, index, images, commit, *, pass_expected=False,
              index_hash=None, images_hash=None, omit_images=False):
    index_path = directory / 'index.json'
    images_path = directory / 'images.json'
    output = directory / 'decision.json'
    index_digest = write_json(index_path, index)
    images_digest = write_json(directory / 'omitted.json' if omit_images else images_path, images)
    result = subprocess.run([
        sys.executable, '-I', str(CHECK), '--index', str(index_path),
        '--index-sha256', index_hash or index_digest, '--commit', commit,
        '--images', str(images_path), '--images-sha256', images_hash or images_digest,
        '--output', str(output),
    ], text=True, capture_output=True, timeout=90)
    test.assertTrue(output.is_file(), f'分類器沒有產生判定報告：{result.stderr[:300]}')
    report = json.loads(output.read_text(encoding='utf-8'))
    test.assertIsInstance(report['findings'], list)
    test.assertIsInstance(report['blockers'], list)
    if pass_expected:
        test.assertEqual(result.returncode, 0, report['blockers'][:3])
        test.assertEqual(report['decision'], 'pass')
        test.assertFalse(report['blockers'])
    else:
        test.assertEqual(result.returncode, 1)
        test.assertEqual(report['decision'], 'blocked')
        test.assertTrue(report['blockers'])
    return report


class IncompleteEvidenceTests(unittest.TestCase):
    def test_empty_inventory_cannot_prove_a_clean_scan(self):
        commit = 'a' * 40
        index = {'commit': commit, 'projects': {}, 'hits': [], 'scans': {}}
        with tempfile.TemporaryDirectory() as tmp:
            run_check(self, Path(tmp), index, {'commit': commit, 'images': {}}, commit)

    def check_reason(self, prefix, *, image_commit=None, **options):
        commit = 'b' * 40
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inputs = json.loads(Path(__file__).with_name('m4-inputs.json').read_text(encoding='utf-8'))
            scans = {}
            for name, doc in [('osv-source', {'results': []}), ('osv-nuget', inputs['osv'])]:
                path = root / (name + '.json')
                digest = write_json(path, doc)
                scans[name] = {
                    'json': {'path': str(path), 'sha256': digest, 'bytes': path.stat().st_size},
                    'stderr': {'sha256': hashlib.sha256(b'').hexdigest()},
                    'exit_code': int(name == 'osv-nuget'),
                }
            report = run_check(self, root, {'commit': commit, 'scans': scans},
                               {'commit': image_commit or commit}, commit, **options)
        self.assertTrue(report['blockers'][0].startswith(prefix), report['blockers'])
        if prefix == 'index_sha256':
            self.assertEqual(report['findings'], [])
        else:
            self.assertCountEqual([row['id'] for row in report['findings']],
                                  ['GHSA-jhxf-6qff-p2jg', 'GHSA-mr7c-36pq-2g89'])
            for row in report['findings']:
                self.assertEqual(row['decision'], 'blocked')
                self.assertTrue(row['reason'])

    def test_wrong_image_commit_preserves_verified_findings(self):
        self.check_reason('commit', image_commit='c' * 40)

    def test_index_pin_is_checked_before_trusting_evidence(self):
        self.check_reason('index_sha256', index_hash='0' * 64)

    def test_invalid_image_pin_preserves_verified_findings(self):
        self.check_reason('images_sha256', images_hash='0' * 64)

    def test_missing_image_file_preserves_verified_findings(self):
        self.check_reason('images_sha256', omit_images=True)


def pinned_json(path, digest):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError('原始證據與指定的 SHA-256 不一致')
    return json.loads(data)


def replacement(directory, record, mutate):
    # 僅改動本案例專用的新檔；保留原始檔名，重算索引中該檔的大小及摘要。
    original = Path(record['path'])
    value = pinned_json(original, record['sha256'])
    mutate(value)
    path = directory / original.name
    record.update(path=str(path), sha256=write_json(path, value), bytes=path.stat().st_size)


def evidence_suite(args):
    """直接執行本檔時，使用獨立驗收人員釘選的真實索引與映像，不納入版控。"""
    baseline = pinned_json(args.index, args.index_sha256)
    baseline_images = pinned_json(args.images, args.images_sha256)
    scan = baseline['scans']['osv-nuget']['json']
    raw = pinned_json(Path(scan['path']), scan['sha256'])
    expected = [
        (Path(result['source']['path']).name,
         item['package']['name'] + '/' + item['package']['version'],
         advisory['id'], tuple(sorted(advisory.get('aliases', []))))
        for result in raw['results'] for item in result['packages']
        for advisory in item.get('vulnerabilities', [])
    ]

    class EvidenceTests(unittest.TestCase):
        @classmethod
        def setUpClass(cls):
            # 先驗證完整輸入成功，不能以分類器故障或不相關的缺件充當反例通過。
            test = cls()
            test.assertTrue(expected, '應使用含既有參考組件命中的基線')
            with tempfile.TemporaryDirectory() as tmp:
                report = run_check(test, Path(tmp), baseline, baseline_images,
                                   args.commit, pass_expected=True)
            test.assertCountEqual(expected, [
                (Path(row['source']).name, row['library'], row['id'], tuple(sorted(row['aliases'])))
                for row in report['findings']
            ])
            for row in report['findings']:
                test.assertEqual(row['type'], 'referenceassembly')
                for field in ('target', 'fixed', 'decision'):
                    test.assertTrue(row[field], field)

        def setUp(self):
            tmp = tempfile.TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            self.root = Path(tmp.name)
            self.index = deepcopy(baseline)
            self.images = deepcopy(baseline_images)
            self.hit = self.index['hits'][0]
            self.project = self.index['projects'][self.hit['project']]

        def blocked(self, **pins):
            return run_check(self, self.root, self.index, self.images, args.commit, **pins)

        def change_target(self, mutate):
            def edit(doc):
                mutate(doc['targets'][doc['runtimeTarget']['name']])
            replacement(self.root, self.project['deps'], edit)
            self.project['build_deps'] = self.project['deps'].copy()
            report = self.blocked()
            self.assertTrue(report['blockers'][0].startswith('coverage:'), report['blockers'])

        def test_missing_unflagged_target(self):
            self.change_target(lambda selected: selected.pop('xunit.assert/2.9.3'))

        def test_extra_unmapped_target(self):
            self.change_target(lambda selected: selected.update({'Extra/1.0.0': {}}))

        def test_collector_from_another_revision(self):
            self.index['tools']['scan.py']['sha256'] = '0' * 64
            self.assertTrue(self.blocked()['blockers'][0].startswith('toolchain:'))

        def test_policy_from_another_revision(self):
            key = '.github/scripts/nuget_applicability/advisories.json'
            self.index['tracked'][key]['sha256'] = '0' * 64
            self.assertTrue(self.blocked()['blockers'][0].startswith('toolchain:'))

        def assert_retained(self, report):
            self.assertCountEqual(expected, [
                (Path(row['source']).name, row['library'], row['id'], tuple(sorted(row['aliases'])))
                for row in report['findings']
            ])
            for row in report['findings']:
                self.assertEqual(row['decision'], 'blocked')
                self.assertTrue(row['reason'])

        def test_missing_implementation_retains_every_finding(self):
            del self.index['components'][self.hit['library'].split('/')[0]]
            self.assert_retained(self.blocked())

        def test_missing_image_retains_every_finding(self):
            self.assert_retained(self.blocked(omit_images=True))

        def test_alias_order_does_not_affect_decision(self):
            aliases = next(hit['aliases'] for hit in self.index['hits'] if len(hit['aliases']) > 1)
            aliases.reverse()
            run_check(self, self.root, self.index, self.images, args.commit, pass_expected=True)

        def test_duplicate_alias_is_not_ignored(self):
            aliases = self.hit['aliases']
            aliases.append(aliases[0])
            self.assert_retained(self.blocked())

        def test_unknown_advisory_replacing_a_known_one(self):
            self.hit['id'] = 'GHSA-2222-2222-2222'
            self.blocked()

        def test_extra_package_finding_in_raw_scan(self):
            def add_finding(data):
                item = next(item for result in data['results'] for item in result['packages']
                            if item['package']['name'] == 'xunit.assert')
                item['vulnerabilities'] = [{'id': 'GHSA-3333-3333-3333', 'aliases': []}]
            replacement(self.root, self.index['scans']['osv-nuget']['json'], add_finding)
            self.blocked()

        def test_restore_graph_contains_same_name_package(self):
            name = self.hit['library'].split('/')[0].lower() + '/10.0.0'

            def add_package(data):
                data['libraries'][name] = {'type': 'package'}
                data['targets']['net10.0'][name] = {'type': 'package'}
            replacement(self.root, self.project['assets'], add_package)
            self.blocked()

        def test_reference_is_no_longer_compile_only(self):
            def change_target(data):
                data['targets'][self.hit['target']][self.hit['library']]['compileOnly'] = False
            replacement(self.root, self.project['deps'], change_target)
            self.project['build_deps'] = self.project['deps'].copy()
            self.blocked()

        def test_worker_runtime_is_unpatched(self):
            self.images['images']['worker']['frameworks']['Microsoft.AspNetCore.App'] = '10.0.0'
            self.blocked()

        def test_unpatched_implementation_product_version(self):
            self.index['components']['System.Text.Json']['ProductVersion'] = '10.0.0'
            self.blocked()

        def test_missing_api_image(self):
            del self.images['images']['api']
            self.blocked()

        def test_mismatched_index_pin(self):
            self.blocked(index_hash='0' * 64)

        def test_mismatched_image_pin(self):
            self.assert_retained(self.blocked(images_hash='0' * 64))

        def test_truncated_findings(self):
            self.index['hits'].pop()
            self.blocked()

        def test_scanner_error_is_not_a_finding(self):
            self.index['scans']['osv-nuget']['exit_code'] = 2
            self.blocked()

        def test_failed_source_scan(self):
            self.index['scans']['osv-source']['exit_code'] = 1
            self.blocked()

    return unittest.defaultTestLoader.loadTestsFromTestCase(EvidenceTests)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='用已核准的完整證據執行正向對照及獨立反例')
    parser.add_argument('--index', type=Path, required=True)
    parser.add_argument('--index-sha256', required=True)
    parser.add_argument('--images', type=Path, required=True)
    parser.add_argument('--images-sha256', required=True)
    parser.add_argument('--commit', required=True)
    outcome = unittest.TextTestRunner(verbosity=2).run(evidence_suite(parser.parse_args()))
    sys.exit(0 if outcome.wasSuccessful() else 1)
