"""M4 公開欄位的縮小樣本，僅記錄輸入關係，不代替完整掃描或適用性判定。"""

import json
from pathlib import Path
import unittest


class InputContractTests(unittest.TestCase):
    def setUp(self):
        sample = Path(__file__).with_name('m4-inputs.json')
        inputs = json.loads(sample.read_text(encoding='utf-8'))
        # 樣本來源：48d0ff8 的整合測試，僅保留公開欄位並以通用檔名取代專案名稱。
        self.result, = inputs['osv']['results']
        source = Path(self.result['source']['path']).name
        self.deps = inputs[source]
        self.target = self.deps['targets'][self.deps['runtimeTarget']['name']]
        self.assets = inputs['project.assets.json']

    def test_osv_nuget_entry_can_be_a_compile_only_reference(self):
        entry, = [item for item in self.result['packages']
                  if item['package']['name'] == 'System.Text.Json']
        identity = entry['package']
        self.assertEqual(identity['ecosystem'], 'NuGet')
        self.assertEqual(identity['version'], '10.0.0.0')
        key = f"{identity['name']}/{identity['version']}"
        self.assertEqual(self.deps['libraries'][key]['type'], 'referenceassembly')
        self.assertIs(self.target[key]['compileOnly'], True)
        self.assertIn('System.Text.Json.dll', self.target[key]['compile'])
        self.assertNotIn('runtime', self.target[key])
        for table in (self.assets['libraries'], self.assets['targets']['net10.0']):
            self.assertNotIn('system.text.json', [k.split('/')[0].casefold() for k in table])

    def test_package_identity_and_runtime_asset_agree_across_restore_and_build(self):
        entry, = [item for item in self.result['packages']
                  if item['package']['name'] == 'xunit.assert']
        package = entry['package']
        self.assertEqual(package['ecosystem'], 'NuGet')
        self.assertEqual(package['version'], '2.9.3')
        key = f"{package['name']}/{package['version']}"
        built = self.deps['libraries'][key]
        restored = self.assets['libraries'][key]
        self.assertEqual(built['type'], 'package')
        self.assertEqual(restored['type'], 'package')
        self.assertEqual(built['sha512'], 'sha512-' + restored['sha512'])
        selected = self.assets['targets']['net10.0'][key]
        self.assertEqual(selected['type'], 'package')
        dll = 'lib/net6.0/xunit.assert.dll'
        self.assertIn(dll, selected['runtime'])
        self.assertEqual(self.target[key]['runtime'][dll]['assemblyVersion'], '2.9.3.0')
        self.assertNotIn('compileOnly', self.target[key])

    def test_one_reference_retains_distinct_advisories_and_aliases(self):
        entry, = [item for item in self.result['packages']
                  if item['package']['name'] == 'System.Text.Json']
        # 使用串列比對而非集合，避免重複公告或別名遭到靜默合併。
        self.assertCountEqual(
            [(v['id'], v['aliases']) for v in entry['vulnerabilities']],
            [('GHSA-jhxf-6qff-p2jg', ['CVE-2026-128145']),
             ('GHSA-mr7c-36pq-2g89', ['CVE-2026-136570'])],
        )
        for advisory in entry['vulnerabilities']:
            group, = [g for g in entry['groups'] if advisory['id'] in g['ids']]
            self.assertCountEqual(group['aliases'], [advisory['id'], *advisory['aliases']])
