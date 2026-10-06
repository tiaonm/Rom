"""离线构建开发态固定 Python 运行时；不安装依赖、不复制 site-packages 或密钥。

输入为部署者指定的可信 CPython 基础安装目录；输出必须是新目录。
发布时应将本构建纳入签名安装包和版本供应链，不能接受项目提供的运行时。
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import zipfile


def build(source, destination):
    source = Path(source).resolve(strict=True)
    destination = Path(destination).resolve()
    if destination.exists() or source in destination.parents or destination in source.parents:
        raise ValueError('runtime destination must be new and separate')
    dlls = list(source.glob('python3??.dll'))
    if len(dlls) != 1:
        raise ValueError('one CPython version DLL required')
    version = dlls[0].stem
    destination.mkdir(parents=True)
    names = ['python.exe', 'python3.dll', dlls[0].name, 'vcruntime140.dll', 'vcruntime140_1.dll', 'LICENSE.txt']
    for name in names:
        shutil.copy2(source / name, destination / name)
    target_dlls = destination / 'DLLs'
    target_dlls.mkdir()
    for item in sorted((source / 'DLLs').iterdir()):
        if item.is_file() and item.suffix.lower() in {'.pyd', '.dll'} and not item.name.startswith(('_tkinter', '_test')):
            shutil.copy2(item, target_dlls / item.name)
    with zipfile.ZipFile(destination / (version + '.zip'), 'w', zipfile.ZIP_DEFLATED) as archive:
        for item in sorted((source / 'Lib').rglob('*.py')):
            relative = item.relative_to(source / 'Lib')
            if any(p in {'site-packages', '__pycache__', 'test', 'tests', 'idlelib', 'tkinter', 'ensurepip', 'venv'} for p in relative.parts):
                continue
            archive.write(item, relative.as_posix())
    (destination / (version + '._pth')).write_text(version + '.zip\nDLLs\n.\n', encoding='ascii')
    shutil.copy2(Path(__file__).resolve().parents[1] / 'runtime/runner_bootstrap.py', destination / 'runner_bootstrap.py')
    files = {p.relative_to(destination).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted(destination.rglob('*')) if p.is_file()}
    tree_sha256 = hashlib.sha256(''.join(name + '\t' + files[name] + '\n' for name in sorted(files)).encode()).hexdigest()
    receipt = {'schema_version': 1, 'profile': 'python-standard-unittest-v1', 'files': files, 'tree_sha256': tree_sha256}
    (destination / 'runtime-lock.json').write_text(json.dumps(receipt, indent=2), encoding='utf-8')
    print(json.dumps({'directory': str(destination), 'files': len(files), 'tree_sha256': tree_sha256,
                      'lock_sha256': hashlib.sha256((destination / 'runtime-lock.json').read_bytes()).hexdigest()}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source'); parser.add_argument('destination')
    args = parser.parse_args(); build(args.source, args.destination)
