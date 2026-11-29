"""Cheap, read-only scope presence check. The native owner still validates the full grant."""
import os
from pathlib import Path
import re
import subprocess


def reason(compute_sha, commitment, *, run=subprocess.run):
    if (not isinstance(compute_sha, str) or not re.fullmatch('[0-9a-f]{40}', compute_sha)
            or not isinstance(commitment, str) or not re.fullmatch('[0-9a-f]{64}', commitment)):
        return 'unverified'
    ref=f'refs/heads/basis-daily-authority/{compute_sha}/{commitment}'
    try:
        result=run(['git','ls-remote','--refs','--exit-code','origin',ref],
                   text=True,capture_output=True,timeout=10)
    except (OSError,subprocess.SubprocessError,UnicodeError):
        return 'unverified'
    if result.returncode == 2 and result.stdout == '' and result.stderr == '':
        return 'absent'
    if result.returncode == 0 and re.fullmatch('[0-9a-f]{40}\\t'+re.escape(ref)+'\\n',result.stdout):
        return 'present'
    return 'unverified'


def main():
    result=reason(os.environ.get('COMPUTE_SHA',''),os.environ.get('NATIVE_COMMITMENT',''))
    Path(os.environ['NATIVE_SCOPE_STATE']).write_text(result+'\n',encoding='ascii')


if __name__ == '__main__':
    main()
