"""離線採集 OSV 原始證據。需要 Python 3.11 以上版本及本機 Docker Unix 通訊端。"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

# 與 CI v2.8.1 同版；調整映像須另行審核，不接受標籤或任意執行參數。
IMAGE = 'ghcr.io/google/osv-scanner-action@sha256:126ac5c936e5bb0180f012faec3e6916e57fcf505dc333c6b5024fa9f7c19de9'


def directory(value):
    path = Path(value).resolve(strict=True)
    if not path.is_dir() or path == path.parent or any(c in str(path) for c in ',"\r\n'):
        raise ValueError(f'無法將此目錄繫結掛載至 Docker：{path}')
    return path


def check_databases(root):
    # 不解壓至磁碟。核對 ZIP 結構與 CRC，並將摘要留給外部釘選程序。
    for family in ('npm', 'NuGet', 'GitHub Actions'):
        path = root / 'osv-scalibr' / family / 'all.zip'
        if not path.is_file() or path.resolve() != path:
            raise ValueError(f'資料庫路徑無效：{path}')
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            stream.seek(0)
            with zipfile.ZipFile(stream) as archive:
                entries = archive.infolist()
                if not entries or sum(x.file_size for x in entries) > 5_000_000_000:
                    raise ValueError(f'資料庫為空或超過大小限制：{family}')
                if archive.testzip() is not None:
                    raise ValueError(f'資料庫 CRC 驗證失敗：{family}')
                print(family, path.stat().st_size, digest, len(entries), 'ZIP CRC 驗證通過')


def command(args):
    argv = ['docker', 'run', '--rm', '--pull', 'never', '--network', 'none', '--read-only',
            '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--memory=3g',
            '--cpus=2', '--pids-limit=96', '--ulimit', 'fsize=67108864:67108864',
            '--tmpfs', '/tmp:rw,nosuid,nodev,noexec,size=64m']
    if args.mode == 'version':
        return argv + ['--entrypoint', '/root/osv-scanner', IMAGE, '--version']
    return argv + [
        '--env', 'OSV_SCANNER_LOCAL_DB_CACHE_DIRECTORY=/db', '--env', 'GOMEMLIMIT=2250MiB',
        '--mount', f'type=bind,src={args.input},dst=/src,readonly',
        '--mount', f'type=bind,src={args.db_root},dst=/db,readonly',
        '--workdir', '/src', '--entrypoint', '/root/osv-scanner', IMAGE,
        'scan', 'source', '--offline', '-r', '--format', 'json', '--all-packages', '.',
    ]


def invoke(args, argv):
    socket = args.socket.resolve(strict=True)
    if not socket.is_socket():
        raise ValueError('請指定本機 Docker Unix 通訊端')
    with tempfile.TemporaryDirectory() as config:
        env = {'HOME': config, 'DOCKER_CONFIG': config, 'DOCKER_HOST': 'unix://' + str(socket),
               'PATH': os.environ['PATH']}
        return subprocess.run(argv, capture_output=True, env=env, check=False)


def scan(args, argv):
    # 輸入、資料庫、輸出必須分開；不得將原始結果或工作樹帶回掃描範圍。
    roots = (args.input, args.db_root, args.raw)
    for i, path in enumerate(roots):
        if any(path.is_relative_to(p) or p.is_relative_to(path) for p in roots[:i]):
            raise ValueError('輸入、資料庫及原始輸出目錄不得相同或互相包含')
    if (args.input / '.git').exists():
        raise ValueError('請使用不含 .git 的追蹤檔快照')
    if args.mode == 'nuget' and not all(p.is_file() and not p.is_symlink() and p.name.endswith('.deps.json')
                                        for p in args.input.iterdir()):
        raise ValueError('請指定僅含原始 .deps.json 檔案的獨立目錄')
    prefix = args.raw / ('osv-' + args.mode)
    files = {ext: prefix.with_suffix('.' + ext) for ext in ('json', 'stderr', 'meta.json')}
    if any(p.exists() or p.is_symlink() for p in files.values()):
        raise ValueError('拒絕覆寫既有原始證據')
    result = invoke(args, argv)
    meta = {'argv': argv, 'exit_code': result.returncode}
    # 直接保留位元組，禁止重排 JSON、截斷 stderr 或把命中改成成功。
    for ext, data in (('json', result.stdout), ('stderr', result.stderr)):
        with files[ext].open('xb') as output:
            output.write(data)
        meta[ext] = {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
    with files['meta.json'].open('x', encoding='utf-8') as output:
        json.dump(meta, output, indent=2)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_subparsers(dest='mode', required=True)
    descriptions = {
        'version': '查詢本機釘選映像中的 OSV 掃描器版本',
        'db-check': '驗證離線資料庫壓縮檔並列出摘要',
        'source': '離線掃描完整追蹤檔快照',
        'nuget': '離線掃描原始 .deps.json 建置產物',
    }
    for mode, description in descriptions.items():
        cli = modes.add_parser(mode, allow_abbrev=False, help=description, description=description)
        if mode != 'db-check':
            cli.add_argument('--socket', type=Path, required=True, help='本機 Docker Unix 通訊端路徑')
            cli.add_argument('--image', choices=[IMAGE], required=True, help='已下載且以摘要釘選的官方 OSV 映像')
        if mode != 'version':
            cli.add_argument('--db-root', type=directory, required=True, help='osv-scalibr/ 的上層目錄')
        if mode in ('source', 'nuget'):
            cli.add_argument('--input', type=directory, required=True, help='追蹤檔快照或原始相依清單目錄')
            cli.add_argument('--raw', type=directory, required=True, help='已建立的原始證據輸出目錄')
    args = parser.parse_args()
    if args.mode == 'db-check':
        check_databases(args.db_root)
        return 0
    argv = command(args)
    result = invoke(args, argv) if args.mode == 'version' else scan(args, argv)
    sys.stdout.buffer.write(result.stdout)
    sys.stderr.buffer.write(result.stderr)
    return result.returncode


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError) as exc:
        print(f'OSV 證據採集失敗：{exc}', file=sys.stderr)
        sys.exit(2)
