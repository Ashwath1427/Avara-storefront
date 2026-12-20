"""Idempotently add fictional Owner dashboard fixtures to the isolated local SQLite preview.

Run with AVARA_OWNER_DATA_MODE=synthetic and AVARA_STORE_DB pointing to
%TEMP%/avara-owner-preview/synthetic.sqlite. This refuses any other target.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import time
from pathlib import Path

from storefront import server


def main() -> None:
    expected = (Path(os.environ.get("TEMP", "")) / "avara-owner-preview" / "synthetic.sqlite").resolve()
    actual = Path(server.DB_PATH).resolve()
    if os.getenv("AVARA_OWNER_DATA_MODE") != "synthetic":
        raise SystemExit("Refusing to seed: AVARA_OWNER_DATA_MODE must equal 'synthetic'.")
    if server.DATABASE_URL:
        raise SystemExit("Refusing to seed: a remote database URL is configured.")
    if actual != expected or actual.name != "synthetic.sqlite":
        raise SystemExit(f"Refusing to seed unexpected database: {actual}")

    now = int(time.time())
    names = [
        ("Mira Bennett", "mira.bennett"), ("Oliver Chen", "oliver.chen"), ("Nadia Kapoor", "nadia.kapoor"),
        ("Theo Martin", "theo.martin"), ("Aisha Rahman", "aisha.rahman"), ("Lucas Ferreira", "lucas.ferreira"),
        ("Priya Iyer", "priya.iyer"), ("Ethan Brooks", "ethan.brooks"), ("Leah Cohen", "leah.cohen"),
        ("Arjun Mehta", "arjun.mehta"), ("Sofia Alvarez", "sofia.alvarez"), ("Noah Williams", "noah.williams"),
        ("Zara Hussain", "zara.hussain"), ("Gabriel Silva", "gabriel.silva"), ("Anika Bose", "anika.bose"),
        ("Finn O'Connor", "finn.oconnor"), ("Rhea Nair", "rhea.nair"), ("David Kim", "david.kim"),
        ("Iris Patel", "iris.patel"), ("Mason Reed", "mason.reed"),
        ("Preview Founder One", "founder.one.preview"), ("Preview Founder Two", "founder.two.preview"),
        ("Preview QA Account", "qa.preview"), ("Preview Demo Account", "demo.preview"),
    ]
    with server.db() as con:
        con.execute("CREATE TABLE IF NOT EXISTS owner_preview_seed (seed_name TEXT PRIMARY KEY, seeded_at INTEGER NOT NULL)")
        if con.execute("SELECT 1 FROM owner_preview_seed WHERE seed_name='doomsday-business-fixtures-v1'").fetchone():
            print(f"Synthetic fixtures are already present in {actual}")
            return
        existing = con.execute("SELECT email FROM users WHERE email NOT LIKE ?", ('%@' + server.DELETED_EMAIL_DOMAIN,)).fetchall()
        unexpected = [r[0] for r in existing if not str(r[0]).lower().endswith(".test")]
        if unexpected:
            raise SystemExit("Refusing to seed a database containing non-test email domains.")
        ids: list[int] = []
        for i, (name, local) in enumerate(names):
            email = f"{local}@avara.test"
            con.execute("INSERT INTO users(name,email,salt,password) VALUES (?,?,?,?) ON CONFLICT(email) DO NOTHING",
                        (name, email, secrets.token_bytes(16), secrets.token_bytes(64)))
            user_id = con.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()[0]
            ids.append(user_id)
            segment = "internal_founder" if i in (20, 21) else "internal_test" if i >= 22 else "external"
            con.execute("INSERT OR IGNORE INTO owner_account_segments(user_id,segment,reason,updated_at,updated_by) VALUES (?,?,?,?,?)",
                        (user_id, segment, "Fictional local preview fixture; never a production classification", now, "synthetic-seed"))
            install = "ins_" + hashlib.sha256(f"avara-preview-install-{email}".encode()).hexdigest()[:24]
            created = now - (i * 4 + 1) * 86400
            last_seen = now - (i % 9) * 86400
            con.execute("INSERT OR IGNORE INTO app_installations(id,token_hash,legacy_code,platform,app_version,user_id,created,last_seen) VALUES (?,?,?,?,?,?,?,?)",
                        (install, hashlib.sha256(f"token-{email}".encode()).hexdigest(), "SYN" + hashlib.sha256(email.encode()).hexdigest()[:24].upper(),
                         "macos" if i % 5 == 0 else "windows", "1.3.3" if i % 3 else "1.3.4-private", user_id, created, last_seen))
            if i < 13:
                status = ["approved", "pending", "approved", "rejected", "approved", "approved", "pending", "approved", "approved", "rejected", "approved", "pending", "approved"][i]
                plan_name = ["Basic — ₹150/month", "Pro — ₹200/month", "6-Month Basic — ₹1,000", "Pro — ₹200/month"][i % 4]
                cur = con.execute("INSERT INTO orders(user_id,plan,addon,terms_version,created,status,approved_at,platform) VALUES (?,?,?,?,?,?,?,?)",
                                  (user_id, plan_name, "", "synthetic-fixture-v1", now - (i + 2) * 86400, status,
                                   now - (i + 1) * 86400 if status == "approved" else None, "macos" if i % 5 == 0 else "windows"))
                order_id = cur.lastrowid
            else:
                order_id = None
            if i < 18:
                plan_id = ["basic", "pro", "six_month_basic", "free", "pro_trial", "six_month_pro"][i % 6]
                end = now - 86400 if i in (5, 11, 16) else now + (10 + i * 2) * 86400
                state = "paused" if i == 9 else "cancelled" if i == 14 else "active"
                con.execute("INSERT OR IGNORE INTO entitlements(installation_id,legacy_code,plan_id,tier,six_month,state,starts_at,expires_at,legacy_order_id,updated_at) VALUES (?,NULL,?,?,?,?,?,?,?,?)",
                            (install, plan_id, "basic" if plan_id in ("basic", "six_month_basic", "free") else "pro", int(plan_id.startswith("six_month")),
                             state, now - 30 * 86400, end, order_id, now - i * 3600))
                ent_row = con.execute("SELECT id FROM entitlements WHERE installation_id=?", (install,)).fetchone()
                if ent_row:
                    origin = "trial" if plan_id == "pro_trial" else "free" if plan_id == "free" else "purchased" if order_id else "complimentary"
                    con.execute("INSERT OR IGNORE INTO owner_entitlement_origins(entitlement_id,origin,reason,updated_at,updated_by) VALUES (?,?,?,?,?)",
                                (ent_row[0], origin, "Origin assigned by fictional local fixture", now, "synthetic-seed"))
        # App order examples use isolated synthetic activation data and no usable credentials.
        for i in (0, 1, 2):
            user_id = ids[i]
            install = con.execute("SELECT id FROM app_installations WHERE user_id=? ORDER BY created LIMIT 1", (user_id,)).fetchone()[0]
            digest = hashlib.sha256(f"owner-preview-code-{i}".encode()).hexdigest()
            if con.execute("SELECT 1 FROM activation_codes WHERE code_hash=?", (digest,)).fetchone():
                continue
            created = now - (i + 1) * 86400
            status = ("pending", "approved", "rejected")[i]
            con.execute("INSERT INTO activation_codes(code_hash,installation_id,nonce,hint,status,created,expires_at,used_at) VALUES (?,?,?,?,?,?,?,?)",
                        (digest, install, secrets.token_hex(24), "SYNTHETIC PREVIEW", status, created, now + 86400, now if status == "approved" else None))
            con.execute("INSERT INTO license_orders(installation_id,plan_id,price_inr,status,code_hash,created,decided_at,decided_by,payment_method,note) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (install, ("basic", "pro", "six_month_pro")[i], (150, 200, 1400)[i], status, digest, created,
                         now if status != "pending" else None, "synthetic-seed" if status != "pending" else None, "test-fixture", "Fictional test order"))
        # Evidence is deliberately synthetic. It never derives verification from an order status or list price.
        external_ids = ids[:20]
        receipt_ids: list[str] = []
        for i, user_id in enumerate(external_ids[:10]):
            event_id = f"preview-receipt-{i+1:02d}"
            amount = (15000, 20000, 100000, 140000)[i % 4]
            at = now - (i + 1) * 86400
            con.execute("INSERT OR IGNORE INTO owner_payment_events(id,source_type,source_id,account_id,event_type,amount_paise,currency,occurred_at,verification_status,evidence_ciphertext,evidence_fingerprint,idempotency_key,reason,recorded_at,recorded_by,verified_at,verified_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (event_id, "website_order" if i % 2 else "app_order", f"preview-order-{i+1:02d}", user_id, "receipt", amount, "INR", at, "verified",
                         f"SYNTHETIC FIXTURE ONLY:{event_id}", hashlib.sha256(f"fixture-evidence-{event_id}".encode()).hexdigest(), event_id,
                         "Fictional local test receipt; no real payment occurred", at, "synthetic-seed", at, "synthetic-seed"))
            receipt_ids.append(event_id)
        for i, user_id in enumerate(external_ids[:2]):
            eid = f"preview-refund-{i+1:02d}"
            at = now - (i + 1) * 86400 + 300
            con.execute("INSERT OR IGNORE INTO owner_payment_events(id,source_type,source_id,account_id,event_type,amount_paise,currency,occurred_at,verification_status,evidence_ciphertext,evidence_fingerprint,idempotency_key,reverses_event_id,reason,recorded_at,recorded_by,verified_at,verified_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (eid, "website_order", f"preview-order-{i+1:02d}", user_id, "refund", 15000, "INR", at, "verified", f"SYNTHETIC FIXTURE ONLY:{eid}",
                         hashlib.sha256(f"fixture-evidence-{eid}".encode()).hexdigest(), eid, receipt_ids[i], "Fictional local refund fixture", at, "synthetic-seed", at, "synthetic-seed"))
        con.execute("INSERT OR IGNORE INTO owner_payment_events(id,source_type,source_id,account_id,event_type,amount_paise,currency,occurred_at,verification_status,evidence_ciphertext,evidence_fingerprint,idempotency_key,reason,recorded_at,recorded_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("preview-pending-01", "manual", "synthetic-pending", ids[10], "receipt", 25000, "INR", now, "pending",
                     "SYNTHETIC FIXTURE ONLY: pending and not counted", hashlib.sha256(b"fixture-pending-evidence").hexdigest(), "preview-pending-01",
                     "Unverified synthetic fixture; excluded from totals", now, "synthetic-seed"))
        features = ("website", "presentation", "screen", "ai", "calls", "remote_control", "account")
        for i in range(140):
            user_id = ids[i % 20]
            install = con.execute("SELECT id FROM app_installations WHERE user_id=? ORDER BY created LIMIT 1", (user_id,)).fetchone()[0]
            event_id = f"preview-usage-{i+1:04d}"
            con.execute("INSERT OR IGNORE INTO owner_usage_events(id,user_id,installation_id,feature,occurred_at,source) VALUES (?,?,?,?,?,?)",
                        (event_id, user_id, install, features[i % len(features)], now - (i % 27) * 86400, "server_event" if i % 2 else "client_event"))
        # Account creation timestamps are sourced from audit history, not invented profile dates.
        for i, user_id in enumerate(ids):
            at = now - (i * 3 + 1) * 86400
            con.execute("INSERT INTO audit_log(at,actor,action,target,detail,ip) SELECT ?,?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM audit_log WHERE action='account_created' AND target=?)",
                        (at, "synthetic-seed", "account_created", f"user:{user_id}", '{"fixture":"synthetic"}', "127.0.0.1", f"user:{user_id}"))
        for i in range(10):
            name, local = names[i]
            email = f"early.{local}@avara.test"
            con.execute("INSERT OR IGNORE INTO early_access_registrations(created_at,name,email,email_key,preferred_plan,operating_system,feedback,email_consent,status,program_version) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (now - (i + 1) * 2 * 86400, name, email, hashlib.sha256(email.lower().encode()).hexdigest(),
                         ("Free", "Basic", "Pro")[i % 3], "Windows" if i % 2 else "macOS", "Fictional preview feedback.", 1,
                         ("new", "contacted", "qualified", "closed")[i % 4], "1.3.3" if i % 2 else "1.3.4-private"))
        for i in (0, 1, 4, 6):
            con.execute("INSERT OR IGNORE INTO reviews(user_id,body,created,status) VALUES (?,?,?,?)",
                        (ids[i], f"Fictional local feedback item {i+1}: the account experience is clear.", now - i * 86400,
                         "pending" if i in (0, 4) else "responded"))
        old_order = con.execute("SELECT id FROM orders WHERE user_id=? ORDER BY id LIMIT 1", (ids[3],)).fetchone()
        if old_order:
            con.execute("INSERT OR IGNORE INTO owner_archives(id,source_type,record_id,reason,archived_at,archived_by) VALUES (?,?,?,?,?,?)",
                        ("preview-archive-order-01", "website_order", str(old_order[0]), "Fictional archive preview; source data retained", now - 3600, "synthetic-seed"))
        old_entitlement = con.execute("SELECT id FROM entitlements WHERE installation_id=(SELECT id FROM app_installations WHERE user_id=? ORDER BY created LIMIT 1)", (ids[14],)).fetchone()
        if old_entitlement:
            con.execute("INSERT OR IGNORE INTO owner_archives(id,source_type,record_id,reason,archived_at,archived_by) VALUES (?,?,?,?,?,?)",
                        ("preview-archive-entitlement-01", "entitlement", str(old_entitlement[0]), "Fictional historical archive preview", now - 1800, "synthetic-seed"))
        old_review = con.execute("SELECT id FROM reviews WHERE user_id=? ORDER BY id LIMIT 1", (ids[0],)).fetchone()
        old_early = con.execute("SELECT id FROM early_access_registrations WHERE email=?", (f"early.{names[0][1]}@avara.test",)).fetchone()
        if old_review:
            con.execute("INSERT OR IGNORE INTO owner_recycle_entries(id,source_type,record_id,reason,moved_at,moved_by) VALUES (?,?,?,?,?,?)",
                        ("preview-recycle-review-01", "review", str(old_review[0]), "Fictional non-financial recycle-bin preview", now - 900, "synthetic-seed"))
        if old_early:
            con.execute("INSERT OR IGNORE INTO owner_recycle_entries(id,source_type,record_id,reason,moved_at,moved_by) VALUES (?,?,?,?,?,?)",
                        ("preview-recycle-early-01", "early_access", str(old_early[0]), "Fictional registration recycle-bin preview", now - 600, "synthetic-seed"))
        con.execute("INSERT INTO owner_preview_seed(seed_name,seeded_at) VALUES ('doomsday-business-fixtures-v1',?)", (now,))
        con.commit()
    print(f"Seeded fictional customers, orders, verified receipt/refund fixtures, trials, installations, feedback, archive, recycle, audit and usage into {actual}")


if __name__ == "__main__":
    main()
