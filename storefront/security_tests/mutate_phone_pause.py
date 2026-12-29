"""Takes away one guard of the phone pause at a time; test_phone_pause.py must notice every one. Restores the files afterwards."""
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CALLS, REMOTE = ROOT / 'storefront/calls.py', ROOT / 'storefront/remote.py'


def mutants():
    for path, name in ((CALLS, 'PHONE_PAUSED'), (REMOTE, 'RELAY_PAUSED')):
        text = path.read_bytes().decode()
        for found in re.finditer(rf'^(?!#).*\b(?:not )?({name})\b(?! = )', text, re.M):
            yield path, text, text[:found.start(1)] + 'False' + text[found.end():], text.count('\n', 0, found.start(1)) + 1
    for path, old, new in ((CALLS, 'REOPENED_AT = None', 'REOPENED_AT = 1'), (REMOTE, 'RELAY_PAUSED = True', 'RELAY_PAUSED = False')):
        text = path.read_bytes().decode()
        assert text.count(old) == 1
        yield path, text, text.replace(old, new), 'switch'
    text = CALLS.read_bytes().decode()
    for found in re.finditer(r'^        stop_if_paused\(\)', text, re.M):
        yield CALLS, text, text[:found.start()] + '        pass' + text[found.end():], text.count('\n', 0, found.start()) + 1
    for found in re.finditer(r'(?<!def )fresh_from\(\)', text):  # an old call counts again
        yield CALLS, text, text[:found.start()] + '0' + text[found.end():], text.count('\n', 0, found.start()) + 1


def main():
    if (ROOT / '.git').exists():
        sys.exit('Only in a throwaway copy without Git: this writes into the source files.')
    part, parts = (int(n) for n in os.environ.get('MUTATE_PART', '0/1').split('/'))
    survived = 0
    for path, original, changed, line in list(mutants())[part::parts]:
        try:
            path.write_bytes(changed.encode())
            run = subprocess.run([sys.executable, '-B', '-m', 'pytest', '-x', '-q', '-p', 'no:cacheprovider', 'storefront/security_tests/test_phone_pause.py'],
                                 cwd=ROOT, capture_output=True, text=True, timeout=600)
        finally:
            path.write_bytes(original.encode())
        noticed = run.returncode == 1 and ' failed' in run.stdout  # an error while loading is no proof
        survived += not noticed
        why = re.findall(r'^FAILED \S+::(\S+)', run.stdout, re.M)
        print('noticed ' if noticed else 'SURVIVED', path.name, line, *why, flush=True)
    sys.exit(1 if survived else 0)


if __name__ == '__main__':
    main()
