import io
from pathlib import Path
import pickle
import sys
import tempfile
import unittest
from unittest.mock import patch
import numpy as np

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE))
from inference import DuelingQ
from export_checkpoint import TensorReader,export
import network_lab
import overlay_route

class RuntimeTests(unittest.TestCase):
    def test_dueling_scalar_reference(self):
        model=DuelingQ(BASE/'models/legacy_online.npz')
        s=np.random.default_rng(7).uniform(0,1,54).astype(np.float32)
        w=model.w
        def dense(x,m,b):return np.array([sum(float(a)*float(c) for a,c in zip(row,x))+float(v) for row,v in zip(m,b)])
        h=np.maximum(dense(s,w['hidden.0.weight'],w['hidden.0.bias']),0)
        h=np.maximum(dense(h,w['hidden.2.weight'],w['hidden.2.bias']),0)
        v=dense(h,w['V.weight'],w['V.bias']);a=dense(h,w['A.weight'],w['A.bias'])
        reference=v+a-a.mean()
        np.testing.assert_allclose(model.q(s),reference,rtol=2e-5,atol=2e-5)
        np.testing.assert_allclose(model.q(np.stack([s,s]))[0],model.q(s),rtol=2e-5,atol=2e-5)

    def test_invalid_inputs_are_rejected(self):
        m=DuelingQ(BASE/'models/legacy_online.npz')
        for s in [np.zeros(53),np.full(54,np.nan),np.zeros((2,2,54))]:
            with self.assertRaises(ValueError):m.q(s)

    def test_restricted_pickle_global(self):
        # Merely loading a global is rejected before any reduce/call occurs.
        with self.assertRaises(pickle.UnpicklingError):
            TensorReader(io.BytesIO(b'cos\nsystem\n.'),None,'').load()

    def test_export_reproduces_tensor_arrays(self):
        root=BASE.parents[1]
        source=root/'model/DuelDDQN_N_step1200_round14_1751603066_05510.pth'
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'model.npz';meta=export(source,p)
            self.assertEqual(meta['width'],256)
            a=DuelingQ(p);b=DuelingQ(BASE/'models/legacy_online.npz')
            for k in a.w:np.testing.assert_array_equal(a.w[k],b.w[k])

    def test_route_scope_and_direct_subnet(self):
        info={'interface':'eth1','source':'192.168.1.206','prefixlen':24,'gateway':'192.168.1.1'}
        with patch.object(network_lab,'interface_info',return_value=info):
            for target in ['192.168.50.204','10.0.0.2','127.0.0.1','224.0.0.1']:
                with self.assertRaises(ValueError):network_lab.route_plan(target,'eth1')
            plan=network_lab.route_plan('192.168.1.204','eth1')
            self.assertNotIn('via',plan)
            self.assertIn('192.168.1.204/32',plan)
            public=network_lab.route_plan('1.1.1.1','eth1')
            self.assertIn('192.168.1.1',public)
            self.assertNotIn('default',public)

    def test_numeric_route_owner_filter_handles_named_protocol(self):
        with patch.object(network_lab,'command',return_value={'stdout':'[{"protocol":"bgp","metric":35880}]'}) as c:
            self.assertEqual(len(network_lab.owned_routes('10.0.0.2')),1)
            self.assertIn('186',c.call_args[0][0])
            self.assertIn('metric',c.call_args[0][0])

    def test_reset_identity_check_tolerates_radio_hot_unplug(self):
        addresses='[{"ifname":"eth0","addr_info":[{"family":"inet","local":"192.168.50.204"}]},{"ifname":"wg0","addr_info":[{"family":"inet","local":"10.0.0.2"}]}]'
        with patch.object(overlay_route,'command',return_value={'stdout':addresses}):
            self.assertEqual(overlay_route.verify_role('peer',require_radio=False)['local_vip'],'10.0.0.2')
            with self.assertRaises(RuntimeError):overlay_route.verify_role('peer',require_radio=True)

if __name__=='__main__':unittest.main()
