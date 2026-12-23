# Burke/Cleveland NC deed-office trial from VM3 (hermes t_4f8161ac, 2026-12-22/23)
Deployed to VM3 (diff-first, old cchs.py backed up at /home/opc/cchs.py.bak_1222): rod/cchs.py, rod/nc_chain.py (already identical), rod/strict_binding.py (new). md5s match the Mac.
Result: us5.courthousecomputersystems.com returns HTTP 403 on both fetch tiers (plain + curl-cffi impersonate) from VM3 direct AND via the owner proxy lane (Burke). Cleveland (same us5 host) 403 direct. chain() returned status=walled for all three. No rows looked up, no board write.
Not tied to the Mac's address. Probe results: VM3:/home/opc/trial/results_*probe*.jsonl, selected rows: VM3:/home/opc/trial/rows.json, script /home/opc/trial/trial.py (modes direct|proxy).
