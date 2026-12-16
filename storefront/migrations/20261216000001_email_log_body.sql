-- Keep the text of customer emails so the owner page can show what was sent.
alter table avara_store.email_log add column if not exists body text;
