"""Makes the written recovery codes for the Owner page. Runs on your own computer: nothing is sent and nothing is saved.

    python -m storefront.owner_recovery_codes

Write the codes on paper and keep the paper away from the computer and the phone. Only the last line, which holds hashes,
goes into Render as AVARA_OWNER_RECOVERY_HASHES. The codes cannot be worked out from it. New hashes there replace all old codes.

    python -m storefront.owner_recovery_codes supervise 0123456789ab

For the holder of the hosting account, when the warning emails of a recovery could not be sent. First check in person, or by voice, that
the Owner really started it and that the request number on the Owner page is this one. The code is for the Owner; the last line goes
into Render as AVARA_OWNER_RECOVERY_SUPERVISOR. It fits that one recovery only, and the 24 hours of waiting still apply.
"""
import base64
import os
import re
import secrets
import sys

from storefront.pay import recovery_hash, supervisor_hash


def make(count: int = 8) -> tuple[list[str], str]:
    codes = []
    for _ in range(count):
        text = base64.b32encode(secrets.token_bytes(20)).decode()[:26]  # 26 letters of 5 bits
        codes.append('-'.join(text[i:i + 5] for i in range(0, 26, 5)))
    return codes, ','.join(recovery_hash(c) for c in codes)


if __name__ == '__main__':
    if os.getenv('RENDER'):
        sys.exit('Run this on your own computer, never on the server.')
    if sys.argv[1:]:
        if len(sys.argv) != 3 or sys.argv[1] != 'supervise' or not re.fullmatch('[0-9a-f]{12}', sys.argv[2].lower()):
            sys.exit('Use: supervise, then the 12-character request number from the Owner page.')
        code = make(1)[0][0]
        print(f'Tell the Owner this code. It is not shown again:\n\n  {code}\n')
        print(f'Render value for AVARA_OWNER_RECOVERY_SUPERVISOR:\n{supervisor_hash(sys.argv[2], code)}')
        sys.exit()
    made, hashes = make()
    print('Write these on paper. Each works once. They are not shown again.\n')
    print('\n'.join(f'  {n}.  {code}' for n, code in enumerate(made, 1)))
    print(f'\nRender value for AVARA_OWNER_RECOVERY_HASHES (hashes only):\n{hashes}')
