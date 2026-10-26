import sys, time, csv
dur=float(sys.argv[1]); out=sys.argv[2]; P=0.02
C=[time.CLOCK_REALTIME,time.CLOCK_MONOTONIC,time.CLOCK_MONOTONIC_RAW,time.CLOCK_BOOTTIME]
snap=lambda:[time.clock_gettime_ns(c) for c in C]
prev=snap(); end=prev[1]+int(dur*1e9)
with open(out,"w",newline="") as f:
    w=csv.writer(f); w.writerow(["rt_ns","mono_ns","d_rt_mono_ms","d_rt_raw_ms","d_rt_boot_ms","gap_mono_ms"])
    while prev[1]<end:
        time.sleep(P); cur=snap()
        d=[((cur[0]-prev[0])-(cur[i]-prev[i]))/1e6 for i in (1,2,3)]
        gap=(cur[1]-prev[1])/1e6
        if abs(d[0])>5 or abs(gap-P*1e3)>100:
            w.writerow([cur[0],cur[1],*(f"{x:.3f}" for x in d),f"{gap:.3f}"]); f.flush()
        prev=cur
