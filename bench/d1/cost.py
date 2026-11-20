"""Monthly cost of the D1 search for 1 k, 100 k and 1 M searches, from the
measured rows_read per search (bench results) and the database size.

Prices (20 November 2026):
- https://developers.cloudflare.com/workers/platform/pricing/ : Workers Paid
  $5/month; 10 M requests included, then $0.30/M; 30 M CPU ms included, then
  $0.02/M CPU ms.
- https://developers.cloudflare.com/d1/platform/pricing/ : rows read 25 B/month
  included, then $0.001/M; rows written 50 M included, then $1.00/M; storage
  5 GB included, then $0.75/GB-month.

    python3 cost.py results/<bench>.json <database GB> [cpu ms per search]
"""
import json
import sys

bench = json.load(open(sys.argv[1]))
size_gb = float(sys.argv[2])
cpu_ms = float(sys.argv[3]) if len(sys.argv) > 3 else 2.0
rows = bench["warm"]["rows_read_mean"]
print(f"rows_read per search: mean {rows:,.0f}, median {bench['warm']['rows_read']['median']:,.0f}, max {bench['warm']['rows_read']['max']:,.0f}")
print(f"database {size_gb:.2f} GB, Worker CPU {cpu_ms} ms per search (estimate)")
print("| Searches/month | Base | Requests | CPU | Rows read | Storage | Total |")
for n in [1_000, 100_000, 1_000_000]:
    base = 5.0
    req = max(0, n - 10e6) / 1e6 * 0.30
    cpu = max(0, n * cpu_ms - 30e6) / 1e6 * 0.02
    rr = max(0, n * rows - 25e9) / 1e6 * 0.001
    st = max(0, size_gb - 5) * 0.75
    print(f"| {n:,} | ${base:.2f} | ${req:.2f} | ${cpu:.2f} | ${rr:.2f} ({n * rows / 1e9:.2f} B rows) | ${st:.2f} | ${base + req + cpu + rr + st:.2f} |")
# when do rows read cost money?
print(f"rows read pass the 25 B included at {25e9 / rows / 1e6:,.1f} M searches/month; "
      f"then ${rows / 1e6 * 0.001 * 1e6:.2f} per 1 M searches")
