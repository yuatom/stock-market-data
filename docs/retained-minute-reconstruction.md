# Retained minute reconstruction

The collector CLI can inspect the owner-retained, independently sourced
2026-11-27 TME regular-session 12:45–13:00 ET minute payload after it was
observed. This is a separate historical reconstruction, not the original
point-in-time Close, a Store ingest, or a new schedule.

After obtaining the permitted private sidecar and an independently trusted
SHA-256, run:

```sh
python3 -B scripts/collect_market_data.py \
  --mode historical_retained_minute_reconstruction \
  --asset-file PRIVATE_TEMPORARY_FILE \
  --sha256 TRUSTED_SHA256 \
  --usage historical-reconstruction \
  --reconstruction-cutoff OBSERVED_OR_LATER_ISO8601_TIMESTAMP
```

The output is metadata and price direction only; no minute values are printed
or stored. Keep the payload outside Git and shared logs, delete temporary copies
after use, and delete the retained source if access rights end. A missing or
revoked sidecar does not trigger acquisition or change the ordinary collector.
This mode does not authenticate an arbitrary file's provenance: the operator
must obtain the digest from the independently authenticated private release
asset record before invoking it.
