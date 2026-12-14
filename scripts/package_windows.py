"""Build the Windows x64 release ZIP from committed sources and a compiled overlay."""
import argparse
import io
import json
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                    str(ROOT / 'overlay/build.ps1')], cwd=ROOT, check=True)
    selected = ['codex-handoff', 'shared', 'scripts/install_codex.ps1', 'scripts/Install-Windows.cmd',
                'scripts/Install-Windows.ps1', 'overlay/bridge.py', 'overlay/start_overlay.ps1',
                'overlay/start_overlay.cmd', 'overlay/toggle_autostart.ps1', 'README.md', 'README.en.md',
                'docs/usage-overview.png', 'docs/handoff-confirmation.png', 'docs/handoff-progress.png', 'docs/panel-progress.png', 'docs/overlay-in-composer.png', 'LICENSE']
    archive = subprocess.check_output(['git', 'archive', '--format=zip', 'HEAD', '--', *selected], cwd=ROOT)
    marketplace = 'codex-handoff/.agents/plugins/marketplace.json'
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(archive)) as source, zipfile.ZipFile(args.output, 'w', zipfile.ZIP_DEFLATED) as target:
        for name in source.namelist():
            if name.endswith('/'):
                continue
            data = source.read(name)
            if name == marketplace:
                manifest = json.loads(data)
                manifest['name'] = 'codex-session-handoff-windows'
                data = (json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
            if name.startswith('scripts/Install-Windows.'):
                name = name.replace('scripts/Install-Windows.', 'Install.')
            target.writestr(name, data)
        target.write(ROOT / 'overlay/SessionHandoff-Overlay.exe', 'overlay/SessionHandoff-Overlay.exe')


if __name__ == '__main__':
    main()
