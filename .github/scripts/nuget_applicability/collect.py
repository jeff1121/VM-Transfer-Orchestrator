"""從本機原始記錄重建相依索引（Python 3.11+）；不執行記錄中的任何命令。"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

# -I 不搜尋工作目錄；僅引入與本工具同版的模組。
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from runtime import evidence, require, save, testhost


def unique_object(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), 'JSON 含重複鍵')
    return obj


def read(path):
    return json.loads(path.read_bytes(), object_pairs_hook=unique_object)


def tracked_files(args):
    def git(*cmd):
        return subprocess.check_output(['git', '--no-replace-objects', '-C', str(args.repo), *cmd], timeout=60)

    require(re.fullmatch(r'[0-9a-f]{40}', args.commit), '需要完整提交 SHA')
    require(git('rev-parse', 'HEAD').decode().strip() == args.commit, '建置副本 HEAD 不符')
    records = {}
    for row in git('ls-tree', '-r', '-z', args.commit).split(b'\0'):
        if not row:
            continue
        header, name = row.split(b'\t', 1)
        mode, kind, digest = header.split()
        require(mode in (b'100644', b'100755') and kind == b'blob', '不支援符號連結或子模組')
        rel = name.decode()
        path = args.snapshot / rel
        require(path.resolve() == path and path.is_relative_to(args.snapshot), f'快照路徑不符：{rel}')
        data = path.read_bytes()
        require(hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest() == digest.decode(), f'快照不符：{rel}')
        require((args.repo / rel).read_bytes() == data, f'建置副本與快照不同：{rel}')
        records[rel] = evidence(path)
    actual = {p.relative_to(args.snapshot).as_posix() for p in args.snapshot.rglob('*') if not p.is_dir() or p.is_symlink()}
    require(actual == set(records), '追蹤快照有多餘或缺失檔案')
    return records


def capture(args, key):
    path = args.captures / (key + '.json')
    log = args.captures / (key + '.log')
    record = read(path)
    require(record['git_head'] == args.commit and record['name'] == key, f'{key} 來源提交或名稱不符')
    require(record['log_sha256'] == evidence(log)['sha256'] and record['timed_out'] is False, f'{key} 日誌不符或逾時')
    return record, path, log


def scan(args, key, root):
    record, path, log = capture(args, key)
    meta_path = args.raw / (key + '.meta.json')
    meta = read(meta_path)
    require(record['exit_code'] == meta['exit_code'], f'{key} 退出碼不符')
    argv = meta['argv']
    suffix = ['scan', 'source', '--offline', '-r', '--format', 'json', '--all-packages', '.']
    require(argv[-len(suffix):] == suffix and argv[:2] == ['docker', 'run'], '非預期掃描模式')
    image = argv[-len(suffix) - 1]
    require(re.fullmatch(r'ghcr.io/google/osv-scanner-action@sha256:[a-f0-9]{64}', image), '掃描器映像未釘選')
    for source, mount in ((root, '/src'), (args.db_root, '/db')):
        require(f'type=bind,src={source},dst={mount},readonly' in argv, f'{key} 掛載路徑不符：{mount}')
    require('--read-only' in argv and '--network' in argv and argv[argv.index('--network') + 1] == 'none', '欠缺唯讀斷網證據')
    info = {'evidence': evidence(path), 'log': evidence(log), 'meta': evidence(meta_path), 'exit_code': meta['exit_code']}
    streams = {}
    for ext in ('json', 'stderr'):
        stream = args.raw / (key + '.' + ext)
        info[ext] = evidence(stream)
        require(all(info[ext][k] == meta[ext][k] for k in ('sha256', 'bytes')), f'{key} {ext} 摘要不符')
        streams[ext] = stream.read_bytes()
    expected = (f"$ {record['command']}\n--- STDOUT ---\n".encode() + streams['json'] +
                b'\n--- STDERR ---\n' + streams['stderr'] + b'\n')
    require(log.read_bytes() == expected, f'{key} 與原始輸出不符')
    rows = read(args.raw / (key + '.json'))['results']
    results = {row['source']['path']: row['packages'] for row in rows}
    require(len(results) == len(rows) and results, f'{key} 結果空白或重複')
    info['result_counts'] = {name: len(pkgs) for name, pkgs in results.items()}
    info['alerts'] = sum(len(p.get('vulnerabilities', [])) for pkgs in results.values() for p in pkgs)
    return info, results, streams['stderr'].decode(), image


def restored(project, rel, assets, libraries):
    targets = assets['targets']
    require(len(targets) == 1, f'尚不支援多目標相依圖：{rel}')
    target = next(iter(targets))
    for ref in ET.parse(project).iter('PackageReference'):
        req = ref.get('Version', '')
        if '*' not in req:
            continue
        name = ref.attrib['Include']
        keys = [key for key, value in assets['libraries'].items() if value['type'] == 'package'
                and key.split('/')[0].casefold() == name.casefold()]
        require(len(keys) == 1, f'{rel} 的 {name} 沒有唯一還原版本')
        key = keys[0]
        version = key.split('/')[1]
        require(re.fullmatch(r'(?:\d+\.)+\*', req) and version.startswith(req[:-1]), f'{key} 不符合 {req}')
        require(key in targets[target] and libraries.get(key, {}).get('type') == 'package', f'{key} 未出現在實際相依圖')
        yield {'project': rel, 'name': name, 'requested': req, 'resolved': version, 'target': target, 'library': key}


def validate_target(doc, name):
    target = doc['runtimeTarget']['name']
    targets = doc['targets']
    libraries = doc['libraries']
    require(isinstance(targets, dict) and set(targets) == {target}, f'{name} 必須只有一個目標且符合 runtimeTarget')
    selected = targets[target]
    require(isinstance(selected, dict) and isinstance(libraries, dict) and selected.keys() == libraries.keys(),
            f'{name} 的目標與 libraries 相依鍵集合不一致')
    return target, libraries


def projects(args, index, packages):
    counts, unique, names = Counter(), set(), set()
    remaining = set(packages)
    host = None
    for rel in sorted(index['tracked']):
        if not rel.endswith('.csproj'):
            continue
        project = args.repo / rel
        assets_path = project.parent / 'obj/project.assets.json'
        assets = read(assets_path)
        names.update(k.split('/')[0].casefold() for k, v in assets['libraries'].items() if v['type'] == 'package')
        deps = args.deps / (project.stem + '.deps.json')
        original = project.parent / 'bin' / args.configuration / next(iter(assets['targets'])) / deps.name
        require(original.resolve().is_relative_to(args.repo) and deps.read_bytes() == original.read_bytes(), f'{deps.name} 與建置產物不符')
        if project.stem == 'VMTO.IntegrationTests':
            host = original
        doc = read(deps)
        target, libraries = validate_target(doc, deps.name)
        index['projects'][rel] = {'csproj': index['tracked'][rel], 'assets': evidence(assets_path),
                                  'deps': evidence(deps), 'build_deps': evidence(original), 'target': target,
                                  'library_count': len(libraries), 'asset_targets': list(assets['targets'])}
        source = '/src/' + deps.name
        require(source in remaining, f'缺少或重複：{source}')
        remaining.remove(source)
        found = set()
        for item in packages[source]:
            pkg = item['package']
            key = pkg['name'] + '/' + pkg['version']
            kind = libraries[key]['type']
            counts[kind] += 1
            unique.add((kind, key))
            found.add(key)
            for advisory in item.get('vulnerabilities', []):
                index['hits'].append({'project': rel, 'file': deps.name, 'target': target, 'library': key,
                                      'type': kind, 'compileOnly': doc['targets'][target][key].get('compileOnly', False),
                                      'id': advisory['id'], 'aliases': advisory.get('aliases', [])})
        require(found == set(libraries) and len(found) == len(packages[source]), f'{source} 解析不完整')
        index['floating'].extend(restored(project, rel, assets, libraries))
    require(not remaining and host is not None, '多餘掃描輸入或缺整合測試主機')
    require({'/src/' + f.name for f in args.deps.iterdir()} == set(packages), '掃描目錄與解析結果不一致')
    index['library_counts'] = dict(counts)
    index['unique_counts'] = dict(Counter(kind for kind, _ in unique))
    return host, names


def verified_tools(tracked):
    tools = {}
    for name in ('collect.py', 'runtime.py', 'scan.py'):
        rel = '.github/scripts/nuget_applicability/' + name
        require(rel in tracked, f'追蹤快照缺少採證工具：{name}')
        item = evidence(Path(__file__).resolve().with_name(name))
        require(item['sha256'] == tracked[rel]['sha256'], f'採證工具與提交版本不同：{name}')
        tools[name] = item
    return tools


def collect(args):
    tracked = tracked_files(args)
    tools = verified_tools(tracked)
    sdk = read(args.snapshot / 'global.json')['sdk']['version']
    require(re.fullmatch(r'\d+\.\d+\.\d+', sdk) and (args.sdk_root / 'sdk' / sdk).is_dir(), 'SDK 未安裝或版本不符')
    source, rows, stderr, image = scan(args, 'osv-source', args.snapshot)
    nuget, packages, _, other = scan(args, 'osv-nuget', args.deps)
    require(image == other, '兩軌掃描器不一致')
    for rel in tracked:
        if Path(rel).name == 'package-lock.json':
            require(rows.get('/src/' + rel), f'鎖檔未解析：{rel}')
    version, _, version_log = capture(args, 'osv-version')
    check, _, check_log = capture(args, 'osv-db-check')
    require(check['exit_code'] == version['exit_code'] == 0 and image in version['command'], '工具或資料庫未核實')
    db = {}
    for family in ('npm', 'NuGet', 'GitHub Actions'):
        item = evidence(args.db_root / 'osv-scalibr' / family / 'all.zip')
        require(item['sha256'] in check_log.read_text(encoding='utf-8'), f'{family} 資料庫摘要不符')
        db[family] = item
    index = {'commit': args.commit, 'sdk': sdk, 'tracked': tracked, 'projects': {}, 'floating': [], 'hits': [],
             'tools': tools,
             'db': db, 'db_verification': evidence(check_log), 'scanner_image': image, 'scanner_version': evidence(version_log),
             'scans': {'osv-source': source, 'osv-nuget': nuget}, 'testhost_trace': evidence(args.trace),
             'limits': ['離線不含 Git 提交比對', '主機 TPA 表示解析而非載入證據', '本機選用版本不得外推至正式環境']}
    host, names = projects(args, index, packages)
    scanned = re.findall(r'^Scanned /src/(.*\.csproj) file', stderr, re.M)
    require(Counter(scanned) == Counter(index['projects'].keys()), '專案掃描不完整')
    source['csproj_scanned'] = len(scanned)
    source['filtered'] = sum(map(int, re.findall(r'^Filtered (\d+) local/unscannable', stderr, re.M)))
    floated = re.findall(r'Package "([^"]+)" has non-concrete version "([^"]+)" in "src/([^"]+)"', stderr)
    expected = [(x['name'], x['requested'], x['project']) for x in index['floating']]
    require(Counter(floated) == Counter(expected) and len(expected) == source['filtered'], '浮動版本或排除項目無法對應')
    references = {hit['library'].split('/')[0] for hit in index['hits'] if hit['type'] == 'referenceassembly'}
    index['frameworks'], index['components'] = testhost(args.trace, args.sdk_root, host, references, names)
    return index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('repo', 'snapshot', 'deps', 'raw', 'captures', 'sdk-root', 'db-root', 'trace'):
        parser.add_argument('--' + key, type=lambda p: Path(p).resolve(strict=True), required=True)
    parser.add_argument('--configuration', choices=('Debug', 'Release'), default='Debug')
    parser.add_argument('--commit', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    index = collect(args)
    print('原始掃描退出碼：', {k: v['exit_code'] for k, v in index['scans'].items()})
    print('索引僅供複核，不代表放行。專案、浮動相依、命中：', len(index['projects']), len(index['floating']), len(index['hits']))
    save(args.output, index)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, IndexError, StopIteration, ET.ParseError, subprocess.SubprocessError) as exc:
        raise SystemExit(f'採證失敗：{exc}') from exc
