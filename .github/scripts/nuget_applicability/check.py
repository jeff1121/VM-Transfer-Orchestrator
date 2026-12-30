"""離線比對受信任的本機證據；索引及映像摘要須由獨立驗收者從外部釘選。"""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET


FRAMEWORKS = {'Microsoft.NETCore.App', 'Microsoft.AspNetCore.App'}
SCANS = {'osv-source', 'osv-nuget'}
EVIDENCE_ERRORS = (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError, ET.ParseError)
LOCKS = {'frontend/package-lock.json', 'templates/Frontend-Templete/package-lock.json'}


class Blocked(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise Blocked(reason)


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), 'integrity: JSON 欄位重複')
    return obj


def read(path):
    return json.loads(Path(path).read_bytes(), object_pairs_hook=unique)


def pinned_json(path, expected, code, size=None):
    # 僅解析剛才驗證過的同一份位元組，不在摘要比對後重開檔案。
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), f'{code}: 缺少一般檔案')
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() == expected and (size is None or size == len(data)),
            f'{code}: 摘要或檔案大小不符')
    return json.loads(data, object_pairs_hook=unique)


def digest(path):
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), 'integrity: 證據不是一般檔案')
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verify_files(node):
    # 含掃描器、資料庫、Git 快照、還原圖、DLL 與測試主機記錄。絕不執行索引中的命令。
    if isinstance(node, dict):
        if 'sha256' in node or 'bytes' in node or ('path' in node and 'deps' not in node):
            path = Path(node['path'])
            require(path.stat().st_size == node['bytes'] and digest(path) == node['sha256'],
                    'integrity: 證據長度或 SHA-256 不符')
        for value in node.values():
            verify_files(value)
    elif isinstance(node, list):
        for value in node:
            verify_files(value)


def patch(version, code):
    require(isinstance(version, str) and re.fullmatch(r'10\.0\.(0|[1-9][0-9]*)', version),
            f'{code}: 不是可比較的 .NET 10 正式版本')
    return int(version.split('.')[-1])


def check_images(images):
    require(isinstance(images, dict) and set(images) == {'api', 'worker'}, 'images: 必須提供兩個映像')
    for image in images.values():
        require(isinstance(image, dict) and re.fullmatch(r'sha256:[a-f0-9]{64}', image.get('id', ''))
                and set(image.get('frameworks', {})) == FRAMEWORKS, 'images: 缺少映像摘要或框架')
        for version in image['frameworks'].values():
            patch(version, 'images')
    require(images['api']['id'] != images['worker']['id'], 'images: 映像識別重複')


def raw_results(index, report):
    # 先逐筆保留原始公告，再做適用性判斷。不可只相信索引的 hits 或掃描退出碼。
    tables, documents = {}, {}
    for name in sorted(SCANS):
        record = index['scans'][name]['json']
        require(type(record['bytes']) is int, 'integrity: 缺少掃描長度')
        documents[name] = pinned_json(record['path'], record['sha256'], 'integrity', record['bytes'])
    for name in sorted(SCANS):
        scan = index['scans'][name]
        tables[name] = {}
        report['scans'][name] = {'exit_code': scan['exit_code'], 'sha256': scan['json']['sha256'],
                                 'stderr_sha256': scan['stderr']['sha256']}
        for result in documents[name]['results']:
            source = result['source']['path']
            require(source.startswith('/src/') and source not in tables[name], 'raw_scan: 來源不明或重複')
            tables[name][source] = result['packages']
            for item in result['packages']:
                package = item['package']
                for alert in item.get('vulnerabilities', []):
                    report['findings'].append({
                        'scan': name, 'source': source[5:], 'id': alert['id'],
                        'aliases': sorted(alert.get('aliases', [])), 'ecosystem': package['ecosystem'],
                        'library': package['name'] + '/' + package['version'], 'decision': 'blocked',
                    })
    return tables


