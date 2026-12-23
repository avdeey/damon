#!/usr/bin/env python3
import argparse, csv, ctypes, json, mmap, os, random, resource, time, gzip, struct
from array import array
from pathlib import Path

def dump(path, obj):
    p=Path(path); tmp=p.with_suffix('.tmp'); tmp.write_text(json.dumps(obj,indent=2)); tmp.replace(p)

def main():
    p=argparse.ArgumentParser(); p.add_argument('--config',required=True); p.add_argument('--folder',required=True); a=p.parse_args()
    d=Path(a.folder); c=json.loads(Path(a.config).read_text()); rng=random.Random(c['seed']); page=os.sysconf('SC_PAGE_SIZE'); size=c['mib']*1024**2
    mem=mmap.mmap(-1,size*3); base=ctypes.addressof(ctypes.c_char.from_buffer(mem))
    for i in range(0,size*3,page): mem[i]=1
    names=['A','B','C']; regions={n:{'start':base+i*size,'end':base+(i+1)*size} for i,n in enumerate(names)}
    roles=['hot','warm','cold']; roles=roles[::-1] if c['swap'] else roles
    dump(d/'workload.json',{'pid':os.getpid(),'regions':regions,'page_size':page,'roles':dict(zip(names,roles))})
    while not (d/'gate').exists(): time.sleep(.005)
    start=time.monotonic_ns(); before=resource.getrusage(resource.RUSAGE_SELF); counts={n:0 for n in names}; journal=[]; switch_ns=None
    page_log=gzip.open(d/'page_accesses.bin.gz','wb',compresslevel=1) if c['phase']=='accuracy' else None
    if page_log: page_log.write(b'DAMONPG1')
    def scan(i):
        t=time.monotonic_ns(); lo=i*size
        if page_log:
            stamps=array('Q')
            for off in range(lo,lo+size,page):
                mem[off]=(mem[off]+1)&255
                stamps.append(time.monotonic_ns()-t)
            end=time.monotonic_ns()
            # Header: region index, first address, page stride, count, start ns.
            page_log.write(struct.pack('<BQQIQ',i,base+lo,page,len(stamps),t))
            if os.sys.byteorder != 'little': stamps.byteswap()
            page_log.write(stamps.tobytes())
        else:
            for off in range(lo,lo+size,page): mem[off]=(mem[off]+1)&255
        end=end if page_log else time.monotonic_ns(); counts[names[i]]+=1
        if c['phase']=='accuracy': journal.append((names[i],t,end,base+lo,base+lo+size,page,size//page))
    if c['pattern']=='benchmark':
        lib=ctypes.CDLL(str(Path(__file__).with_name('memory_bench.so'))); fn=lib.memory_pass; fn.argtypes=[ctypes.c_void_p,ctypes.c_size_t]; fn.restype=None
        for _ in range(c['passes']): fn(base,size*3//8)
    else:
        duration=int(c['duration']*1e9); deadline=start+duration; next_due=[start]*3; switched=False
        periods={'hot':.05,'warm':.5,'cold':2.0}
        while time.monotonic_ns()<deadline:
            now=time.monotonic_ns()
            if c['pattern']=='dynamic' and not switched and now>=start+duration//2:
                switch_ns=time.monotonic_ns(); roles=roles[::-1]; next_due=[switch_ns]*3; switched=True
            did=False
            for i,role in enumerate(roles):
                if time.monotonic_ns()>=deadline: break
                if c['pattern']=='idle' and role=='cold': continue
                if time.monotonic_ns()<next_due[i]: continue
                scan(i); did=True
                interval=periods[role]
                if c['pattern']=='constant' and role=='hot': interval=0
                if c['pattern']=='random': interval=rng.expovariate(1/interval)
                next_due[i]=time.monotonic_ns()+int(interval*1e9) if c['pattern']=='random' or interval==0 else max(next_due[i]+int(interval*1e9),time.monotonic_ns())
            if not did: time.sleep(.0005)
    end=time.monotonic_ns(); after=resource.getrusage(resource.RUSAGE_SELF)
    if page_log: page_log.close()
    if c['phase']=='accuracy':
        with (d/'accesses.csv').open('w',newline='') as f:
            w=csv.writer(f); w.writerow(['region','start_ns','end_ns','addr_start','addr_end','stride','pages_touched']); w.writerows(journal)
    dump(d/'metrics.json',{'start_ns':start,'end_ns':end,'switch_ns':switch_ns,'page_journal':bool(page_log),'wall_s':(end-start)/1e9,'user_s':after.ru_utime-before.ru_utime,'system_s':after.ru_stime-before.ru_stime,'max_rss_kib':after.ru_maxrss,'voluntary_cs':after.ru_nvcsw-before.ru_nvcsw,'involuntary_cs':after.ru_nivcsw-before.ru_nivcsw,'minor_faults':after.ru_minflt-before.ru_minflt,'major_faults':after.ru_majflt-before.ru_majflt,'scans':counts,'bytes_processed':size*3*c['passes'] if c['pattern']=='benchmark' else None})
    while not (d/'release').exists(): time.sleep(.005)
if __name__=='__main__': main()
