"""Minimal CPU inference for the original 54-state, 9-action Dueling Q net.

No training replay, optimizer, Gym or PyTorch dependency. This is the legacy
model transport/latency path, not a claimed two-link live control policy.
"""
import argparse
import hashlib
import json
from pathlib import Path
import time
import numpy as np

KEYS=('hidden.0.weight','hidden.0.bias','hidden.2.weight','hidden.2.bias',
      'V.weight','V.bias','A.weight','A.bias')

class DuelingQ:
    def __init__(self,path):
        self.path=Path(path)
        with np.load(self.path,allow_pickle=False) as f:
            if set(f.files)!=set(KEYS):raise ValueError('Unexpected network tensor keys')
            self.w={k:np.array(f[k],dtype=np.float32,copy=True) for k in KEYS}
        self.width,self.state_dim=self.w['hidden.0.weight'].shape
        self.action_dim=self.w['A.bias'].shape[0]
        shapes={'hidden.0.weight':(self.width,self.state_dim),'hidden.0.bias':(self.width,),
                'hidden.2.weight':(self.width,self.width),'hidden.2.bias':(self.width,),
                'V.weight':(1,self.width),'V.bias':(1,),
                'A.weight':(self.action_dim,self.width),'A.bias':(self.action_dim,)}
        if any(self.w[k].shape!=s or not np.isfinite(self.w[k]).all() for k,s in shapes.items()):raise ValueError('Invalid tensor shape or nonfinite weight')
        if self.state_dim!=54 or self.action_dim!=9:raise ValueError('Only legacy 54-state / 9-action models supported')

    def q(self,state):
        x=np.asarray(state,dtype=np.float32)
        if x.shape[-1:]!=(self.state_dim,) or x.ndim not in (1,2) or not np.isfinite(x).all():raise ValueError('Expected finite 54-vector or N x 54 matrix')
        x=np.maximum(x@self.w['hidden.0.weight'].T+self.w['hidden.0.bias'],0)
        x=np.maximum(x@self.w['hidden.2.weight'].T+self.w['hidden.2.bias'],0)
        v=x@self.w['V.weight'].T+self.w['V.bias']
        a=x@self.w['A.weight'].T+self.w['A.bias']
        return v+(a-a.mean(axis=-1,keepdims=True))

    def action(self,state):return int(self.q(state).argmax())

def benchmark(path,steps=1000):
    model=DuelingQ(path)
    rng=np.random.default_rng(42);states=rng.uniform(0,1,(64,54)).astype(np.float32)
    for s in states[:10]:model.q(s)
    times=[];actions=[]
    for i in range(steps):
        t=time.perf_counter_ns();a=model.action(states[i%len(states)])
        times.append((time.perf_counter_ns()-t)/1e6);actions.append(a)
    return {'type':'legacy_model_cpu_smoke','input_kind':'synthetic normalized vectors, not radio measurements',
            'model_sha256':hashlib.sha256(Path(path).read_bytes()).hexdigest(),'state_dim':model.state_dim,
            'action_dim':model.action_dim,'width':model.width,'iterations':steps,
            'latency_ms':{'mean':float(np.mean(times)),'p50':float(np.percentile(times,50)),
                          'p95':float(np.percentile(times,95)),'max':float(max(times))},
            'finite':bool(np.isfinite(model.q(states)).all()),'actions_seen':sorted(set(actions)),
            'live_ddqn_control_validated':False}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--model',type=Path,required=True);p.add_argument('--state',type=Path)
    p.add_argument('--benchmark',type=int,default=0);p.add_argument('--output',type=Path)
    a=p.parse_args()
    if a.benchmark:
        if not 1<=a.benchmark<=100000:raise ValueError('Benchmark iteration bound exceeded')
        result=benchmark(a.model,a.benchmark)
    elif a.state:
        model=DuelingQ(a.model);state=json.loads(a.state.read_text());q=model.q(state)
        if q.ndim!=1:raise ValueError('One state required')
        result={'q_values':q.tolist(),'action':int(q.argmax()),'schema':'legacy54_v1','live_control':False}
    else:p.error('Provide --state or --benchmark')
    if a.output:a.output.parent.mkdir(parents=True,exist_ok=True);a.output.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result,indent=2))

if __name__=='__main__':main()
