"""離線核對測試主機的解析證據；單獨執行時只量測兩個已建置的本機映像。"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

FRAMEWORKS = ('Microsoft.NETCore.App', 'Microsoft.AspNetCore.App')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def evidence(path):
    require(path.is_file() and not path.is_symlink(), f'不是一般檔案：{path}')
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    return {'path': str(path), 'sha256': digest, 'bytes': path.stat().st_size}


def save(path, record):
    # 不覆寫先前結果；摘要供獨立複核者比對，不能取代外部釘選。
    with path.open('x', encoding='utf-8') as output:
        json.dump(record, output, ensure_ascii=False, sort_keys=True, indent=2)
        output.write('\n')
    print(json.dumps(evidence(path), ensure_ascii=False))


def version_string(data, key):
    """只讀 UTF-16LE 版本資源，不載入 DLL；缺漏、重複或格式不符均阻塞。"""
    marker = (key + '\0').encode('utf-16le')
    require(data.count(marker) == 1, f'{key} 資源缺漏或含多個值')
    start = data.index(marker) + len(marker)
    start = (start + 3) & ~3
    end = start
    while end < min(start + 512, len(data)) and data[end:end + 2] != b'\0\0':
        end += 2
    require(end < min(start + 512, len(data)), f'{key} 資源截斷')
    value = data[start:end].decode('utf-16le')
    require(re.fullmatch(r'\d+\.\d+\.\d+(?:\.\d+)?(?:\+[\w.-]+)?', value), f'{key} 格式不符')
    return value


def property_value(trace, key):
    values = re.findall(r'^Property ' + key + r' = (.+)$', trace, re.M)
    require(len(values) == 1, f'找不到唯一的主機屬性：{key}')
    return values[0]


def testhost(trace_path, sdk, host_deps, names, packages):
    trace = trace_path.read_text(encoding='utf-8')
    host = host_deps.parent / 'testhost.dll'
    launches = re.findall(r'^Launch host: (.*?), app: (.*?), argc:', trace, re.M)
    require(launches == [(str(sdk / 'dotnet'), str(host))], '主機追蹤與指定測試或 SDK 不符')
    deps = property_value(trace, 'APP_CONTEXT_DEPS_FILES').split(';')
    require(str(host_deps) in deps, '主機未使用本次整合測試相依清單')
    frameworks = {}
    for family in FRAMEWORKS:
        root = sdk / 'shared' / family
        paths = set(re.findall(r'^Chose FX version \[([^\]]+/' + re.escape(family) + r'/[^\]]+)\]', trace, re.M))
        require(len(paths) == 1, f'{family} 選版不明')
        path = Path(paths.pop())
        require(path.parent == root and path.resolve() == path, f'{family} 不在指定 SDK')
        manifest = path / (family + '.deps.json')
        require(str(manifest) in deps, f'{family} 與主機相依清單不符')
        frameworks[family] = {'path': str(path), 'version': path.name, 'deps': evidence(manifest)}

    # TPA 是候選實作的解析路徑，不足以證明執行期間已載入或呼叫。
    paths = [Path(p) for p in property_value(trace, 'TRUSTED_PLATFORM_ASSEMBLIES').split(':') if p]
    components = {}
    for name in sorted(names):
        matches = [p for p in paths if p.name.casefold() == (name + '.dll').casefold()]
        require(len(matches) == 1, f'{name} 無唯一 TPA 路徑')
        path = matches[0]
        family = path.parent.parent.name
        require(family in frameworks and str(path.parent) == frameworks[family]['path'],
                f'{name} 不是來自已選用的共享框架')
        item = evidence(path)
        data = path.read_bytes()
        item.update(framework=family, ProductVersion=version_string(data, 'ProductVersion'),
                    FileVersion=version_string(data, 'FileVersion'), loaded=None,
                    same_name_package_in_assets=name.casefold() in packages)
        components[name] = item
    return frameworks, components


def measure(docker, image_id, component):
    require(re.fullmatch(r'sha256:[0-9a-f]{64}', image_id), '請提供完整的本機映像 ID，不接受標籤')
    template = '{{.Id}} {{json .Config.Entrypoint}}'
    identity = docker('image', 'inspect', '--format', template, image_id)
    actual, entrypoint = identity.strip().split(' ', 1)
    require(actual == image_id and json.loads(entrypoint) == ['dotnet', f'VMTO.{component}.dll'],
            f'{component} 映像身分或入口不符')
    output = docker('run', '--rm', '--pull=never', '--network=none', '--read-only',
                    '--cap-drop=ALL', '--security-opt=no-new-privileges', '--pids-limit=64',
                    '--cpus=1', '--memory=256m', '--entrypoint', 'dotnet', image_id, '--list-runtimes')
    frameworks = {}
    for row in output.splitlines():
        match = re.fullmatch(r'(\S+) (\d+\.\d+\.\d+) \[.+\]', row)
        require(match and match[1] not in frameworks, f'{component} 框架缺漏、格式錯誤或版本不唯一')
        frameworks[match[1]] = match[2]
    require(set(frameworks) == set(FRAMEWORKS), f'{component} 的框架集合不符')
    print(component, image_id, output, sep='\n')
    return {'id': image_id, 'frameworks': frameworks}


def main():
    parser = argparse.ArgumentParser(description='以本機 Unix socket 量測映像；提交與映像的建置關聯須由獨立驗收者核實。')
    parser.add_argument('--commit', required=True)
    parser.add_argument('--socket', type=Path, required=True)
    parser.add_argument('--api-id', required=True)
    parser.add_argument('--worker-id', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    require(re.fullmatch(r'[0-9a-f]{40}', args.commit), '需要完整提交 SHA')
    socket = args.socket.resolve(strict=True)
    require(socket.is_socket(), '請指定本機 Docker Unix socket')
    with tempfile.TemporaryDirectory() as config:
        def docker(*cmd):
            return subprocess.check_output(['docker', '--host', 'unix://' + str(socket), *cmd],
                                           env={'DOCKER_CONFIG': config, 'HOME': config,
                                                'PATH': os.environ['PATH']},
                                           text=True, timeout=60)

        images = {'api': measure(docker, args.api_id, 'API'),
                  'worker': measure(docker, args.worker_id, 'Worker')}
    save(args.output, {'commit': args.commit, 'images': images})


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(f'映像採證失敗：{exc}') from exc
