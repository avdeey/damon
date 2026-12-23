#!/usr/bin/env python3
import argparse, json, os, random, subprocess, sys, threading, time, shutil
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
ADMIN=Path('/sys/kernel/mm/damon/admin/kdamonds'); BASE=ADMIN/'0'; CTX=BASE/'contexts/0'; ATTR=CTX/'monitoring_attrs'; TRACE=Path('/sys/kernel/tracing')
def put(p,v): p.write_text(str(v)+'\n')
def dump(p,v):
    tmp=p.with_suffix(".tmp")
    tmp.write_text(json.dumps(v,indent=2))
    tmp.replace(p)
def state(): return (BASE/'state').read_text().strip()
def waitfile(p,proc,timeout):
    stop=time.monotonic()+timeout
    while not p.exists():
        if proc.poll() is not None: raise RuntimeError(f'workload exited: {proc.returncode}')
        if time.monotonic()>stop: raise TimeoutError(str(p))
        time.sleep(.01)
def procstat(pid):
    try:
        p=Path('/proc')/str(pid); s=(p/'stat').read_text().rsplit(')',1)[1].split(); hz=os.sysconf('SC_CLK_TCK'); st=(p/'status').read_text().splitlines(); cs={x.split(':')[0]:int(x.split(':')[1]) for x in st if x.startswith(('voluntary_ctxt_switches:', 'nonvoluntary_ctxt_switches:'))}
        return {'user_s':int(s[11])/hz,'system_s':int(s[12])/hz,**cs}
    except (OSError,ValueError,IndexError): return None
def delta(a,b): return {k:b[k]-a[k] for k in a.keys() & b.keys()} if a and b else None
def snapshot():
    return {str(p):Path(p).read_text() for p in ['/proc/stat','/proc/loadavg','/proc/meminfo','/proc/diskstats','/proc/vmstat']}
def configure(c,pid):
    put(ADMIN/'nr_kdamonds',1); put(BASE/'contexts/nr_contexts',1); put(CTX/'operations','vaddr'); put(CTX/'schemes/nr_schemes',0); put(CTX/'targets/nr_targets',1); put(CTX/'targets/0/pid_target',pid); put(CTX/'targets/0/regions/nr_regions',0)
    for k,v in [('sample_us',c['sample']),('aggr_us',c['aggr']),('update_us',1000000)]: put(ATTR/'intervals'/k,v)
    put(ATTR/'nr_regions/min',3); put(ATTR/'nr_regions/max',c['max_regions']); put(ATTR/'nr_regions/min',c['min_regions'])
def run(c,d):
    if shutil.disk_usage(d.parent).free < 512*1024**2: raise RuntimeError('Less than 512 MiB free; free space and resume')
    d.mkdir(); pre=snapshot(); time.sleep(1); post=snapshot()
    def counters(s): return list(map(int,s['/proc/stat'].splitlines()[0].split()[1:9]))
    diff=[b-a for a,b in zip(counters(pre),counters(post))]; busy=100*(1-(diff[3]+diff[4])/sum(diff)) if sum(diff)>0 else None
    dump(d/'preflight.json',{'before':pre,'after':post,'background_cpu_percent':busy,'free_disk_bytes':shutil.disk_usage(d.parent).free,'busy_flag':busy is not None and busy>20}); dump(d/'config.json',c); dump(d/'system_before.json',snapshot()); (d/'ps_before.txt').write_text(subprocess.check_output(['ps','-eo','pid,comm,pcpu,pmem','--sort=-pcpu'],text=True))
    log=(d/'workload.log').open('w'); proc=None; reader=None; inst=None; tracefile=None; kpid=None; ka=ra=None; stop=threading.Event(); thread=None; samples=[]; owned=False
    def collect():
        while not stop.wait(1):
            samples.append({'time_ns':time.monotonic_ns(),'system':snapshot(),'kdamond':procstat(kpid) if kpid else None})
    try:
        proc=subprocess.Popen([sys.executable,str(ROOT/'src/x4_workload.py'),'--config',str(d/'config.json'),'--folder',str(d)],stdout=log,stderr=log); waitfile(d/'workload.json',proc,60)
        if c['mode']!='baseline':
            configure(c,proc.pid)
            if c['mode']=='trace':
                inst=TRACE/'instances'/f'damon_study_{os.getpid()}'; inst.mkdir(); put(inst/'tracing_on',0); put(inst/'trace_clock','mono'); put(inst/'buffer_size_kb',1024); put(inst/'events/damon/damon_aggregated/enable',1); put(inst/'trace',''); tracefile=(d/'trace.log').open('wb'); reader=subprocess.Popen(['cat',str(inst/'trace_pipe')],stdout=tracefile); put(inst/'tracing_on',1)
            put(BASE/'state','on'); owned=True; kpid=int((BASE/'pid').read_text()); ka=procstat(kpid); ra=procstat(reader.pid) if reader else None
        thread=threading.Thread(target=collect,daemon=True); thread.start(); (d/'gate').touch(); waitfile(d/'metrics.json',proc,max(180,c['duration']*5+60)); kb=procstat(kpid) if kpid else None; rb=procstat(reader.pid) if reader else None
        if owned: put(BASE/'state','off'); owned=False
        if inst:
            put(inst/'tracing_on',0); time.sleep(.3); rb=procstat(reader.pid) or rb; dump(d/'trace_stats.json',{str(p.relative_to(inst)):p.read_text() for p in inst.glob('per_cpu/cpu*/stats')})
        (d/'release').touch(); proc.wait(timeout=15)
        if proc.returncode: raise RuntimeError('workload failed')
        if c['phase']=='accuracy' and not (d/'page_accesses.bin.gz').is_file(): raise RuntimeError('Missing page journal')
        dump(d/'monitor_metrics.json',{'kdamond':delta(ka,kb),'trace_reader':delta(ra,rb),'kdamond_pid':kpid})
        dump(d/'system_after.json',snapshot()); (d/'ps_after.txt').write_text(subprocess.check_output(['ps','-eo','pid,comm,pcpu,pmem','--sort=-pcpu'],text=True))
    finally:
        stop.set()
        if thread: thread.join()
        dump(d/'system_samples.json',samples)
        if owned and state()=='on': put(BASE/'state','off')
        if reader: reader.terminate(); reader.wait(timeout=10)
        if tracefile: tracefile.close()
        if inst and inst.exists(): put(inst/'events/damon/damon_aggregated/enable',0); inst.rmdir()
        if proc and proc.poll() is None: proc.kill(); proc.wait()
        log.close()
    (d/'complete').touch()
