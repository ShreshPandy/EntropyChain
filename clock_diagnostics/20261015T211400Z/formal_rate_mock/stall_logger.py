import sys,time,csv
dur=float(sys.argv[1]); out=sys.argv[2]; P=0.005
end=time.monotonic()+dur; prev=time.monotonic_ns(); rows=[]
while time.monotonic()<end:
    time.sleep(P); cur=time.monotonic_ns(); over=(cur-prev)/1e6-P*1e3
    if over>8: rows.append((f"{time.time():.3f}",f"{over:.1f}"))
    prev=cur
csv.writer(open(out,"w",newline="")).writerows([("wall_epoch","stall_ms")]+rows)
v=[float(r[1]) for r in rows]
print("STALLS >8ms:",len(v)," >20ms:",sum(x>20 for x in v)," >50ms:",sum(x>50 for x in v)," >100ms:",sum(x>100 for x in v)," max_ms:",max(v) if v else 0)
