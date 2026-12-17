"""Generate a reviewable SQL statement offline. Never connects to a database.

Run with: python -m storefront.provision_asp_partner
Treat the output as sensitive and apply it only through an approved change.
"""
import getpass

from .asp_security import PARTNER_ID, hash_password


def main():
    partner = input('Partner ID (lowercase): ').strip()
    name = input('Display name: ').strip()
    if not PARTNER_ID.fullmatch(partner) or not 1 <= len(name) <= 80 or any(ord(c) < 32 for c in name):
        raise SystemExit('Invalid partner ID or display name.')
    password = getpass.getpass('New partner password (12–128 characters): ')
    if password != getpass.getpass('Repeat password: '):
        raise SystemExit('Passwords do not match.')
    digest = hash_password(password)
    quoted_name = name.replace("'", "''")
    print("\n-- Sensitive password hash. Review and apply through an authorized database change.")
    print("begin;")
    print(f"insert into avara_store.asp_partners(id,display_name,password_hash,active) "
          f"values ('{partner}','{quoted_name}','{digest}',true) "
          "on conflict(id) do update set display_name=excluded.display_name, "
          "password_hash=excluded.password_hash,active=true;")
    print(f"delete from avara_store.asp_partner_sessions where partner_id='{partner}';")
    print("commit;")


if __name__ == '__main__':
    main()