def plan(a):
    rng=random.Random(a.seed); out=[]
    def add(phase,pattern,sample,aggr,mib,mode,rep,swap=False,lo=10,hi=100):
        out.append(dict(phase=phase,pattern=pattern,sample=sample,aggr=aggr,mib=mib,mode=mode,repeat=rep,swap=swap,min_regions=lo,max_regions=hi,seed=rng.randrange(2**32),duration=a.duration,passes=a.passes))
    for rep in range(1,a.repeats+1):
        if a.phase=='accuracy':
            if a.smoke:
                factors=[(5000,100000,'periodic',4)]
            else:
                factors=[(s,100000,'periodic',16) for s in (1000,5000,20000,50000,100000)]
                factors += [(5000,500000,'periodic',16)]
                factors += [(5000,100000,p,16) for p in ('constant','random','idle')]
                factors += [(5000,100000,'periodic',m) for m in (4,64)]
            for s,g,p,m in factors: add('accuracy',p,s,g,m,'trace',rep)
        elif a.phase=='controls':
            if a.smoke: add('accuracy','periodic',5000,100000,16,'trace',rep)
            add('accuracy','periodic',5000,100000,16,'trace',rep,True)
            add('accuracy','dynamic',5000,100000,16,'trace',rep)
        else:
            for p in ['periodic','benchmark']:
                add('overhead',p,0,0,16,'baseline',rep)
                for s in ([5000] if a.smoke else [5000,20000,50000]):
                    for mode in ['monitor','trace']: add('overhead',p,s,100000,16,mode,rep)
                if not a.smoke:
                    for lo,hi in [(10,20),(50,200),(100,500)]:
                        for mode in ['monitor','trace']: add('overhead',p,20000,100000,16,mode,rep,False,lo,hi)
    # Randomize within each repeat block so baseline and comparisons are closer in time.
    ordered=[]
    for rep in range(1,a.repeats+1):
        block=[c for c in out if c['repeat']==rep]; rng.shuffle(block); ordered.extend(block)
    return ordered

def main():
    p=argparse.ArgumentParser(); p.add_argument('--phase',choices=['accuracy','controls','overhead'],default='accuracy'); p.add_argument('--repeats',type=int,default=20); p.add_argument('--duration',type=float,default=30); p.add_argument('--passes',type=int,default=128); p.add_argument('--seed',type=int,default=2026); p.add_argument('--smoke',action='store_true'); p.add_argument('--resume',type=Path); a=p.parse_args()
    if os.geteuid()!=0: sys.exit('Run as root in dedicated VM')
    if min(a.repeats,a.duration,a.passes)<=0: sys.exit('Positive parameters required')
    if not (ADMIN/'nr_kdamonds').exists(): sys.exit('DAMON sysfs unavailable')
    for pth in ADMIN.glob('[0-9]*/state'):
        if pth.read_text().strip()=='on': sys.exit('DAMON already active; stop it manually before experiment')
    if not (TRACE/'instances').exists(): sys.exit('Mount tracefs first')
    if a.resume: out=a.resume.resolve(); configs=json.loads((out/'plan.json').read_text())
    else:
        out=ROOT/'results'/('study_'+a.phase+'_'+time.strftime('%Y%m%d_%H%M%S')); out.mkdir(parents=True); configs=plan(a); dump(out/'plan.json',configs); (out/'environment.txt').write_text(subprocess.check_output(['uname','-a'],text=True)+Path('/proc/cpuinfo').read_text()+Path('/proc/meminfo').read_text()); (ROOT/'results'/f'LAST_{a.phase.upper()}.txt').write_text(str(out)+'\n')
    print('Output:',out,'Runs:',len(configs),flush=True)
    for i,c in enumerate(configs,1):
        d=out/f'run_{i:05d}'
        if (d/'complete').exists(): continue
        if d.exists(): d.rename(d.with_name(d.name+'_failed_'+str(time.time_ns())))
        print(i,'/',len(configs),c,flush=True); run(c,d)
if __name__=='__main__': main()