def check_scan(index, name, table, report):
    scan = index['scans'][name]
    cap, meta = (read(scan[key]['path']) for key in ('evidence', 'meta'))
    log = Path(scan['log']['path']).read_bytes()
    count = sum(f['scan'] == name for f in report['findings'])
    code = scan['exit_code']
    require(type(code) is int and code == meta['exit_code'] == cap['exit_code'] == int(count > 0)
            and cap['timed_out'] is False and cap['git_head'] == index['commit']
            and cap['log_sha256'] == scan['log']['sha256'] and count == scan['alerts'],
            'raw_scan: 掃描失敗、證據版本、退出碼或命中數不符')
    argv = meta['argv']
    require('--read-only' in argv and '--network' in argv and argv[argv.index('--network') + 1] == 'none'
            and argv[-9:] == [index['scanner_image'], 'scan', 'source', '--offline', '-r',
                              '--format', 'json', '--all-packages', '.'], 'raw_scan: 非完整離線掃描')
    for key in ('json', 'stderr'):
        require(all(scan[key][k] == meta[key][k] for k in ('sha256', 'bytes'))
                and Path(scan[key]['path']).read_bytes() in log, 'raw_scan: 採集原文與摘要不符')
    stderr = Path(scan['stderr']['path']).read_text(encoding='utf-8')
    require('End status:' in stderr and 'Loaded NuGet local db' in stderr
            and not re.search(r'(?i)\b(error|failed|fatal|panic)\b', stderr), 'raw_scan: 掃描未完成或診斷異常')
    counts = {path: len(packages) for path, packages in table.items()}
    require(counts and counts == scan['result_counts'], 'raw_scan: 解析筆數不符')
    parsed = re.findall(r'^Scanned (/src/.+) file and found (\d+) packages?$', stderr, re.M)
    require(Counter((p, int(n)) for p, n in parsed if int(n)) == Counter(counts.items()),
            'coverage: 掃描器紀錄與實際套件筆數不符')
    report['scans'][name]['packages'] = counts
    report['scans'][name]['alerts'] = count
    for packages in table.values():
        for item in packages:
            aliases = {v['id']: sorted([v['id'], *v.get('aliases', [])]) for v in item.get('vulnerabilities', [])}
            groups = item.get('groups', [])
            require(len(groups) == len(aliases) and all(len(g['ids']) == 1 for g in groups)
                    and {g['ids'][0]: sorted(g['aliases']) for g in groups} == aliases,
                    'advisory: 公告群組與別名不符')
    if name == 'osv-source':
        require(code == 0 and 'Loaded npm local db' in stderr and all(table.get('/src/' + f) for f in LOCKS),
                'raw_scan: 追蹤檔命中或鎖檔未完整解析')
    return stderr


def check_projects(index, table, stderr, report):
    projects = index['projects']
    require(set(projects) == {f for f in index['tracked'] if f.endswith('.csproj')}
            and set(table) == {'/src/' + Path(p).stem + '.deps.json' for p in projects}
            and len(table) == len(projects), 'coverage: 專案與掃描來源不完整')
    counts, identities, restored, deps = Counter(), set(), set(), {}
    floating = []
    for project, files in projects.items():
        filename = Path(project).stem + '.deps.json'
        doc = read(files['deps']['path'])
        assets = read(files['assets']['path'])
        target = doc['runtimeTarget']['name']
        libs = doc['libraries']
        require(set(doc['targets']) == {target} and set(doc['targets'][target]) == set(libs),
                'coverage: 建置產物必須為單一目標，且組件與目標鍵集合須相等')
        deps[filename] = (project, target, libs, doc['targets'][target])
        require(files['csproj']['sha256'] == index['tracked'][project]['sha256']
                and files['deps']['sha256'] == files['build_deps']['sha256']
                and Path(files['build_deps']['path']).name == filename
                and target == files['target'] and len(libs) == files['library_count']
                and set(assets['targets']) == {'net10.0'}, 'coverage: 來源、還原或建置證據不一致')
        keys = []
        for item in table['/src/' + filename]:
            pkg = item['package']
            require(pkg['ecosystem'] == 'NuGet', 'coverage: 未知相依生態系')
            keys.append(pkg['name'] + '/' + pkg['version'])
        require(Counter(keys) == Counter(libs.keys()), 'coverage: 套件遺漏或重複')
        for key, lib in libs.items():
            kind = lib['type']
            require(kind in ('package', 'project', 'referenceassembly'), 'coverage: 未知組件類別')
            counts[kind] += 1
            identities.add((key, kind))
            if kind == 'package':
                entry = assets['libraries'][key]
                require(entry['type'] == assets['targets']['net10.0'][key]['type'] == 'package'
                        and lib['sha512'] == 'sha512-' + entry['sha512'], 'restore: 套件還原圖與建置不符')
        for entries in (assets['libraries'], assets['targets']['net10.0']):
            restored.update(k.split('/')[0].casefold() for k, v in entries.items() if v['type'] == 'package')
        for ref in ET.parse(files['csproj']['path']).iter('PackageReference'):
            requested = ref.get('Version', '')
            if '*' not in requested:
                continue
            name = ref.attrib['Include']
            matches = [k for k in assets['libraries'] if k.split('/')[0].casefold() == name.casefold()]
            require(len(matches) == 1 and libs[matches[0]]['type'] == 'package', 'restore: 無法唯一解析浮動版本')
            resolved = matches[0].split('/')[1]
            require(requested.endswith('.*') and resolved.startswith(requested[:-1])
                    and re.fullmatch(r'\d+\.\d+\.\d+', resolved), 'restore: 浮動版本與要求不符')
            floating.append(dict(project=project, name=name, requested=requested, resolved=resolved,
                                 target='net10.0', library=matches[0]))
    filtered = re.findall(r'Package "([^"]+)" has non-concrete version "([^"]+)" in "src/([^"]+)"', stderr)
    scan = index['scans']['osv-source']
    require(Counter(filtered) == Counter((r['name'], r['requested'], r['project']) for r in floating)
            and len(floating) == scan['filtered'] and scan['csproj_scanned'] == len(projects)
            and sorted(floating, key=str_key) == sorted(index['floating'], key=str_key), 'restore: 被排除項目未完整驗證')
    unique_counts = Counter(kind for _, kind in identities)
    require(counts == index['library_counts'] and unique_counts == index['unique_counts'], 'coverage: 組件統計不符')
    report.update(library_counts=counts, unique_counts=unique_counts, floating=floating, filtered=len(filtered))
    return deps, restored


