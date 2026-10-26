import asyncio, gc, sys, time, resource
dur=float(sys.argv[1]) if len(sys.argv)>1 else 60; tick=(float(sys.argv[2]) if len(sys.argv)>2 else 10)/1000
gcs=[]; _s=[0.0]
def cb(phase,info):
    if phase=="start": _s[0]=time.monotonic()
    else: gcs.append((_s[0],time.monotonic(),info["generation"]))
gc.callbacks.append(cb)
def cpu_steal():
    f=open("/proc/stat").readline().split(); v=list(map(int,f[1:])); return v[7] if len(v)>7 else 0, sum(v)
async def main():
    t0=time.monotonic(); st0=cpu_steal(); late=[]; r0=resource.getrusage(resource.RUSAGE_SELF); j=0
    while time.monotonic()-t0<dur:
        j+=1; due=t0+j*tick; now=time.monotonic()
        if now<due: await asyncio.sleep(due-now)
        now=time.monotonic(); late.append((due,now-due))
        if now-due>=tick: j=int((now-t0)/tick)
    st1=cpu_steal(); r1=resource.getrusage(resource.RUSAGE_SELF)
    L=sorted(x for _,x in late); n=len(L)
    stalls=[(d,x) for d,x in late if x>=tick]
    print(f"ticks={n} mean={sum(L)/n*1e3:.2f}ms p99={L[int(.99*n)]*1e3:.2f}ms max={L[-1]*1e3:.2f}ms stalls>={tick*1e3:.0f}ms: {len(stalls)}")
    for d,x in stalls:
        ov=any(a<=d+x and b>=d for a,b,_ in gcs)
        print(f"  stall {x*1e3:.1f}ms at t={d-t0:.2f}s gc_overlap={ov}")
    print("gc runs",len(gcs),"max gc pause ms %.3f"%(max((b-a for a,b,_ in gcs),default=0)*1e3))
    print("cpu steal jiffies",st1[0]-st0[0],"of",st1[1]-st0[1],"| invol ctx switches",r1.ru_nivcsw-r0.ru_nivcsw)
asyncio.run(main())
