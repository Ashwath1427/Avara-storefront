"""Migrations 19-23 on a throwaway PostgreSQL (PGlite): old rows untouched, safe to run twice, reversible."""
from pathlib import Path

from tests.test_133_postgres_rehearsal import PostgresHarness

FOLDER = Path(__file__).resolve().parents[1] / 'migrations'
FILES = ('20261214000019_remote_monthly_time.sql', '20261215000020_paid_plan_feature_usage.sql',
         '20261215000021_asp_partner_isolation.sql', '20261216000022_weekly_paid_and_monthly_free_quotas.sql',
         '20261217000023_marketing_consent.sql')
NEW = ('remote_month_usage', 'remote_month_sessions', 'plan_feature_usage', 'plan_feature_usage_migrations',
       'asp_partners', 'asp_partner_sessions', 'asp_referral_owners', 'asp_partner_settings', 'marketing_consent')
OLD = ('users', 'asp_referrals', 'asp_month_settings')


def test_migrations_19_to_23_add_only_and_roll_back():
    pg = PostgresHarness()

    def tables():
        return {r[0] for r in pg.execute("SELECT tablename FROM pg_tables WHERE schemaname='avara_store'").fetchall()}

    def rows():
        return [pg.execute(f'SELECT * FROM avara_store.{t} ORDER BY 1').fetchall() for t in OLD]

    try:
        pg.call("""
            CREATE ROLE anon; CREATE ROLE authenticated; CREATE ROLE service_role;
            CREATE SCHEMA avara_store; SET search_path TO avara_store,pg_catalog;
            CREATE TABLE avara_store.users (id bigint primary key, name text not null);
            CREATE TABLE avara_store.asp_referrals (id bigint primary key, name text not null);
            CREATE TABLE avara_store.asp_month_settings (month text primary key, join_target integer not null default 0,
              income_target_paise bigint not null default 0, basic_commission_paise bigint not null default 0,
              pro_commission_paise bigint not null default 0, updated_at bigint not null, updated_by text not null);
            INSERT INTO avara_store.users VALUES (1,'Synthetic');
            INSERT INTO avara_store.asp_referrals VALUES (101,'Synthetic referral');
            INSERT INTO avara_store.asp_month_settings VALUES ('2026-12',2,8000,3000,4000,12,'owner');
        """, script=True)
        before, old_tables = rows(), tables()
        for name in FILES * 2:
            pg.call((FOLDER / name).read_text(encoding='utf-8'), script=True)
            pg.call('SET search_path TO avara_store,pg_catalog', script=True)
        assert tables() == old_tables | set(NEW)
        assert rows() == before
        pg.call((FOLDER / 'rollback' / '20261217_134_down.sql').read_text(encoding='utf-8'), script=True)
        assert tables() == old_tables
        assert rows() == before
    finally:
        pg.close()
