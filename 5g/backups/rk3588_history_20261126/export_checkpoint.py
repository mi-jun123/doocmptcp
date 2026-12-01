"""Export this project's tensor-only PyTorch checkpoint to NumPy without torch.

Restricted unpickling permits only OrderedDict, FloatStorage and tensor rebuild.
No arbitrary global/class imports or execution are permitted. Original checkpoint
bytes are never changed. Numerical PyTorch parity still requires separate testing.
"""
import argparse
from collections import OrderedDict
import hashlib
import io
import json
from pathlib import Path
import pickle
import zipfile
import numpy as np
from inference import KEYS,DuelingQ

class FloatStorage:pass

def rebuild(storage,offset,size,stride,requires_grad,hooks,*extra):
    data,count=storage;size=tuple(size);stride=tuple(stride)
    if not 1<=len(size)<=2 or len(size)!=len(stride) or any(x<=0 for x in size) or any(x<=0 for x in stride):raise ValueError('Unsupported tensor layout')
    last=int(offset)+sum((n-1)*s for n,s in zip(size,stride))
    if offset<0 or last>=count:raise ValueError('Tensor exceeds storage')
    return np.ndarray(size,dtype='<f4',buffer=data,offset=offset*4,strides=tuple(s*4 for s in stride)).copy()

class TensorReader(pickle.Unpickler):
    def __init__(self,file,z,prefix):super().__init__(file);self.z=z;self.prefix=prefix
    def find_class(self,module,name):
        allowed={('collections','OrderedDict'):OrderedDict,('torch','FloatStorage'):FloatStorage,
                 ('torch._utils','_rebuild_tensor_v2'):rebuild}
        if (module,name) not in allowed:raise pickle.UnpicklingError('Disallowed global: '+module+'.'+name)
        return allowed[module,name]
    def persistent_load(self,identifier):
        if not isinstance(identifier,tuple) or len(identifier)!=5:raise pickle.UnpicklingError('Invalid storage identifier')
        kind,typ,key,location,count=identifier
        if kind!='storage' or typ is not FloatStorage or not str(key).isdigit() or not 0<count<10000000:raise pickle.UnpicklingError('Unsupported storage')
        raw=self.z.read(self.prefix+'data/'+str(key))
        if len(raw)!=count*4:raise ValueError('Storage byte count mismatch')
        return raw,count

def export(source,output):
    with zipfile.ZipFile(source) as z:
        names=[n for n in z.namelist() if n.endswith('/data.pkl')]
        if len(names)!=1:raise ValueError('Expected one data.pkl')
        prefix=names[0][:-len('data.pkl')]
        if prefix+'byteorder' in z.namelist() and z.read(prefix+'byteorder')!=b'little':raise ValueError('Only little-endian float checkpoints supported')
        obj=TensorReader(io.BytesIO(z.read(names[0])),z,prefix).load()
    tensors=obj['q_net_state_dict']
    if set(tensors)!=set(KEYS):raise ValueError('Checkpoint is not the expected Dueling network')
    output.parent.mkdir(parents=True,exist_ok=True)
    np.savez(output,**{k:tensors[k] for k in KEYS})
    net=DuelingQ(output)
    metadata={'source_checkpoint':source.name,'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
              'export_sha256':hashlib.sha256(output.read_bytes()).hexdigest(),
              'width':net.width,'state_dim':54,'action_dim':9,'dtype':'float32',
              'selection_reason':'latest filename timestamp for deployment smoke; not best-model selection',
              'normalization':'legacy54 order in r_env4.py; original defects retained',
              'pytorch_numerical_parity_tested':False,'valid_for_live_two_link_control':False}
    output.with_suffix('.json').write_text(json.dumps(metadata,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    return metadata

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('checkpoint',type=Path);p.add_argument('output',type=Path)
    a=p.parse_args();print(json.dumps(export(a.checkpoint,a.output),ensure_ascii=False,indent=2))