def str_key(obj):
    return json.dumps(obj, sort_keys=True)


def implementation(index, name, framework, trace):
    component = index['components'][name]
    path = Path(component['path'])
    fx = index['frameworks'][framework]
    version = fx['version']
    selected = set(re.findall(r'^Chose FX version \[([^\]]*/' + re.escape(framework) + r'/[^\]]+)\]', trace, re.M))
    tpa, = re.findall(r'^Property TRUSTED_PLATFORM_ASSEMBLIES = (.+)$', trace, re.M)
    require(selected == {fx['path']} and path.parent == Path(fx['path'])
            and path.parent.name == version and path.parent.parent.name == framework == component['framework']
            and path.name == name + '.dll' and [p for p in tpa.split(':') if Path(p).name == path.name] == [str(path)],
            'runtime: 測試主機解析位置不一致')
    data = path.read_bytes()
    for field in ('ProductVersion', 'FileVersion'):
        marker = (field + '\0').encode('utf-16le')
        offset = data.index(marker) + len(marker)
        value = data[offset:offset+256].decode('utf-16le', errors='replace').lstrip('\0').split('\0')[0]
        require(value == component[field], 'runtime: 實作 DLL 版本不符')
    require(component['ProductVersion'].split('+')[0] == version, 'runtime: 框架與產品版不同')
    return dict(framework=framework, version=version, product_version=component['ProductVersion'],
                resolved=f'{framework}/{version}/{path.name}', sha256=component['sha256'], loaded=None)


def check_toolchain(index):
    collectors = {'collect.py', 'runtime.py', 'scan.py'}
    require(set(index.get('tools', {})) == collectors, 'toolchain: 採證工具清單不符')
    for name in sorted(collectors | {'check.py', 'advisories.json'}):
        record = index['tracked'].get('.github/scripts/nuget_applicability/' + name)
        local = Path(__file__).with_name(name)
        require(record and local.is_file() and digest(local) == record['sha256'],
                f'toolchain: {name} 未列入同版快照或與本機不符')
        if name in collectors:
            require(index['tools'][name]['sha256'] == record['sha256'], f'toolchain: {name} 採證版本不符')


def check_hits(index, deps, report):
    # 只有在所有原始命中與產物、索引三方一致時，才能開始逐筆判定。
    hits = []
    for row in report['findings']:
        key = row['library']
        project, target, libs, selected = deps[row['source']]
        kind = libs[key]['type']
        ref = selected[key]
        row.update(project=project, target=target, type=kind, compileOnly=ref.get('compileOnly', False))
        hits.append(dict(project=project, file=row['source'], target=target, library=key, type=kind,
                         compileOnly=row['compileOnly'], id=row['id'], aliases=row['aliases']))
    indexed = [dict(item, aliases=sorted(item['aliases'])) for item in index['hits']]
    require(sorted(hits, key=str_key) == sorted(indexed, key=str_key), 'coverage: 命中索引與原始掃描不符')


