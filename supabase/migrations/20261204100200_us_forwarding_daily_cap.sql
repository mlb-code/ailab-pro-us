-- Call forwarding, owner decision of 2026-11-30 (on top of 20261204100100_us_forwarding_fast_path.sql): the automatic check
-- call is placed at most 10 times per account per day (was 25). The gap between checks (20 s) and the hourly cap (10) stay.
-- config/forwarding.json probe.max_per_day says the same for the runtime (runtime/app/forwarding_probe.py); keep the two alike.
-- Only the settings row's old default is lowered: a value an admin set on purpose stays.
-- Roll back: alter column forwarding_probe_max_per_day set default 25 (and the row back to 25).
alter table private.settings alter column forwarding_probe_max_per_day set default 10;
update private.settings set forwarding_probe_max_per_day = 10 where forwarding_probe_max_per_day = 25;
