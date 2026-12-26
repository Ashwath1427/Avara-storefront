"""Makes the written recovery codes for the Owner page. Runs on your own computer: nothing is sent and nothing is saved.

    python -m storefront.owner_recovery_codes

Write the codes on paper and keep the paper away from the computer and the phone. Only the last line, which holds hashes,
goes into Render as AVARA_OWNER_RECOVERY_HASHES. The codes cannot be worked out from it. New hashes there replace all old codes.
"""
import base64
import os
import secrets
import sys

from storefront.pay import recovery_hash


def make(count: int = 8) -> tuple[list[str], str]:
    codes = []
    for _ in range(count):
        text = base64.b32encode(secrets.token_bytes(20)).decode()[:26]  # 26 letters of 5 bits
        codes.append('-'.join(text[i:i + 5] for i in range(0, 26, 5)))
    return codes, ','.join(recovery_hash(c) for c in codes)


if __name__ == '__main__':
    if os.getenv('RENDER'):
        sys.exit('Run this on your own computer, never on the server.')
    made, hashes = make()
    print('Write these on paper. Each works once. They are not shown again.\n')
    print('\n'.join(f'  {n}.  {code}' for n, code in enumerate(made, 1)))
    print(f'\nRender value for AVARA_OWNER_RECOVERY_HASHES (hashes only):\n{hashes}')