def classify(index, images, policy, deps, restored, report):
    rules = {(r['library'], r['id']): r for r in policy['reviewed']}
    require(rules and len(rules) == len(policy['reviewed']), 'advisory: 對照表缺漏或重複')
    trace = Path(index['testhost_trace']['path']).read_text(encoding='utf-8')
    require(re.search(r'^Launch host: .*IntegrationTests/.*/testhost\.dll', trace, re.M), 'runtime: 測試主機不符')
    for row in report['findings']:
        key = row['library']
        name = key.split('/')[0]
        project, target, libs, selected = deps[row['source']]
        kind, ref = libs[key]['type'], selected[key]
        try:
            rule = rules.pop((key, row['id']), None)
            require(rule and project == policy['project'] and target == policy['target']
                    and row['aliases'] == sorted(rule['aliases']), 'advisory: 新增、重複或未核准公告')
            row.update(url=rule['url'], fixed=rule['fixed'])
            require(kind == 'referenceassembly' and ref == {'compileOnly': True, 'compile': {name+'.dll': {}}}
                    and row['compileOnly'] is True and name.casefold() not in restored,
                    'reference: 非純編譯參考或還原圖存在同名套件')
            row['implementation'] = implementation(index, name, rule['framework'], trace)
            threshold = patch(rule['fixed'], 'advisory')
            require(patch(row['implementation']['version'], 'runtime') >= threshold, 'runtime: 產品版本未達門檻')
            require(all(patch(v, 'images') >= threshold for im in images.values() for v in im['frameworks'].values()),
                    'images: 映像框架版本未達門檻')
            row.update(decision='not_applicable', reason='純編譯參考，無同名套件；解析的實作及兩映像版本均已達修補門檻')
        except Blocked as exc:
            row['reason'] = str(exc)
        except EVIDENCE_ERRORS as exc:
            row['reason'] = f'runtime: 缺少或無法解析對應實作證據（{type(exc).__name__}）'
        if row['decision'] == 'blocked':
            report['blockers'].append(f"{row['id']}: {row['reason']}")
    require(not rules, 'advisory: 既有命中缺漏，需核對掃描涵蓋範圍')


def check(args, report):
    index = pinned_json(args.index, args.index_sha256, 'index_sha256')
    require(re.fullmatch('[0-9a-f]{40}', args.commit) and args.commit == index.get('commit'),
            'commit: 索引提交不符')
    report.update(commit=args.commit, index_sha256=args.index_sha256)
    require(set(index.get('scans', {})) == SCANS, 'coverage: 缺少完整掃描')
    tables = raw_results(index, report)

    # 映像缺件不應抹去已驗證的兩份掃描原文中任何一筆命中。
    measurements = pinned_json(args.images, args.images_sha256, 'images_sha256')
    require(args.commit == measurements.get('commit'), 'commit: 映像提交不符')
    images = measurements.get('images')
    check_images(images)
    policy_file = Path(__file__).with_name('advisories.json')
    report.update(images=images, images_sha256=args.images_sha256,
                  policy_sha256=digest(policy_file), scanner_image=index['scanner_image'],
                  databases={k: v['sha256'] for k, v in index['db'].items()})
    require({'npm', 'NuGet'} <= set(index['db'])
            and re.fullmatch(r'ghcr.io/google/osv-scanner-action@sha256:[0-9a-f]{64}', index['scanner_image']),
            'coverage: 缺少工具或資料庫')
    check_toolchain(index)
    verify_files(index)
    db_log = Path(index['db_verification']['path']).read_text(encoding='utf-8')
    version_log = Path(index['scanner_version']['path']).read_text(encoding='utf-8')
    require(index['scanner_image'] in version_log and all(h in db_log for h in report['databases'].values()),
            'integrity: 工具或資料庫與採集日誌不符')
    require(LOCKS <= index['tracked'].keys() and index['tools'] and set(index['frameworks']) == FRAMEWORKS,
            'coverage: 建置清單、框架或採集工具不完整')
    report['tools'] = {name: f['sha256'] for name, f in index['tools'].items()}
    report['tracked_files'] = len(index['tracked'])
    stderr = check_scan(index, 'osv-source', tables['osv-source'], report)
    check_scan(index, 'osv-nuget', tables['osv-nuget'], report)
    deps, restored = check_projects(index, tables['osv-nuget'], stderr, report)
    check_hits(index, deps, report)
    classify(index, images, read(policy_file), deps, restored, report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('index', 'index-sha256', 'commit', 'images', 'images-sha256', 'output'):
        parser.add_argument('--' + flag, required=True)
    args = parser.parse_args()
    report = dict(decision='blocked', findings=[], blockers=[], scans={},
                  limits=['不支援離線 Git 提交比對', '解析不證明實際載入', '不判定正式環境'])
    try:
        check(args, report)
    except Blocked as exc:
        report['blockers'].append(str(exc))
    except EVIDENCE_ERRORS as exc:
        report['blockers'].append(f'integrity: 證據缺失或格式不符（{type(exc).__name__}）')
    if not report['blockers']:
        report['decision'] = 'pass'
    else:
        # 全案阻塞時不得讓局部成功被誤讀為已放行，保留各自的失敗原因。
        for row in report['findings']:
            if row['decision'] != 'blocked' or not row.get('reason'):
                row.update(decision='blocked', reason='全案未通過：' + report['blockers'][0])
    # 只建立新報告；不覆寫輸入或先前報告。
    with Path(args.output).open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write('\n')
    print(report['decision'], '命中', len(report['findings']), '阻塞', len(report['blockers']))
    return int(bool(report['blockers']))


if __name__ == '__main__':
    raise SystemExit(main())
