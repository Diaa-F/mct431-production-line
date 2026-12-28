"""Summarize the audited fault matrix without treating injected losses as incidental."""
import csv
import statistics as stats
from verify_matrix import OUT, ROOT, PROTOCOLS, read

rows=read(OUT/"matrix-faults.csv")
assert len(rows)==len({r["run"] for r in rows})==432
report=[]
for row in rows:
    path=ROOT/"results/raw"/row["run"]
    records=read(path/"records.csv")
    events=read(path/"events.csv")
    fault=row["fault"]
    expected_loss=int(fault in ("omit","corrupt"))
    if fault=="omit":
        assert records[166]["status"]=="omitted"
    if fault=="corrupt":
        assert records[166]["status"]=="missing"
    copies=sum(e["event"]=="duplicate" and e["seq"]=="166" for e in events)
    if fault=="duplicate":
        assert copies >= 1
    if fault=="disconnect":
        assert row["recovery_s"] and float(row["recovery_s"])>=.1
    extra_missing=int(row["missing"])-expected_loss
    extra_duplicates=int(row["duplicate"])-int(fault=="duplicate")
    assert extra_missing>=0 and extra_duplicates>=0
    report.append(dict(**row,planned_missing=expected_loss,other_missing=extra_missing,
        extra_duplicates=extra_duplicates,duplicates_at_166=copies,
        late_before_166=sum(r["status"]=="late" for r in records[:166]),
        missing_before_166=sum(r["status"]=="missing" for r in records[:166])))
review=[r for r in report if r["extra_duplicates"] or r["other_missing"] or int(r["late"])]
with (OUT/"faults-review.csv").open("w",newline="") as stream:
    writer=csv.DictWriter(stream,fieldnames=report[0].keys())
    writer.writeheader()
    writer.writerows(review)
print(len(review),"flagged runs")
with (OUT/"faults-breakdown.csv").open("w",newline="") as stream:
    names=["on_time","late","planned_missing","other_missing","duplicate","extra_duplicates",
           "corrupted","out_of_order","unmatched","modbus_writes","modbus_reads"]
    writer=csv.writer(stream)
    writer.writerow(["fault","protocol","runs",*names,"min_recovery_s","median_recovery_s","max_recovery_s"])
    for fault in ("omit","duplicate","corrupt","disconnect"):
        for proto in PROTOCOLS:
            group=[r for r in report if r["fault"]==fault and r["protocol"]==proto]
            assert len(group)==18
            times=[float(r["recovery_s"]) for r in group if r["recovery_s"]]
            writer.writerow([fault,proto,len(group),*[sum(int(r[n]) for r in group) for n in names],
                             *([min(times),stats.median(times),max(times)] if times else [""]*3)])

