"""Build the Windows x64 release ZIP from a clean, fixed HEAD in a temporary directory."""
import argparse
import hashlib
import io
import json
import subprocess
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)


def clean_head():
    if git('status', '--porcelain', '--untracked-files=normal').strip():
        raise RuntimeError('Release packaging requires a clean committed working tree.')
    return git('rev-parse', 'HEAD').decode('ascii').strip()


def release_files(source, binary, commit):
    selected = ('codex-handoff/', 'shared/', 'docs/', 'scripts/install_codex.ps1',
                'scripts/Install-Windows.cmd', 'scripts/Install-Windows.ps1',
                'overlay/bridge.py', 'overlay/start_overlay.ps1', 'overlay/start_overlay.cmd',
                'overlay/toggle_autostart.ps1', 'README.md', 'README.en.md', 'LICENSE')
    files = {}
    marketplace = 'codex-handoff/.agents/plugins/marketplace.json'
    for name in source.namelist():
        if name.endswith('/') or not any(name == item or item.endswith('/') and name.startswith(item)
                                         for item in selected):
            continue
        data = source.read(name)
        if name == marketplace:
            manifest = json.loads(data)
            manifest['name'] = 'codex-session-handoff-windows'
            data = (json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
        if name.startswith('scripts/Install-Windows.'):
            name = name.replace('scripts/Install-Windows.', 'Install.')
        files[name] = data
    plugin = 'codex-handoff/plugins/codex-handoff/'
    for name, data in list(files.items()):
        if name.startswith('shared/') and name.endswith('.py'):
            files[plugin + 'bin/' + name] = data
    files['overlay/SessionHandoff-Overlay.exe'] = binary
    files[plugin + 'bin/SessionHandoff-Overlay.exe'] = binary
    version = json.loads(files[plugin + '.codex-plugin/plugin.json'])['version']
    files['release.json'] = (json.dumps({'version': version, 'commit': commit,
                                       'platform': 'windows-x64'}, indent=2) + '\n').encode('utf-8')
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    commit = clean_head()
    archive = git('archive', '--format=zip', commit)
    with tempfile.TemporaryDirectory(prefix='codex-session-release-') as directory:
        build = Path(directory)
        with zipfile.ZipFile(io.BytesIO(archive)) as source:
            source.extractall(build)
            subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                            str(build / 'overlay/build.ps1')], cwd=build, check=True)
            files = release_files(source, (build / 'overlay/SessionHandoff-Overlay.exe').read_bytes(), commit)
    if clean_head() != commit:
        raise RuntimeError('HEAD changed while building the release; package discarded.')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(args.output, 'w', zipfile.ZIP_DEFLATED) as target:
        for name, data in sorted(files.items()):
            target.writestr(name, data)
    digest = hashlib.sha256(args.output.read_bytes()).hexdigest()
    args.output.with_suffix(args.output.suffix + '.sha256').write_text(
        digest + '  ' + args.output.name + '\n', encoding='utf-8')
    print(json.dumps({'commit': commit, 'sha256': digest, 'bytes': args.output.stat().st_size,
                      'zip': str(args.output)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
